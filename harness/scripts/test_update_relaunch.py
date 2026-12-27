#!/usr/bin/env python3
"""Постановку обновления ведёт НОВАЯ версия обновлятора.

Находка копии сети 14.11.2026: 0.12.1 не вставал — ворота «до»
звал СТАРЫЙ scripts/update.py копии (предел 1800 с, вывод в буфер), и починки
0.12.1 до этого места не доходили: новый код ещё не стоял.

Стенд — свой каталог proba-update-relaunch-*: публичная сборка (голый
репозиторий) с двумя коммитами, пакет-клон и копия-проект. Внешнее (sudo,
systemctl) — заглушки первыми в PATH, раскладчик и ворота — заглушки стенда.
Обновлятор берётся РЯДОМ с пробой: из копии дерева проба судит мутанта.

Случаи:
  Р1 копия зовёт свой update.py прежним путём — ворота гонит обновлятор новой
     версии, метка перезапуска доходит до ворот, релиз встал;
  Р2 команда перехода (КОМАНДА_ПЕРЕХОДА) ставит новый релиз на копии, чей
     update.py перезапускаться не умеет;
  Р3 метка в окружении — второго перезапуска нет; обновлятор не менялся —
     перезапуска нет;
  Р4 предел ворот — ключ harness.conf, ход ворот виден в журнале, пока они идут,
     оборванные пределом ворота убиты вместе с детьми.
  Р9 соседи, которых обновлятор зовёт через _соседний, грузятся из извлечения
     прежнего обновлятора (только update.py, lib, config);
  Р10 у копии обновлятор одним файлом, без частей в lib: выпуск с частями встаёт;
  Р11 прежний обновлятор исполняет только свои части, новый — только свои, все до одной.

Обновлятор здесь — update.py вместе с частями lib/updater_*.py; список частей берётся
разбором его кортежа PARTS. Версия стенда — словарь {путь под scripts: текст}.

Прогон: python3 scripts/test_update_relaunch.py   (0 — все случаи прошли)
"""
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPDATER = HERE / "update.py"
LIB = HERE / "lib"
sys.path.insert(0, str(LIB))
from stand import git_with  # noqa: E402

git = git_with(timeout=60)
# Конфиги лежат иначе в проекте (harness/config) и в пакете (config рядом со scripts).
CONFIG = next(p for p in (HERE.parent / "harness" / "config", HERE.parent / "config") if p.is_dir())
CONFIG_FILES = ("process-library.json", "process-library.yaml", "system-jobs.yaml", "copy-layer.yaml")
NEW_MARK = "[обновление] ворота идут ("
B_MARK = "[обновление] ворота идут [версия Б] ("
RELAUNCH_LINE = "постановку ведёт обновлятор новой версии"
RELAUNCH_CALL = "        _перезапуститься_новой_версией(argv)\n"
ENTRY = "update.py"

случаев = неудач = 0


def судить(имя: str, беды: list) -> None:
    global случаев, неудач
    случаев += 1
    if беды:
        неудач += 1
        print(f"ПЛОХО · {имя}")
        for беда in беды:
            print(f"    {беда}")
    else:
        print(f"ок  · {имя}")


def заменить_раз(версия: dict, было: str, стало: str) -> dict:
    """Версия стенда — обновлятор пробы с одной правкой; не нашлась ровно одна — стенд неверен."""
    всего = sum(текст.count(было) for текст in версия.values())
    if всего != 1:
        raise RuntimeError(f"стенд: «{было.strip()}» встречается {всего} раз, ждали 1")
    return {путь: текст.replace(было, стало) for путь, текст in версия.items()}


def узел_частей() -> tuple:
    """(кортеж PARTS, цикл, который исполняет части) — разбором точки входа."""
    тело = ast.parse(UPDATER.read_text(encoding="utf-8")).body
    кортежи = [ast.literal_eval(узел.value) for узел in тело if isinstance(узел, ast.Assign)
               and any(isinstance(цель, ast.Name) and цель.id == "PARTS" for цель in узел.targets)]
    циклы = [узел for узел in тело if isinstance(узел, ast.For)
             and isinstance(узел.iter, ast.Name) and узел.iter.id == "PARTS"]
    if len(кортежи) != 1 or not кортежи[0] or len(циклы) != 1:
        raise RuntimeError(f"в update.py кортежей PARTS {len(кортежи)}, циклов по нему {len(циклы)}, "
                           "ждали по одному и непустой кортеж — проба судит пустое")
    return кортежи[0], циклы[0]


