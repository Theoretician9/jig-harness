#!/usr/bin/env python3
"""Запись файла с панели: одна механика на трёх писателей.

СЛУЧАЙ (ревизия лаконичности 12.09.2026). `write-key.py`,
`write-step.py` и `write-memory.py` отличаются только тем, ЧТО проверяют на
входе. Всё остальное было скопировано трижды: отказ, копия перед записью,
журнал панели, возврат хозяина, подъём прав через sudo, атомарная запись
tmp+chmod+chown+replace. Правка правил записи — прав, копии, журнала —
требовала трёх одинаковых правок, и забытая третья молчала бы.

Здесь механика. У писателя остаётся его смысл: что ему дали на вход, годится
ли это и какой файл менять.

    python3 scripts/lib/panel_writer.py --set-key <файл> <КЛЮЧ> <значение> <кто пишет>
    python3 scripts/lib/panel_writer.py --selftest
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as конф                                    # noqa: E402
import roots                                             # noqa: E402

LOG_DIR = Path(конф.log_dir())


def отказ(метка: str, код: int, причина: str) -> int:
    """Отказ словами и своим кодом: панель показывает причину владельцу."""
    print(f"[{метка}] отказ: {причина}", file=sys.stderr)
    return код


def снять_копию(файл: Path, log_dir: Path | None = None) -> Path | None:
    """Копия прежнего файла ДО записи (И-1). None — файла ещё не было.

    Без копии запись не начинается: панель правит конфиги и память, а вернуть
    прежнее содержимое неоткуда — git тут не помощник, коммит делает демон
    позже.
    """
    if not файл.exists():
        return None
    каталог = (log_dir or LOG_DIR) / "панель-копии"
    каталог.mkdir(parents=True, exist_ok=True)
    прежнее = файл.read_bytes()
    момент = datetime.datetime.now()
    while True:
        копия = каталог / f"{файл.name}.{момент:%Y%m%d-%H%M%S}"
        try:
            ручка = open(копия, "xb")
            break
        except FileExistsError:   # копия этой секунды уже есть: берём следующую, форму имени судит уборка
            момент += datetime.timedelta(seconds=1)
    try:
        with ручка:
            ручка.write(прежнее)
    except OSError:
        копия.unlink(missing_ok=True)   # огрызок с именем копии приняли бы за прежний файл
        raise
    return копия


def записать_журнал(метка: str, поля: dict, log_dir: Path | None = None) -> None:
    """Кто, когда и что поменял — единственный ответ на «почему харнес ведёт
    себя иначе». Отказ журнала не отменяет саму запись, но и не молчит."""
    запись = {"ts": datetime.datetime.now().isoformat(timespec="seconds"), **поля,
              "кто": os.environ.get("SUDO_USER") or os.environ.get("USER") or "?"}
    каталог = log_dir or LOG_DIR
    try:
        каталог.mkdir(parents=True, exist_ok=True)
        with open(каталог / "панель.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(запись, ensure_ascii=False) + "\n")
    except OSError as беда:
        print(f"[{метка}] журнал не записан: {беда}", file=sys.stderr)


def _вернуть_хозяина(новый: Path, прежний: os.stat_result) -> None:
    """Оставить прежних владельца и группу: запись идёт через sudo, и без
    этого файл молча переходит к root — следующая правка ещё пройдёт, а
    раскладка пакета и обычные инструменты уже нет (улика 11.09.2026)."""
    try:
        os.chown(новый, прежний.st_uid, прежний.st_gid)
    except (PermissionError, OSError):
        pass


def надо_поднять_права(цели: list[Path]) -> bool:
    """Хоть одна цель недоступна на запись — писать сами не можем.

    Флаг PANEL_NO_SUDO нужен проверкам: у них файлы свои, и лишний sudo сбросил
    бы подменённые пути прямо посреди пробы.
    """
    if os.environ.get("PANEL_NO_SUDO"):
        return False
    # Право судится по НАСТОЯЩЕМУ файлу: harness.conf бывает симлинком из
    # root-каталога /etc/harness в каталог агента. Каталог нужен только новому
    # файлу — существующий в закрытом каталоге пишется на месте.
    настоящие = [Path(os.path.realpath(цель)) for цель in цели]
    return any(not os.access(ц if ц.exists() else ц.parent, os.W_OK) for ц in настоящие)


def _с_правом(команда: list[str]) -> list[str]:
    """Команда под sudo от агента: скрипты проекта правит агент, под root они были бы его кодом.
    Новое правило ставит root-акт, а код приезжает раньше: пока его нет, работает прежнее."""
    агент = ["sudo", "-n", "-u", конф.конфиг().get("AGENT_USER") or "agent"]
    есть = subprocess.run([*агент[:2], "-l", *агент[2:], *команда], capture_output=True, timeout=30)
    return [*(агент if есть.returncode == 0 else ["sudo", "-n"]), *команда]


def _project_script(script: Path) -> Path:
    """Путь сценария от корня проекта: им он назван в sudoers, а настоящий файл лежит в папке версии."""
    code = конф.корень_дерева(__file__)
    return roots.project_root(code) / script.relative_to(code) if script.is_relative_to(code) else script


def поднять_права(скрипт: Path, доводы: list[str], вход: str | None = None) -> int:
    """Переисполниться под sudo по своей строке sudoers; отдаёт код.

    Признак «уже поднимались» едет ДОВОДОМ `--под-sudo`, потому что sudo
    сбрасывает окружение: без него служба панели под ProtectSystem=strict
    уходила в лавину попыток, пока запрос не отваливался по таймауту
    (улика 11.09.2026).
    """
    готово = subprocess.run(
        _с_правом(["/usr/bin/python3", str(_project_script(скрипт)), *доводы, "--под-sudo"]),
        input=вход, capture_output=True, text=True, timeout=60)
    sys.stdout.write(готово.stdout)
    sys.stderr.write(готово.stderr)
    return готово.returncode


@contextlib.contextmanager
def _one_writer(folder: Path):
    """Писатели одного каталога идут по очереди: имя «.tmp» у них общее, а запись на месте двоих
    разом смешала бы тексты. Замок — на самом каталоге: файл при подмене меняет inode."""
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def записать_атомарно(файл: Path, текст: str, права_нового: int = 0o664) -> None:
    # Симлинк раскрывается: replace по самой ссылке заменил бы её обычным
    # файлом в каталоге, куда писать нельзя, и связь с настоящим потерялась бы.
    файл = Path(os.path.realpath(файл))
    with _one_writer(файл.parent):
        _write_locked(файл, текст, права_нового)


def _write_locked(файл: Path, текст: str, права_нового: int = 0o664) -> None:
    """tmp → chmod/chown по прежнему файлу → replace.

    Атомарность здесь не украшение: панель пишет файлы, которые в этот же
    момент читают демоны и сама сессия. Половина файла = сломанный конфиг.
    Права и хозяин берутся у ПРЕЖНЕГО файла, а для нового — у его каталога.
    """
    if файл.exists() and not os.access(файл.parent, os.W_OK) and os.access(файл, os.W_OK):
        _записать_на_месте(файл, текст)
        return
    врем = файл.with_suffix(файл.suffix + ".tmp")
    try:
        врем.write_text(текст, encoding="utf-8")
        if файл.exists():
            прежний = os.stat(файл)
            os.chmod(врем, прежний.st_mode & 0o7777)
        else:
            прежний = os.stat(файл.parent)
            os.chmod(врем, права_нового)
        _вернуть_хозяина(врем, прежний)
        os.replace(врем, файл)
    except OSError:
        врем.unlink(missing_ok=True)
        raise


def _записать_на_месте(файл: Path, текст: str) -> None:
    """Свой файл в чужом каталоге (/etc/harness у root, harness.conf у агента):
    tmp рядом не положить, а sudo ради своего же файла — лишнее право.

    Атомарности здесь нет: читатель в миг записи может увидеть смесь. Поэтому
    запись одним куском и усечение ПОСЛЕ неё — файл не бывает пустым, а копию
    прежнего вызывающий снимает до записи (снять_копию пишет её в журналы,
    не рядом). Отказ на середине возвращает прежний текст: его место на диске
    уже занято, и полный диск возврату не мешает."""
    прежний = файл.read_bytes()
    данные = текст.encode("utf-8")
    ручка = os.open(файл, os.O_RDWR)
    try:
        # Пустые строки до прежней длины: оборвись запись до усечения, хвоста старого текста нет.
        _overwrite(ручка, данные + b"\n" * (len(прежний) - len(данные)))
        os.ftruncate(ручка, len(данные))
        os.fsync(ручка)
    except OSError:
        _overwrite(ручка, прежний)
        os.ftruncate(ручка, len(прежний))
        os.fsync(ручка)
        raise
    finally:
        os.close(ручка)


def _overwrite(handle: int, data: bytes) -> None:
    done = 0
    while done < len(data):
        done += os.pwrite(handle, data[done:], done)


def conf_value_text(old_raw: str, value: str) -> str:
    if old_raw[:1] != '"' and re.fullmatch(r"[A-Za-z0-9_./:@-]+", value):
        return value
    return f'"{value}"'


def set_conf_key(text: str, key: str, value: str) -> str:
    """Значение последней строки ключа заменено (комментарий строки цел); ключа нет — строка в конец."""
    pattern = re.compile(rf"""^(\s*{re.escape(key)}\s*=\s*)("[^"]*"|'[^']*'|[^#\s]*)(.*)$""")
    lines = text.splitlines(keepends=True)
    for number in range(len(lines) - 1, -1, -1):
        body = lines[number].rstrip("\n")
        found = pattern.match(body)
        if found:
            ending = lines[number][len(body):]
            lines[number] = found.group(1) + conf_value_text(found.group(2), value) + found.group(3) + ending
            return "".join(lines)
    tail = text if text.endswith("\n") or not text else text + "\n"
    return tail + f'{key}="{value}"\n'


