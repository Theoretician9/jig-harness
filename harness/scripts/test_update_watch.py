#!/usr/bin/env python3
"""Проба демона update-watch целиком: что он делает с найденным обновлением по режиму.

Владелец 26.11: «надо чтобы автоматически все обновлялось под капотом». Самотест демона
судит чистую функцию решения; эта проба гоняет сам демон на своём стенде (свои
install.conf, harness.conf, ядро-подмена, канал-подмена) и смотрит, ЗВАЛ ли он
постановку: решение «ставить», не дошедшее до `update.py --поставить`, ничего не ставит.
Умолчание без ключа — то же, что у образца пакета: auto.

Дверь стенда: HARNESS_UPDATE_WATCH_PRIBOR — путь проверяемого демона (копия под мутацией).

Прогон:
    python3 scripts/test_update_watch.py
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parent.parent
ДЕМОН = Path(os.environ.get("HARNESS_UPDATE_WATCH_PRIBOR") or КОРЕНЬ / "harness" / "demons" / "update-watch.sh")
путей = неудач = 0

ЯДРО = '''#!/usr/bin/env python3
import sys
from pathlib import Path
with open(Path(__file__).with_name("zvany"), "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:] == ["--сверить"]:
    print("есть новое: коммит aaaa от 2026-11-26")
    sys.exit(3)
print("поставлено")
'''


def прогон(строка_режима: str, on_folder: bool = False, доводы: tuple = ()) -> tuple:
    """(зовы ядра и переключателя, канал, журнал) демона на стенде; строка_режима — что стоит в harness.conf."""
    with tempfile.TemporaryDirectory(prefix="proba-uw-") as врем:
        стенд = Path(врем)
        (стенд / "scripts").mkdir()
        (стенд / "hb").mkdir()
        (стенд / "scripts" / "update.py").write_text(ЯДРО, encoding="utf-8")
        (стенд / "scripts" / "switch-release.py").write_text(ЯДРО, encoding="utf-8")
        if on_folder:
            (стенд / ".harness" / "versions" / "v1").mkdir(parents=True)
            (стенд / ".harness" / "current").symlink_to("versions/v1")
        канал = стенд / "kanal"
        tg = стенд / "scripts" / "tg_send.sh"
        tg.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{канал}"\n', encoding="utf-8")
        tg.chmod(0o755)
        (стенд / "install.conf").write_text(
            f'PROJECT_DIR="{стенд}"\nHEARTBEAT_DIR="{стенд / "hb"}"\nLOG_DIR="{стенд}"\n', encoding="utf-8")
        (стенд / "harness.conf").write_text(строка_режима, encoding="utf-8")
        окружение = {к: з for к, з in os.environ.items()
                     if к not in ("UPDATE_MODE", "PROJECT_DIR", "HEARTBEAT_DIR", "LOG_DIR",
                                  "INSTALL_CONF", "HARNESS_HOME")}
        окружение.update(HARNESS_INSTALL_CONF=str(стенд / "install.conf"),
                         HARNESS_CONF=str(стенд / "harness.conf"))
        готово = subprocess.run(["bash", str(ДЕМОН), *доводы], env=окружение, capture_output=True,
                                text=True, timeout=60)
        зовы = стенд / "scripts" / "zvany"
        return ((зовы.read_text(encoding="utf-8").splitlines() if зовы.is_file() else []),
                (канал.read_text(encoding="utf-8") if канал.is_file() else ""),
                готово.stdout + готово.stderr)


def случай(имя: str, режим: str, ставит: bool) -> None:
    global путей, неудач
    зовы, канал, журнал = прогон(режим)
    поставил = "--поставить" in зовы
    сверил = "--сверить" in зовы
    if сверил and поставил == ставит:
        путей += 1
        print(f"  ок    {имя}")
    else:
        неудач += 1
        print(f"  ПЛОХО {имя}: зовы ядра {зовы}, канал {канал!r}, журнал {журнал[-300:]!r}")


случай("БОЛЬНОЙ СЛУЧАЙ: режим auto — демон зовёт update.py --поставить", 'UPDATE_MODE="auto"\n', True)
случай("БОЛЬНОЙ СЛУЧАЙ: ключа UPDATE_MODE нет — умолчание как у образца, ставит само",
       'LANG_LEVEL=auto\n', True)
случай("режим manual — демон только сверяет, не ставит", 'UPDATE_MODE="manual"\n', False)
случай("режим ask — демон только сверяет, не ставит", 'UPDATE_MODE="ask"\n', False)


def on_version_folder(имя: str, режим: str, ждём: list, доводы: tuple = ()) -> None:
    global путей, неудач
    зовы, _канал, журнал = прогон(режим, on_folder=True, доводы=доводы)
    хорошо = зовы == ждём
    путей, неудач = путей + хорошо, неудач + (not хорошо)
    print(f"  {'ок   ' if хорошо else 'ПЛОХО'} {имя}" + ("" if хорошо else f": зовы {зовы}, журнал {журнал[-300:]!r}"))


on_version_folder("копия на папке версии: auto — переключатель, прежней постановки нет", 'UPDATE_MODE="auto"\n',
                  ["--досмотреть", "--взять", "--свежую", "--прибрать", "--сверить"])
on_version_folder("копия на папке версии: manual — сама не переключает", 'UPDATE_MODE="manual"\n',
                  ["--досмотреть", "--сверить"])
on_version_folder("старт диспетчера доводит оборванный присмотр", 'UPDATE_MODE="auto"\n',
                  ["--оборвана", "--досмотреть"], ("--оборвана",))

print(f"СТОРОЖ ОБНОВЛЕНИЙ: путей {путей}, неудач {неудач}")
sys.exit(1 if неудач else 0)