def новый_обновлятор() -> dict:
    """Обновлятор пробы: точка входа и её части. Часть на диске вне PARTS — тоже беда:
    она едет в копию и не исполняется."""
    части = [f"lib/updater_{имя}.py" for имя in узел_частей()[0]]
    на_диске = {f"lib/{файл.name}" for файл in LIB.glob("updater_*.py")}
    if set(части) != на_диске:
        raise RuntimeError(f"PARTS и lib/updater_*.py разошлись: {sorted(set(части) ^ на_диске)}")
    return {путь: (HERE / путь).read_text(encoding="utf-8") for путь in (ENTRY, *части)}


def версия_б() -> dict:
    """Новый релиз: обновлятор пробы, чьи ворота узнаются по метке «[версия Б]»."""
    return заменить_раз(новый_обновлятор(), NEW_MARK, B_MARK)


def старый_обновлятор() -> dict:
    """Обновлятор копии, который перезапускаться не умеет."""
    return заменить_раз(новый_обновлятор(), RELAUNCH_CALL, "        pass\n")


def цельный_обновлятор() -> dict:
    """Обновлятор одним файлом, каким он стоит у копий: части раскрыты на месте своего цикла."""
    версия, цикл = новый_обновлятор(), узел_частей()[1]
    строки = версия.pop(ENTRY).splitlines(keepends=True)
    # За циклом стоит уборка его переменных: без цикла ей убирать нечего.
    конец = next(н for н in range(цикл.end_lineno, len(строки)) if строки[н].startswith("del _part"))
    return {ENTRY: "".join([*строки[:цикл.lineno - 1], *версия.values(), *строки[конец + 1:]])}


def положить_обновлятор(скрипты: Path, версия: dict) -> None:
    """lib без частей обновлятора, а их и точку входа — из версии стенда."""
    if not (скрипты / "lib").exists():
        shutil.copytree(LIB, скрипты / "lib", ignore=shutil.ignore_patterns("__pycache__", "updater_*.py"))
    for путь, текст in версия.items():
        (скрипты / путь).write_text(текст, encoding="utf-8")


def чужие_файлы(стенд, версия: dict) -> list:
    """Файлы обновлятора в проекте, которые не из этой версии."""
    скрипты = стенд.проект / "scripts"
    return [путь for путь, текст in версия.items()
            if not (скрипты / путь).is_file() or (скрипты / путь).read_text(encoding="utf-8") != текст]


LAYOUT_STUB = """#!/bin/bash
# Раскладчик стенда: кладёт обновлятор пакета в проект, как настоящий.
set -e
here="$(cd "$(dirname "$0")" && pwd)"
cp "$here/scripts/update.py" "$STAND_PROJECT/scripts/update.py"
cp -r "$here/scripts/lib/." "$STAND_PROJECT/scripts/lib/"
"""


def зовы_соседей() -> list:
    """(имя, файл) каждого зова _соседний в точке входа и частях."""
    зовы = [пара for текст in новый_обновлятор().values()
            for пара in re.findall(r"""_соседний\(["']([^"']+)["'], ["']([^"']+)["']\)""", текст)]
    if not зовы:
        raise RuntimeError("в обновляторе не найдено ни одного зова _соседний — проба судит пустое")
    return list(dict.fromkeys(зовы))


def соседи_обновлятора() -> list:
    """Файлы рядом с update.py, которые грузит обновлятор (_соседний), и то, что грузят они, —
    по именам «*.py» в их тексте. Релиз и проект стенда без них не ставятся."""
    найдено = [файл for _, файл in зовы_соседей()]
    очередь = list(найдено)
    while очередь:
        текст = (HERE / очередь.pop()).read_text(encoding="utf-8")
        for имя in re.findall(r'"([\w.-]+\.py)"', текст):
            if имя not in найдено and (HERE / имя).is_file():
                найдено.append(имя)
                очередь.append(имя)
    return найдено


def положить_соседей(скрипты: Path) -> None:
    for имя in соседи_обновлятора():
        shutil.copy2(HERE / имя, скрипты / имя)


def положить_релиз(исток: Path, обновлятор: dict, метка: str) -> str:
    скрипты = исток / "harness" / "scripts"
    скрипты.mkdir(parents=True, exist_ok=True)
    первый = not (скрипты / "lib").exists()
    положить_обновлятор(скрипты, обновлятор)
    if первый:
        положить_соседей(скрипты)
        конф = исток / "harness" / "config"
        конф.mkdir(parents=True)
        for имя in CONFIG_FILES:
            shutil.copy2(CONFIG / имя, конф / имя)
        раскладчик = исток / "harness" / "razlozhit-harnes.sh"
        раскладчик.write_text(LAYOUT_STUB, encoding="utf-8")
        раскладчик.chmod(0o755)
    (исток / "harness" / "версия.txt").write_text(метка + "\n", encoding="utf-8")
    git(исток, "add", "-A")
    git(исток, "commit", "-q", "-m", f"релиз {метка}")
    git(исток, "push", "-q", "origin", "master")
    return git(исток, "rev-parse", "HEAD")