def set_key(path: Path, key: str, value: str, source: str, log_dir: Path | None = None) -> bool:
    """Записать ключ конфига; False — он уже такой, файл не тронут.

    Копия снимается последней перед записью: демон повторяет отказ каждую минуту, и копия
    до проверки права копилась бы на каждом отказе."""
    real = Path(os.path.realpath(path))
    with _one_writer(real.parent):   # чтение тоже под замком: иначе ключ соседа потерялся бы
        text = real.read_text(encoding="utf-8")
        if not text.strip():
            raise ValueError(f"{real} пуст: сперва верните его из копии")
        fresh = set_conf_key(text, key, value)
        if fresh == text:
            return False
        if конф.из_текста(fresh) != {**конф.из_текста(text), key: value}:
            raise ValueError(f"после правки {key} конфиг читается иначе — не записан")
        if not os.access(real, os.W_OK) and not os.access(real.parent, os.W_OK):
            raise PermissionError(f"нет права записи ни в {real}, ни в его каталог")
        снять_копию(path, log_dir)
        _write_locked(real, fresh)
    записать_журнал(source, {"ключ": key, "стало": value, "откуда": source}, log_dir)
    return True


def set_key_main(argv: list[str]) -> int:
    if len(argv) != 4:
        return отказ("запись-ключа", 2, "нужны <файл> <КЛЮЧ> <значение> <кто пишет>")
    path, key, value, source = argv
    try:
        set_key(Path(path), key, value, source)
    except (OSError, ValueError) as why:
        return отказ(source, 5, f"{key} не записан: {why}")
    return 0


