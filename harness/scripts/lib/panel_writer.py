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

    python3 scripts/lib/panel_writer.py --selftest
"""
from __future__ import annotations

import datetime
import json
import os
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
    метка = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    копия = каталог / f"{файл.name}.{метка}"
    копия.write_bytes(файл.read_bytes())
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


def записать_атомарно(файл: Path, текст: str, права_нового: int = 0o664) -> None:
    """tmp → chmod/chown по прежнему файлу → replace.

    Атомарность здесь не украшение: панель пишет файлы, которые в этот же
    момент читают демоны и сама сессия. Половина файла = сломанный конфиг.
    Права и хозяин берутся у ПРЕЖНЕГО файла, а для нового — у его каталога.
    """
    # Симлинк раскрывается: replace по самой ссылке заменил бы её обычным
    # файлом в каталоге, куда писать нельзя, и связь с настоящим потерялась бы.
    файл = Path(os.path.realpath(файл))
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
    запись одним write и усечение ПОСЛЕ неё — файл не бывает пустым, а копию
    прежнего вызывающий снимает до записи (снять_копию пишет её в журналы,
    не рядом)."""
    данные = текст.encode("utf-8")
    with open(файл, "r+b") as fh:
        fh.write(данные)
        fh.truncate(len(данные))
        fh.flush()
        os.fsync(fh.fileno())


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
    sys.exit(_selftest() if "--selftest" in sys.argv else print(__doc__) or 0)