class Стенд:
    """Публичная сборка из двух коммитов, пакет на первом, копия со своим обновлятором."""

    def __init__(self, *, у_копии: dict, релиз_а: dict, релиз_б: dict, предел: int = 120):
        self.корень = Path(tempfile.mkdtemp(prefix="proba-update-relaunch-"))
        к = self.корень
        публичный = к / "public.git"
        git(к, "init", "-q", "--bare", "-b", "master", str(публичный))
        исток = к / "src"
        git(к, "clone", "-q", str(публичный), str(исток))
        git(исток, "config", "user.email", "proba@harness")
        git(исток, "config", "user.name", "proba")
        self.коммит_а = положить_релиз(исток, релиз_а, "А")
        self.пакет = к / "package"
        git(к, "clone", "-q", str(публичный), str(self.пакет))
        self.коммит_б = положить_релиз(исток, релиз_б, "Б")

        self.проект = к / "project"
        скрипты = self.проект / "scripts"
        скрипты.mkdir(parents=True)
        положить_обновлятор(скрипты, у_копии)
        self.вызовы_ворот = к / "gates-calls"
        self.без_итога = к / "gates-no-total"
        (скрипты / "gates.sh").write_text(
            "#!/bin/bash\n"
            f"printf '%s\\n' \"${{HARNESS_UPDATE_RELAUNCHED:-нет}}\" >> '{self.вызовы_ворот}'\n"
            "echo '=== ворота стенда ==='\n"
            "echo '  ок · шаг первый'\n"
            f"sleep \"${{STAND_GATES_SLEEP:-0}}\" & echo $! > '{к / 'gates-sleep.pid'}'; wait\n"
            f"cat '{к / 'gates-extra'}' 2>/dev/null\n"
            f"[ -f '{self.без_итога}' ] || {{ echo '=== итог: зелёных 1, красных 0 ==='; "
            f"python3 '{к / 'journal_gates.py'}'; }}\n",
            encoding="utf-8")
        # Журналы, как пишет настоящий gates.sh: проверки — в GATES_TIMING_DIR или LOG_DIR,
        # итог — в LOG_DIR. Красные — строки «  ПЛОХО · имя» из gates-extra.
        (к / "journal_gates.py").write_text(f"""import json, os, re
from datetime import datetime
from pathlib import Path
журналы = Path({str(к / 'log')!r})
сейчас = datetime.now().astimezone().isoformat(timespec="seconds")
прогон = сейчас + " " + str(os.getpid())
доп = Path({str(к / 'gates-extra')!r})
красные = re.findall(r"^  ПЛОХО · (\\S+)", доп.read_text(encoding="utf-8"), re.M) if доп.is_file() else []
место = Path(os.environ.get("GATES_TIMING_DIR") or журналы)
with open(место / "gates-timing.jsonl", "a", encoding="utf-8") as ж:
    for имя in ["секреты", *красные]:
        ж.write(json.dumps({{"v": 1, "ts": сейчас, "event": "gate.check",
                            "outcome": "refused" if имя in красные else "ok",
                            "data": {{"name": имя, "run": прогон}}}}, ensure_ascii=False) + "\\n")
with open(журналы / "ворота-итог.jsonl", "a", encoding="utf-8") as ж:
    ж.write(json.dumps({{"ts": сейчас, "режим": "обычный", "зелёных": 1, "красных": len(красные)}},
                       ensure_ascii=False) + "\\n")
""", encoding="utf-8")
        (скрипты / "install-new.py").write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
        конф_проекта = self.проект / "harness" / "config"
        конф_проекта.mkdir(parents=True)
        (конф_проекта / "mechanisms.yaml").write_text("механизмы: []\n", encoding="utf-8")
        for имя in CONFIG_FILES:
            shutil.copy2(CONFIG / имя, конф_проекта / имя)
        # Набор S ворот до раскладки: одна проверка, которая на стенде не краснеет.
        (конф_проекта / "copy-subject-checks.yaml").write_text(
            "проверки:\n  - {имя: гигиена, предмет: данные, почему: стенд}\n", encoding="utf-8")
        shutil.copy2(HERE / "service-only-diff.py", скрипты / "service-only-diff.py")
        положить_соседей(скрипты)

        дом = к / "home"
        установка = дом / ".harness"
        установка.mkdir(parents=True)
        self.журналы = к / "log"
        (self.журналы / "locks").mkdir(parents=True)
        (установка / "install.conf").write_text(
            f'PROJECT_DIR="{self.проект}"\nPROJECT_NAME="стенд"\nAGENT_USER="proba"\n'
            f'LOG_DIR="{self.журналы}"\nSTATE_DIR="{к / "state"}"\n', encoding="utf-8")
        (установка / "harness.conf").write_text(
            f'STARTER_DIR="{self.пакет}"\nBACKUP_DIR="{к / "backups"}"\n'
            f'UPDATE_GATES_TIMEOUT_SEC="{предел}"\nDAEMON_OWNED_PATHS="память/"\n', encoding="utf-8")
        заглушки = к / "bin"
        заглушки.mkdir()
        for имя in ("sudo", "systemctl"):
            (заглушки / имя).write_text(
                f"#!/bin/bash\nprintf '%s\\n' \"$(basename \"$0\") $*\" >> '{к / 'external-calls'}'\nexit 1\n",
                encoding="utf-8")
            (заглушки / имя).chmod(0o755)
        (к / "tmp").mkdir()
        self.версия = к / "version.json"
        self.окружение = {
            "PATH": f"{заглушки}:/usr/local/bin:/usr/bin:/bin", "HOME": str(дом),
            "HARNESS_HOME": str(установка), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
            "HARNESS_TG_SEND": "", "HARNESS_ALERT_TASK": "/bin/true",
            "HARNESS_VERSION_FILE": str(self.версия), "TMPDIR": str(к / "tmp"),
            "PYTHONDONTWRITEBYTECODE": "1", "STAND_PROJECT": str(self.проект)}

    def пустить(self, команда: list, **ещё) -> subprocess.CompletedProcess:
        return subprocess.run(команда, cwd=str(self.проект), env={**self.окружение, **ещё},
                              capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)

    def поставить(self, **ещё) -> subprocess.CompletedProcess:
        return self.пустить([sys.executable, str(self.проект / "scripts" / "update.py"), "--поставить"], **ещё)

    def записать_основу(self, красные=(), *, давность=timedelta(hours=3), режим="обычный") -> None:
        """Прошлый законченный полный прогон ворот установки: проверки и итог за ними."""
        # Основа судится по sha итога и HEAD проекта: проект стенда — свой репозиторий с одним коммитом.
        if not (self.проект / ".git").exists():
            git(self.проект, "init", "-q", "-b", "master")
            git(self.проект, "-c", "user.email=p@h", "-c", "user.name=proba", "add", "-A")
            git(self.проект, "-c", "user.email=p@h", "-c", "user.name=proba", "commit", "-q", "-m", "стенд")
        sha = git(self.проект, "rev-parse", "HEAD")
        конец = datetime.now().astimezone() - давность
        прогон = f"{(конец - timedelta(minutes=30)).isoformat(timespec='seconds')} 4242"
        with open(self.журналы / "gates-timing.jsonl", "a", encoding="utf-8") as журнал:
            for имя in ("секреты", "гигиена", *красные):
                журнал.write(json.dumps({
                    "v": 1, "ts": конец.isoformat(timespec="seconds"), "src": "scripts/gates.sh",
                    "event": "gate.check", "outcome": "refused" if имя in красные else "ok",
                    "data": {"name": имя, "run": прогон, "secs": 1.0, "rc": 1 if имя in красные else 0}},
                    ensure_ascii=False) + "\n")
        with open(self.журналы / "ворота-итог.jsonl", "a", encoding="utf-8") as итог:
            итог.write(json.dumps({"ts": (конец + timedelta(seconds=3)).isoformat(timespec="seconds"),
                                   "режим": режим, "sha": sha, "зелёных": 2, "красных": len(красные)},
                                  ensure_ascii=False) + "\n")

    def ворота_дадут(self, *строки) -> None:
        (self.корень / "gates-extra").write_text("".join(f"{с}\n" for с in строки), encoding="utf-8")

    def ворота_звали(self) -> list:
        return (self.вызовы_ворот.read_text(encoding="utf-8").split()
                if self.вызовы_ворот.is_file() else [])

    def версия_записана(self) -> str:
        return self.версия.read_text(encoding="utf-8") if self.версия.is_file() else ""

    def пакет_на(self) -> str:
        return git(self.пакет, "rev-parse", "HEAD")

    def убрать(self) -> None:
        shutil.rmtree(self.корень, ignore_errors=True)