def _selftest_set_key(check, home: Path) -> None:
    """БОЛЬНОЙ СЛУЧАЙ: демон повторял отказ записи раз в минуту, и каждый отказ оставлял копию."""
    closed, log = home / "etc-key", home / "log-key"
    closed.mkdir()
    conf = closed / "harness.conf"
    conf.write_text('A=1\nURL="старый" # адрес\n', encoding="utf-8")

    def copies() -> int:
        return len(list(log.glob("панель-копии/*")))

    def write(value: str):
        try:
            return set_key(conf, "URL", value, "проба", log)
        except PermissionError:
            return "отказ"

    fresh = 'A=1\nURL="новый" # адрес\n'
    os.chmod(closed, 0o555)
    try:
        check("ключ: каталог закрыт, файл свой — записан, комментарий цел, копия одна",
              (True, fresh, 1), (write("новый"), conf.read_text(encoding="utf-8"), copies()))
        check("ключ: значение то же — ни записи, ни копии", (False, 1), (write("новый"), copies()))
        os.chmod(conf, 0o444)
        check("БОЛЬНОЙ СЛУЧАЙ: права нет — отказ, файл цел, копия не прибавилась",
              ("отказ", fresh, 1), (write("третий"), conf.read_text(encoding="utf-8"), copies()))
    finally:
        os.chmod(closed, 0o755)
    _selftest_broken_write(check, home)