def вывод(готово) -> str:
    return (готово.stdout or "") + (готово.stderr or "")


def хвост(готово) -> str:
    return " | ".join(вывод(готово).strip().splitlines()[-6:])


def извлечения_остались(стенд) -> list:
    return sorted(п.name for п in (стенд.корень / "tmp").iterdir())


def случай_р1():
    """Копия на А зовёт свой update.py; в публичной Б — ворота гонит обновлятор Б."""
    стенд = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б())
    try:
        готово = стенд.поставить()
        текст, беды = вывод(готово), []
        if B_MARK not in текст:
            беды.append(f"ворота гнал не обновлятор новой версии (метки «[версия Б]» нет): {хвост(готово)}")
        if текст.count(RELAUNCH_LINE) != 1:
            беды.append(f"строк о перезапуске {текст.count(RELAUNCH_LINE)}, ждали 1")
        звали = стенд.ворота_звали()
        if звали != [стенд.коммит_б] * 2:
            беды.append(f"ворота «до» и «после» без метки коммита Б: {звали}")
        if готово.returncode != 0 or стенд.коммит_б not in стенд.версия_записана():
            беды.append(f"релиз Б не встал (код {готово.returncode}): {хвост(готово)}")
        if стенд.пакет_на() != стенд.коммит_б:
            беды.append("пакет не на коммите Б")
        if чужие_файлы(стенд, версия_б()):
            беды.append(f"в проекте не обновлятор Б: {чужие_файлы(стенд, версия_б())}")
        if извлечения_остались(стенд):
            беды.append(f"извлечение обновлятора не убрано: {извлечения_остались(стенд)}")
        return беды
    finally:
        стенд.убрать()


def команда_перехода() -> str:
    спец = importlib.util.spec_from_file_location("обновление_пробы", UPDATER)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль.КОМАНДА_ПЕРЕХОДА


def случай_р2():
    """У копии обновлятор без перезапуска; команда перехода ставит релиз Б его обновлятором."""
    стенд = Стенд(у_копии=старый_обновлятор(), релиз_а=старый_обновлятор(), релиз_б=версия_б())
    try:
        готово = стенд.пустить(["bash", "-c", команда_перехода().format(проект=стенд.проект)])
        текст, беды = вывод(готово), []
        if готово.returncode != 0 or стенд.коммит_б not in стенд.версия_записана():
            беды.append(f"команда перехода не поставила релиз Б (код {готово.returncode}): {хвост(готово)}")
        if B_MARK not in текст or NEW_MARK in текст:
            беды.append(f"ворота гнал не обновлятор Б: {хвост(готово)}")
        if стенд.пакет_на() != стенд.коммит_б:
            беды.append("пакет не на коммите Б")
        if чужие_файлы(стенд, версия_б()):
            беды.append("в проекте не обновлятор Б — следующее обновление снова поведёт старый")
        if извлечения_остались(стенд):
            беды.append(f"извлечение команды перехода не убрано: {извлечения_остались(стенд)}")
        return беды
    finally:
        стенд.убрать()


def случай_р2_без_поддержки():
    """В публичной сборке обновлятор без перезапуска — команда перехода отказывает, пакет не тронут."""
    # Релиз до договора перезапуска (как 0.12.1): имени метки в его обновляторе нет.
    до_договора = {путь: текст.replace("HARNESS_UPDATE_RELAUNCHED", "HARNESS_UPDATE_NONE")
                   for путь, текст in старый_обновлятор().items()}
    стенд = Стенд(у_копии=старый_обновлятор(), релиз_а=старый_обновлятор(), релиз_б=до_договора)
    try:
        готово = стенд.пустить(["bash", "-c", команда_перехода().format(проект=стенд.проект)])
        беды = []
        if готово.returncode == 0:
            беды.append("команда перехода прошла на релизе без перезапуска")
        if "ещё нет обновлятора" not in вывод(готово):
            беды.append(f"отказ не назван словами: {хвост(готово)}")
        if стенд.пакет_на() != стенд.коммит_а or стенд.ворота_звали():
            беды.append("пакет тронут или ворота звались")
        return беды
    finally:
        стенд.убрать()


def случай_р3_метка():
    """Метка перезапуска в окружении — обновлятор копии ведёт сам, второго exec нет."""
    стенд = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б())
    try:
        стенд.без_итога.write_text("", encoding="utf-8")
        готово = стенд.поставить(HARNESS_UPDATE_RELAUNCHED="уже")
        текст, беды = вывод(готово), []
        if RELAUNCH_LINE in текст or B_MARK in текст:
            беды.append(f"при метке в окружении обновлятор перезапустился: {хвост(готово)}")
        if NEW_MARK not in текст:
            беды.append(f"ворота копии не шли: {хвост(готово)}")
        return беды
    finally:
        стенд.убрать()