def _selftest_broken_write(check, home: Path) -> None:
    """БОЛЬНЫЕ СЛУЧАИ: место кончилось на середине, конфиг пуст, писателей двое."""
    import resource
    import threading

    place, log = home / "etc-broken", home / "log-broken"
    place.mkdir()
    conf = place / "harness.conf"
    before = "".join(f"KEY_{number}={number}\n" for number in range(40))
    conf.write_text(before, encoding="utf-8")
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)

    def with_limit(size: int, action) -> str:
        """Файл длиннее size не пишется: ядро отдаёт часть записи и отказ, как на полном диске."""
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, limits[1]))
        try:
            action()
            return "записано"
        except OSError:
            return "отказ"
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, limits)

    os.chmod(place, 0o555)
    try:
        said = with_limit(len(before) + 10,
                          lambda: записать_атомарно(conf, "NEW=1\n" + before + "TAIL=1\n"))
        check("БОЛЬНОЙ СЛУЧАЙ: место кончилось на середине записи — прежний текст возвращён целиком",
              ("отказ", before), (said, conf.read_text(encoding="utf-8")))
    finally:
        os.chmod(place, 0o755)

    said = with_limit(20, lambda: снять_копию(conf, log))
    check("БОЛЬНОЙ СЛУЧАЙ: копия не поместилась — огрызок не остался",
          ("отказ", []), (said, list((log / "панель-копии").iterdir())))

    log = home / "log-second"
    texts = [f"A={number}\n" for number in range(4)]
    for text in texts:   # четыре записи подряд короче секунды: хотя бы две делят метку времени
        conf.write_text(text, encoding="utf-8")
        снять_копию(conf, log)
    conf.write_text(before, encoding="utf-8")
    with_limit(20, lambda: снять_копию(conf, log))
    check("БОЛЬНОЙ СЛУЧАЙ: копии одной секунды не затирают друг друга, и отказ не уносит прежнюю", texts,
          [copy.read_text(encoding="utf-8") for copy in sorted((log / "панель-копии").iterdir())])

    held = os.open(place, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(held, fcntl.LOCK_EX)
    second = threading.Thread(target=set_key, args=(conf, "SECOND", "1", "проба", log))
    second.start()
    second.join(0.5)
    waited = second.is_alive()
    conf.write_text(before + "FIRST=1\n", encoding="utf-8")
    os.close(held)
    second.join(10)
    check("БОЛЬНОЙ СЛУЧАЙ: второй писатель ждёт первого, и ключи обоих на месте",
          (True, before + 'FIRST=1\nSECOND="1"\n'), (waited, conf.read_text(encoding="utf-8")))

    conf.write_text("", encoding="utf-8")
    check("БОЛЬНОЙ СЛУЧАЙ: конфиг пуст — отказ, а не файл из одного ключа", (5, ""),
          (set_key_main([str(conf), "URL", "x", "проба"]), conf.read_text(encoding="utf-8")))


def _selftest() -> int:
    import tempfile

    from selftest_cases import Cases
    случаи = Cases()
    проба = случаи.check

    with tempfile.TemporaryDirectory() as врем:
        дом = Path(врем)
        лог = дом / "log"
        файл = дом / "конфиг.conf"
        файл.write_text("KEY=старое\n", encoding="utf-8")
        os.chmod(файл, 0o640)

        копия = снять_копию(файл, лог)
        проба("копия снята до записи", "KEY=старое\n",
              копия.read_text(encoding="utf-8"))
        проба("копии нет у файла, которого не было", None,
              снять_копию(дом / "нет-такого", лог))

        ино_до = os.stat(файл).st_ino
        записать_атомарно(файл, "KEY=новое\n")
        проба("записано", "KEY=новое\n", файл.read_text(encoding="utf-8"))
        # Подмена, а не дозапись поверх: у os.replace новый inode, а у «скопировать
        # в существующий файл» — прежний. Разница и есть атомарность: читатель
        # (демон, сессия) видит либо старый файл целиком, либо новый целиком,
        # никогда половину.
        проба("файл подменён целиком (новый inode)", True,
              os.stat(файл).st_ino != ино_до)
        проба("права прежнего файла сохранены", 0o640,
              os.stat(файл).st_mode & 0o777)
        проба("временный файл не остался", False,
              (дом / "конфиг.conf.tmp").exists())
        проба("прежнее содержимое лежит в копии", "KEY=старое\n",
              копия.read_text(encoding="utf-8"))

        новый = дом / "новый.md"
        записать_атомарно(новый, "текст\n", права_нового=0o664)
        проба("новый файл получает свои права", 0o664,
              os.stat(новый).st_mode & 0o777)

        # БОЛЬНОЙ СЛУЧАЙ: запись не удалась — прежний файл обязан уцелеть, а
        # огрызок не остаться. Каталог только для чтения даёт настоящий отказ.
        закрытый = дом / "закрытый"
        закрытый.mkdir()
        цель = закрытый / "файл.conf"
        цель.write_text("живое\n", encoding="utf-8")
        os.chmod(цель, 0o444)
        os.chmod(закрытый, 0o500)
        try:
            записать_атомарно(цель, "новое\n")
            упало = False
        except OSError:
            упало = True
        finally:
            os.chmod(закрытый, 0o700)
        проба("отказ записи назван, а не проглочен", True, упало)
        проба("прежнее содержимое цело", "живое\n", цель.read_text(encoding="utf-8"))
        проба("огрызка не осталось", False, (закрытый / "файл.conf.tmp").exists())

        # БОЛЬНОЙ СЛУЧАЙ: harness.conf — симлинк из закрытого каталога (как
        # /etc/harness у root) в каталог агента. Запись обязана пройти в
        # настоящий файл, а ссылка — остаться ссылкой.
        свой = дом / "agent"
        свой.mkdir()
        настоящий = свой / "harness.conf"
        настоящий.write_text("K=1\n", encoding="utf-8")
        корень = дом / "etc"
        корень.mkdir()
        ссылка = корень / "harness.conf"
        ссылка.symlink_to(настоящий)
        os.chmod(корень, 0o500)
        try:
            проба("через симлинк в свой каталог права поднимать не надо", False,
                  надо_поднять_права([ссылка]) if not os.environ.get("PANEL_NO_SUDO") else False)
            записать_атомарно(ссылка, "K=2\n")
            итог = (ссылка.is_symlink(), настоящий.read_text(encoding="utf-8"))
        except OSError as беда:
            итог = ("отказ", str(беда))
        finally:
            os.chmod(корень, 0o700)
        проба("БОЛЬНОЙ СЛУЧАЙ: запись через симлинк — в настоящий файл, ссылка цела",
              (True, "K=2\n"), итог)

        # БОЛЬНОЙ СЛУЧАЙ: /etc/harness — каталог root, а harness.conf в нём —
        # файл агента (код 10 очереди 23.11: ключи не дописаны, хотя файл пишется).
        # Стенд «каталог 0555, файл 0644»: tmp рядом не положить, файл — можно.
        чужой = дом / "etc-root"
        чужой.mkdir()
        свой_файл = чужой / "harness.conf"
        свой_файл.write_text("A=1\nB=2\n", encoding="utf-8")
        os.chmod(свой_файл, 0o644)
        os.chmod(чужой, 0o555)
        try:
            проба("каталог закрыт, файл свой — права поднимать не надо", False,
                  надо_поднять_права([свой_файл]))
            записать_атомарно(свой_файл, "A=1\n")
            итог = (свой_файл.read_text(encoding="utf-8"), os.stat(свой_файл).st_mode & 0o777)
        except OSError as беда:
            итог = ("отказ", str(беда))
        finally:
            os.chmod(чужой, 0o755)
        проба("БОЛЬНОЙ СЛУЧАЙ: каталог закрыт, файл свой — записан на месте, короче прежнего",
              ("A=1\n", 0o644), итог)
        проба("на месте — огрызка tmp нет", False, (чужой / "harness.conf.tmp").exists())

        _selftest_set_key(проба, дом)

        записать_журнал("проба", {"ключ": "KEY", "было": "старое"}, лог)
        строки = (лог / "панель.jsonl").read_text(encoding="utf-8").splitlines()
        проба("журнал записан одной строкой", 1, len(строки))
        запись = json.loads(строки[0])
        проба("в журнале есть кто и когда", True,
              bool(запись.get("кто")) and bool(запись.get("ts")))

        проба("права поднимать не надо: файл свой", False,
              надо_поднять_права([файл]))
        os.chmod(закрытый, 0o500)
        проба("права поднять надо: каталог закрыт", True,
              надо_поднять_права([закрытый / "нет-файла"]))
        os.environ["PANEL_NO_SUDO"] = "1"
        проба("PANEL_NO_SUDO держит пробу на своих файлах", False,
              надо_поднять_права([закрытый / "нет-файла"]))
        os.environ.pop("PANEL_NO_SUDO", None)
        os.chmod(закрытый, 0o700)

        # Скрипт под sudo правит агент: от root он исполнялся бы кодом агента. Стенд sudo
        # пускает только форму из файла rule — новую (от агента) или прежнюю (от root).
        агент = конф.конфиг().get("AGENT_USER") or "agent"
        (дом / "bin").mkdir()
        (дом / "bin/sudo").write_text(
            '#!/bin/bash\nhome=$(cd "$(dirname "$0")/.." && pwd); shift\n'
            '[ "$1" = -l ] && { shift; probe=1; }\nas=root; [ "$1" = -u ] && { as=$2; shift 2; }\n'
            '[ "$as" = "$(cat "$home/rule")" ] || exit 1\n[ -n "${probe:-}" ] && exit 0\n'
            'echo "$as $*" > "$home/ran"\n', encoding="utf-8")
        os.chmod(дом / "bin/sudo", 0o755)
        прежний_путь = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{дом / 'bin'}{os.pathsep}{прежний_путь}"
        for правило, что in ((агент, "правило от агента — писатель идёт от агента"),
                             ("root", "стоит прежнее правило — писатель работает по нему")):
            (дом / "rule").write_text(правило, encoding="utf-8")
            (дом / "ran").unlink(missing_ok=True)
            поднять_права(Path("/x/write-key.py"), ["K", "1"])
            было = (дом / "ran").read_text(encoding="utf-8") if (дом / "ran").exists() else "не запущен"
            проба(что, f"{правило} /usr/bin/python3 /x/write-key.py K 1 --под-sudo\n", было)
        os.environ["PATH"] = прежний_путь

    print(f"SELFTEST: {'зелёный' if случаи.ok else 'КРАСНЫЙ'} ({случаи.paths} путей; "
          "среди них больной случай «запись не удалась — прежнее цело»)")
    return 0 if случаи.ok else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--set-key"]:
        sys.exit(set_key_main(sys.argv[2:]))
    sys.exit(_selftest() if "--selftest" in sys.argv else print(__doc__) or 0)