def случай_р3_тот_же():
    """Новый релиз с тем же обновлятором — перезапуска нет."""
    стенд = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=новый_обновлятор())
    try:
        стенд.без_итога.write_text("", encoding="utf-8")
        готово = стенд.поставить()
        беды = []
        if RELAUNCH_LINE in вывод(готово):
            беды.append(f"обновлятор не менялся, а перезапуск был: {хвост(готово)}")
        if стенд.ворота_звали() != ["нет"]:
            беды.append(f"ворота шли не одним прогоном без метки: {стенд.ворота_звали()}")
        return беды
    finally:
        стенд.убрать()


def живой(файл_pid: Path) -> bool:
    """Процесс из файла жив и не зомби."""
    try:
        стат = Path(f"/proc/{int(файл_pid.read_text())}/stat").read_text()
    except (OSError, ValueError):
        return False
    return стат.rsplit(")", 1)[1].split()[0] != "Z"


def добить(файл_pid: Path) -> None:
    if живой(файл_pid):
        os.kill(int(файл_pid.read_text()), 9)


def случай_р4():
    """Предел из harness.conf, ход ворот виден, пока идут; по пределу убита вся группа."""
    стенд = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б(), предел=4)
    try:
        журнал = стенд.журналы / "update-gates-before.log"
        процесс = subprocess.Popen(
            [sys.executable, str(стенд.проект / "scripts" / "update.py"), "--поставить"],
            cwd=str(стенд.проект), env={**стенд.окружение, "STAND_GATES_SLEEP": "40"},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL)
        # Часы предела идут от старта ворот: на загруженной машине шаги до них длятся минуту и дольше.
        старт, начало, виден_ход = time.monotonic(), None, False
        while процесс.poll() is None and time.monotonic() - (начало or старт) < (60 if начало else 240):
            if начало is None and (стенд.корень / "gates-sleep.pid").is_file():
                начало = time.monotonic()
            if журнал.is_file() and "шаг первый" in журнал.read_text(encoding="utf-8", errors="replace"):
                виден_ход = True
            time.sleep(0.2)
        if процесс.poll() is None:
            процесс.kill()
        текст = процесс.communicate()[0]
        прошло = time.monotonic() - (начало or старт)
        беды = [] if начало else ["ворота не начались за 240 с"]
        if not виден_ход:
            беды.append(f"в журнале {журнал.name} хода ворот не было, пока они шли")
        if "предел 4 с" not in текст or "UPDATE_GATES_TIMEOUT_SEC" not in текст:
            беды.append(f"отказ не называет предел из harness.conf: {' | '.join(текст.strip().splitlines()[-4:])}")
        if прошло > 30:
            беды.append(f"ворота не оборваны пределом 4 с: шли {прошло:.0f} с")
        time.sleep(0.5)
        if живой(стенд.корень / "gates-sleep.pid"):
            беды.append("дети оборванных ворот живы: sleep стенда пережил предел")
        if стенд.пакет_на() != стенд.коммит_а:
            беды.append("ворота «до» оборваны, а пакет тронут")
        return беды
    finally:
        добить(стенд.корень / "gates-sleep.pid")
        стенд.убрать()


def поставить_за(стенд, сон: int) -> tuple:
    начало = time.monotonic()
    готово = стенд.поставить(STAND_GATES_SLEEP=str(сон))
    return готово, time.monotonic() - начало


def случай_р5():
    """Есть свежий полный прогон: до обновления gates.sh не зовётся, после — ровно раз.
    Замер: ворота стенда по 3 с — постановка с основой против постановки без неё."""
    с_основой = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б())
    без_основы = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б())
    try:
        с_основой.записать_основу(красные=("среда",))
        готово, быстро = поставить_за(с_основой, 3)
        _, долго = поставить_за(без_основы, 3)
        беды = []
        if с_основой.ворота_звали() != [с_основой.коммит_б]:
            беды.append(f"gates.sh звался {len(с_основой.ворота_звали())} раз, ждали один — после")
        if готово.returncode != 0 or с_основой.коммит_б not in с_основой.версия_записана():
            беды.append(f"релиз не встал на основе прошлого прогона: {хвост(готово)}")
        if "основа — ночные ворота" not in вывод(готово):
            беды.append("журнал постановки не называет основу")
        if len(без_основы.ворота_звали()) != 2:
            беды.append(f"без основы ворота до обновления не шли: {без_основы.ворота_звали()}")
        print(f"    замер: ворота стенда 3 с — с основой {быстро:.1f} с (прогонов "
              f"{len(с_основой.ворота_звали())}), без основы {долго:.1f} с (прогонов "
              f"{len(без_основы.ворота_звали())})")
        return беды
    finally:
        с_основой.убрать()
        без_основы.убрать()


def случай_р6():
    """Новая красная после — полный откат; вторая попытка не берёт откаченный прогон основой."""
    стенд = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б())
    try:
        стенд.записать_основу(красные=("среда",))
        стенд.ворота_дадут("  ПЛОХО · среда", "  ПЛОХО · новая")
        беды = []
        for попытка in (1, 2):
            готово = стенд.поставить()
            if готово.returncode == 0 or стенд.версия_записана():
                беды.append(f"попытка {попытка}: новая красная, а релиз встал: {хвост(готово)}")
            if стенд.пакет_на() != стенд.коммит_а:
                беды.append(f"попытка {попытка}: пакет не откачен на А")
            if чужие_файлы(стенд, новый_обновлятор()):
                беды.append(f"попытка {попытка}: в проекте не прежний обновлятор")
            # Попытка — прогон «после» и один повтор его новой красной (update.py, _простить_флейки).
            if len(стенд.ворота_звали()) != 2 * попытка:
                беды.append(f"попытка {попытка}: прогонов ворот {len(стенд.ворота_звали())}, ждали {2 * попытка}")
        return беды
    finally:
        стенд.убрать()


def случай_р7():
    """Красная, что была в основе, — не новая: релиз встаёт. Основа — ПОСЛЕДНИЙ прогон:
    прогон двухдневной давности без красных её не подменяет."""
    стенд = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б())
    try:
        стенд.записать_основу(давность=timedelta(days=2))
        стенд.записать_основу(красные=("среда",))
        стенд.ворота_дадут("  ПЛОХО · среда")
        готово = стенд.поставить()
        if готово.returncode != 0 or стенд.коммит_б not in стенд.версия_записана():
            return [f"красная основы прочтена новой — откат: {хвост(готово)}"]
        return []
    finally:
        стенд.убрать()


def случай_р8():
    """Основы нет годной — старая (8 суток), выборочная или оборванная: ворота идут до обновления."""
    беды = []
    for что, запись in (("8 суток", {"давность": timedelta(days=8)}),
                        ("хакатон", {"режим": "хакатон"}),
                        ("оборванный", None)):
        стенд = Стенд(у_копии=новый_обновлятор(), релиз_а=новый_обновлятор(), релиз_б=версия_б())
        try:
            if запись is None:
                стенд.записать_основу()
                (стенд.журналы / "ворота-итог.jsonl").unlink()
            else:
                стенд.записать_основу(**запись)
            стенд.поставить()
            if len(стенд.ворота_звали()) != 2:
                беды.append(f"{что}: прогон принят основой, ворот до обновления не было")
        finally:
            стенд.убрать()
    return беды


СОСЕДИ_ЗОВ = """
import os, runpy, sys
модуль = runpy.run_path(sys.argv[1])
for имя, файл in zip(sys.argv[2::2], sys.argv[3::2]):
    модуль["_соседний"](имя, файл)
    print("ок", файл)
"""


def случай_р9():
    """Каждый сосед, которого обновлятор зовёт через _соседний, грузится из извлечения:
    его делает ПРЕЖНИЙ обновлятор (или команда перехода) только из update.py, lib и config.
    Поезд 09.12.2026: check-harness-clean.py не найден — стенд копии не ставился."""
    соседи = зовы_соседей()
    корень = Path(tempfile.mkdtemp(prefix="proba-update-neighbours-"))
    try:
        пакет = корень / "package"
        скрипты = пакет / "harness" / "scripts"
        shutil.copytree(HERE, скрипты, ignore=shutil.ignore_patterns("__pycache__", "*.log"),
                        symlinks=True)
        shutil.copytree(CONFIG, пакет / "harness" / "config")
        git(пакет, "init", "-q", "-b", "master")
        git(пакет, "add", "-A")
        git(пакет, "-c", "user.email=proba@harness", "-c", "user.name=proba",
            "commit", "-q", "-m", "релиз")
        коммит = git(пакет, "rev-parse", "HEAD")
        извлечение = корень / "harness-update-new-proba"
        извлечение.mkdir()
        архив = subprocess.run(["git", "archive", "--format=tar", коммит, "--",
                                "harness/scripts/update.py", "harness/scripts/lib", "harness/config"],
                               cwd=str(пакет), capture_output=True, timeout=120, check=True)
        subprocess.run(["tar", "-x", "-C", str(извлечение)], input=архив.stdout, check=True)
        доводы = [x for пара in соседи for x in пара]
        готово = subprocess.run(
            [sys.executable, "-c", СОСЕДИ_ЗОВ, str(извлечение / "harness/scripts/update.py"), *доводы],
            capture_output=True, text=True, timeout=120,
            env={**os.environ, "HARNESS_STARTER": str(пакет), "HARNESS_UPDATE_RELAUNCHED": коммит})
        if готово.returncode != 0 or вывод(готово).count("ок ") != len(соседи):
            return [f"соседей {len(соседи)}, из извлечения не загрузились: {хвост(готово)}"]
        return []
    finally:
        shutil.rmtree(корень, ignore_errors=True)


def случай_р10():
    """Копия и релиз А — обновлятор одним файлом, релиз Б — с частями: их привозит извлечение,
    которое делает прежний обновлятор, и проект получает все."""
    цельный = цельный_обновлятор()
    стенд = Стенд(у_копии=цельный, релиз_а=цельный, релиз_б=версия_б())
    try:
        if list((стенд.проект / "scripts" / "lib").glob("updater_*.py")):
            return ["стенд: у копии с обновлятором одним файлом уже есть части"]
        готово = стенд.поставить()
        текст, беды = вывод(готово), []
        if готово.returncode != 0 or стенд.коммит_б not in стенд.версия_записана():
            беды.append(f"релиз с частями не встал (код {готово.returncode}): {хвост(готово)}")
        if B_MARK not in текст or NEW_MARK in текст:
            беды.append(f"ворота гнал не обновлятор Б: {хвост(готово)}")
        if чужие_файлы(стенд, версия_б()):
            беды.append(f"в проекте не обновлятор Б: {чужие_файлы(стенд, версия_б())}")
        return беды
    finally:
        стенд.убрать()


def помеченный(буква: str) -> dict:
    """Обновлятор, каждая часть которого называет себя и свою версию, когда исполняется."""
    return {путь: текст if путь == ENTRY else f"{текст}\nprint('[часть] {буква} {путь}', flush=True)\n"
            for путь, текст in новый_обновлятор().items()}


def случай_р11():
    """До перезапуска исполнены только части А, после — только части Б: смеси версий нет."""
    стенд = Стенд(у_копии=помеченный("А"), релиз_а=помеченный("А"), релиз_б=помеченный("Б"))
    try:
        готово = стенд.поставить()
        до, строка, после = готово.stdout.partition(RELAUNCH_LINE)
        беды = [] if строка else [f"перезапуска не было: {хвост(готово)}"]
        части = [путь for путь in новый_обновлятор() if путь != ENTRY]
        for когда, текст, буква in (("до перезапуска", до, "А"), ("после перезапуска", после, "Б")):
            исполнено = re.findall(r"^\[часть\] (.+)$", текст, re.M)
            if исполнено != [f"{буква} {путь}" for путь in части]:
                беды.append(f"{когда} исполнены не все части {буква} по одному разу: {исполнено}")
        return беды
    finally:
        стенд.убрать()


СЛУЧАИ = (
    ("Р1 update.py копии прежним путём: ворота «до» и «после» гонит обновлятор новой версии, релиз встал",
     случай_р1),
    ("Р2 команда перехода ставит релиз на копии, чей update.py перезапускаться не умеет", случай_р2),
    ("Р2б команда перехода на релизе без перезапуска: отказ словами, пакет не тронут", случай_р2_без_поддержки),
    ("Р3 метка перезапуска в окружении: второго перезапуска нет", случай_р3_метка),
    ("Р3б обновлятор в релизе не менялся: перезапуска нет", случай_р3_тот_же),
    ("Р4 предел ворот — ключ harness.conf, ход в журнале виден, по пределу убита группа", случай_р4),
    ("Р5 основа — прошлый полный прогон: до обновления gates.sh не зовётся, после — один раз", случай_р5),
    ("Р6 новая красная после — полный откат, и вторая попытка тоже: откаченный прогон не основа",
     случай_р6),
    ("Р7 красная, что была в основе, не новая — релиз встаёт", случай_р7),
    ("Р8 основа старше 7 суток, выборочная или оборванная — ворота идут до обновления", случай_р8),
    ("Р9 соседи обновлятора (_соседний) грузятся из извлечения прежнего обновлятора", случай_р9),
    ("Р10 у копии обновлятор одним файлом: выпуск с частями встаёт", случай_р10),
    ("Р11 части при перезапуске — одной версии: прежние до него, новые после", случай_р11),
)


def main() -> int:
    выбор = sys.argv[sys.argv.index("--случай") + 1] if "--случай" in sys.argv else ""
    for имя, случай in СЛУЧАИ:
        if выбор and not имя.startswith(выбор + " "):
            continue
        try:
            беды = случай()
        except Exception as беда:  # noqa: BLE001 — сломанный стенд тоже красный случай
            беды = [f"исключение {type(беда).__name__}: {беда}"]
        судить(имя, беды)
    print(f"ОБНОВЛЕНИЕ НОВОЙ ВЕРСИЕЙ: случаев {случаев}, неудач {неудач}")
    return 1 if неудач or not случаев else 0


if __name__ == "__main__":
    sys.exit(main())
