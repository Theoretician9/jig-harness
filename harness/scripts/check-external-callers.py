#!/usr/bin/env python3
"""Гейт: расписания и юниты зовут ФАЙЛЫ, которые существуют.

Откуда взят. Перевод имён на латиницу 11.09.2026 переименовал
`scripts/fonovaya-cel.sh`, и файл расписания продукта в `/etc/cron.d` стал
звать по исчезнувшему имени. Ни один сторож этого не видел: гейты судят
репозиторий, а cron и systemd лежат в /etc. Отказ проявился бы ночью строкой
«No such file or directory» в логе, который никто не читает.

Смотрит: crontab пользователя, /etc/cron.d/*, юниты systemd проекта. Из них
берёт пути, ведущие В КОРЕНЬ ПРОЕКТА (абсолютные и относительные после `cd`),
и проверяет, что файл на месте. Чужие пути не трогает.

    check-external-callers.py             # расписания, юниты, права sudo и службы на старом коде
    check-external-callers.py --службы    # только службы на старом коде: так зовёт раскладка
"""
import ast
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402
from config import из_файла, корень_машины, путь_install_conf  # noqa: E402
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)
# Расписания и юниты зовут дерево ПАСПОРТА; в прогоне по снимку файлы ищутся
# в снимке, иначе ни один путь не совпал бы с корнем и гейт молча зеленел.
ЗОВУТ = Path(из_файла(путь_install_conf()).get("PROJECT_DIR") or КОРЕНЬ).resolve()
РАСШИРЕНИЯ = (".sh", ".py")
ДОЛГ = "ДОЛГ root"   # по этому слову обновление берёт строку в root-часть отчёта
КОПИЯ_ПРАВ = Path(os.environ.get("HARNESS_SUDO_RIGHTS_COPY") or f"{корень_машины()}/sudo-rights.txt")


def read_as_root(*command: str) -> str | None:
    """Вывод команды под sudo без пароля; None — права нет. Право спрашивается первым: отказ самой
    команде sudo пишет в журнал безопасности и шлёт тревогу хозяину машины."""
    if subprocess.run(["sudo", "-n", "-l", *command], capture_output=True).returncode:
        return None
    done = subprocess.run(["sudo", "-n", *command], capture_output=True, text=True)
    return done.stdout if done.returncode == 0 else None


def строки_расписаний():
    """(откуда, строка) по всем местам, где живут внешние вызовы."""
    итог = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if итог.returncode == 0:
        for строка in итог.stdout.splitlines():
            yield "crontab", строка
    места = list(Path("/etc/cron.d").glob("*")) if Path("/etc/cron.d").is_dir() else []
    места += list(Path("/etc/systemd/system").glob("*.service"))
    места += list(Path("/etc/systemd/system").glob("*.timer"))
    # Права sudo — тоже ВЫЗОВ по имени файла. Улика 28.09.2026: миграция транслита
    # 21.09 переименовала писателей панели (zapisat-shag.py → write-step.py), а
    # строки /etc/sudoers.d остались на старых именах — панель неделю не могла
    # записать ни ключ, ни шаг, ни память, и владелец видел «sudo: a password is
    # required». Гейт смотрел расписания и юниты, а этот вызывающий был вне поля.
    if Path("/etc/sudoers.d").is_dir():
        права = list(Path("/etc/sudoers.d").glob("*"))
        if not права:
            # Каталог прав закрыт от чтения списком (750 root:root): glob отдаёт
            # ПУСТО, и это неотличимо от «файлов нет». Спрашиваем список законным
            # путём — тем же sudo без пароля, каким читаем сами файлы.
            перечень = read_as_root("ls", "/etc/sudoers.d")
            if перечень is not None:
                права = [Path("/etc/sudoers.d") / имя for имя in перечень.split()]
            elif КОПИЯ_ПРАВ.is_file():
                # Установщик кладёт читаемую копию выданных прав: корневые файлы
                # агенту не прочесть, а слепой гейт выглядел бы чистым.
                for строка in КОПИЯ_ПРАВ.read_text(encoding="utf-8", errors="replace").splitlines():
                    yield str(КОПИЯ_ПРАВ), строка
            else:
                print("[внешние вызовы] ВНИМАНИЕ: список /etc/sudoers.d не получен — "
                      "права sudo не проверены")
        места += права
    непрочитанные = []
    for файл in места:
        закрытый = str(файл).startswith("/etc/sudoers.d/")
        if not закрытый and not файл.is_file():
            continue
        if not os.access(файл, os.R_OK):
            # Файл прав читается только root. «Не прочли» ≠ «чисто», поэтому
            # сначала пробуем законный путь — sudo без пароля, — и только если и
            # он не дал, говорим вслух.
            через_sudo = read_as_root("cat", str(файл))
            if через_sudo is not None:
                for строка in через_sudo.splitlines():
                    yield str(файл), строка
            else:
                непрочитанные.append(str(файл))
            continue
        for строка in файл.read_text(encoding="utf-8", errors="replace").splitlines():
            yield str(файл), строка
    for файл in непрочитанные:
        # Видимость важнее тишины: гейт печатает, чего не смог прочесть, и это
        # попадает в вывод ворот — иначе слепота выглядит чистотой.
        print(f"[внешние вызовы] ВНИМАНИЕ: не прочитан {файл} — "
              "нужен доступ root; строки этого файла не проверены")


def пути_строки(строка: str, корень: Path):
    """Пути к файлам проекта, которые зовёт эта строка."""
    if строка.lstrip().startswith("#"):
        return
    # `cd <куда> && …` меняет точку отсчёта относительных путей.
    где = корень
    сменил = re.search(r"\bcd[ \t]+(\S+)", строка)
    if сменил:
        кандидат = Path(сменил.group(1))
        if str(кандидат).startswith(str(корень)):
            где = кандидат
    # Знак «=» — разделитель: в юните путь стоит как «ExecStart=/путь/к.sh»,
    # и без этого весь токен принимался за относительный путь.
    for кусок in re.findall(r"[^\s'\"<>|&;=]+", строка):
        if not кусок.endswith(РАСШИРЕНИЯ):
            continue
        путь = Path(кусок) if кусок.startswith("/") else где / кусок
        try:
            путь = путь.resolve()
        except OSError:
            continue
        if str(путь).startswith(str(корень)):
            yield путь


SOURCED = re.compile(r"^\s*(?:source|\.)\s.*?([\w.-]+\.sh)\b", re.M)


def loaded_by(файл: Path, корень: Path) -> list[Path]:
    """Файлы проекта, которые файл сам берёт в память: import у Python, source у оболочки."""
    текст = файл.read_text(encoding="utf-8", errors="replace")
    if файл.suffix == ".sh":
        имена = SOURCED.findall(текст)
    else:
        try:
            узлы = list(ast.walk(ast.parse(текст)))
        except SyntaxError:   # битый файл называет проверка синтаксиса перед перезапуском
            return []
        имена = [f"{и.name}.py" for у in узлы if isinstance(у, ast.Import) for и in у.names]
        имена += [f"{у.module}.py" for у in узлы if isinstance(у, ast.ImportFrom) and у.module]
    места = (файл.parent, корень / "scripts/lib", корень / "scripts")
    return [найден for имя in имена if (найден := next((м / имя for м in места if (м / имя).is_file()), None))]


def service_code(файл: Path, корень: Path, вглубь: bool = False) -> list[Path]:
    """Код службы: сам файл и части, на которые он разрезан; вглубь — и всё, что они берут в память."""
    код = [файл, *demon_parts.parts_of(корень, файл.relative_to(корень).as_posix())]
    if вглубь:
        for взятый in код:   # список растёт под обходом: взятое само берёт следующее
            код += [ф for ф in dict.fromkeys(loaded_by(взятый, корень)) if ф not in код]
    return код


def новее_запуска(код: list[Path], старт: int) -> list[Path]:
    """Файлы кода службы, правленные после её старта (запас 5 с)."""
    return [ф for ф in код if ф.stat().st_mtime > старт + 5]


def running_services(корень: Path):
    """(юнит, время старта, файл запуска, жив ли процесс) активных служб харнеса, чей код лежит в корне проекта."""
    # Юнит агента судить нечем: его ExecStart — скрипт ЗАПУСКА, он отрабатывает
    # один раз и в памяти не живёт, а «перезапуск» означал бы ротацию сессии,
    # которая идёт своим механизмом. Долгоживущие сервисы (диспетчер канала,
    # сторожа) — судятся.
    НЕ_СУДИМ = {"harness-agent.service"}
    из_systemd = subprocess.run(
        ["systemctl", "list-units", "--type=service", "--all", "--no-legend", "harness-*"],
        capture_output=True, text=True)
    for строка in из_systemd.stdout.splitlines():
        юнит = строка.split()[0] if строка.split() else ""
        if not юнит.endswith(".service") or юнит in НЕ_СУДИМ:
            continue
        показ = subprocess.run(
            ["systemctl", "show", юнит, "-p", "ActiveEnterTimestamp", "-p", "ExecStart",
             "-p", "ActiveState", "-p", "SubState"],
            capture_output=True, text=True).stdout
        поля = dict(с.split("=", 1) for с in показ.splitlines() if "=" in с)
        if поля.get("ActiveState") != "active" or not поля.get("ActiveEnterTimestamp"):
            continue
        старт = subprocess.run(["date", "-d", поля["ActiveEnterTimestamp"], "+%s"],
                               capture_output=True, text=True).stdout.strip()
        if not старт.isdigit():
            continue
        # systemd печатает ExecStart как «{ path=/путь ; argv[]=… }» — путь
        # отделяется от «path=» знаком равенства, иначе он не начинается с «/»
        # и проверка молча ничего не находит (поймано пробой 11.09).
        # Путь он печатает дважды, path= и argv[], — dict.fromkeys оставляет один.
        for кусок in dict.fromkeys(re.findall(r"[^\s;{}=]+", поля.get("ExecStart", ""))):
            if кусок.startswith("/") and кусок.endswith(РАСШИРЕНИЯ):
                файл = Path(кусок)
                # Не сравнение начала строки: /srv/app — начало и для чужого /srv/app2.
                if файл.is_relative_to(корень) and файл.exists():
                    yield юнит, int(старт), файл, поля.get("SubState") != "exited"


def stale_code(корень: Path) -> dict[str, tuple[list[Path], list[Path]]]:
    """Служба → (её код вглубь, что в нём новее запуска): кого перезапустить после слияния."""
    найдено = {}
    for юнит, старт, файл, _ in running_services(корень):
        код = service_code(файл, корень, вглубь=True)
        if новые := новее_запуска(код, старт):
            найдено[юнит] = (код, новые)
    return найдено


def устаревшие_сервисы(корень=КОРЕНЬ):
    """(сервисы на КОДЕ СТАРШЕ своего запуска, долги root: отработавшие службы, чей новый файл не применён).

    Живой случай 11.09.2026: файлы переименованы, а диспетчер канала —
    долгоживущий сервис — держал в памяти прежний текст скрипта и звал
    скачивание вложений по исчезнувшему имени. Картинка владельца не дошла,
    а в репозитории всё было правильно. Правка файла не доходит до running
    процесса: его надо перезапустить.

    Общие библиотеки гейт не судит: их правка руками красила бы каждый коммит копии,
    где права на перезапуск нет. После слияния их судит stale_code.

    У отработавшей oneshot-службы (active, exited) старого кода в памяти нет: сделанное ею стоит, а новый
    файл ждёт root. Коммит этого не исправит, поэтому долг печатается, но не красит.
    """
    беды, долги = [], []
    for юнит, старт, файл, жив in running_services(корень):
        if новые := новее_запуска(service_code(файл, корень), старт):
            что = "работает на старом коде" if жив else f"{ДОЛГ}, новый файл не применён"
            (беды if жив else долги).append(f"{юнит}: {что} — {новые[0]} правился "
                                            f"после запуска. Перезапустить: sudo systemctl restart {юнит}")
    return беды, долги


def находки(корень=КОРЕНЬ):
    беды, проверено = [], 0
    for откуда, строка in строки_расписаний():
        for путь in пути_строки(строка, ЗОВУТ):
            путь = корень / путь.relative_to(ЗОВУТ)
            проверено += 1
            if not путь.exists():
                беды.append(f"{откуда}: нет файла {путь}  ←  {строка.strip()[:70]}")
    return беды, проверено


def самотест():
    """Гейт обязан создать своё условие: строка, зовущая исчезнувший файл."""
    ok = True
    живой = f"0 4 * * * {КОРЕНЬ}/scripts/check-imports.py"
    мёртвый = f"20 1 * * * agent cd {КОРЕНЬ}/app && scripts/net-takogo.sh риск"
    чужой = "0 3 * * * /usr/local/bin/chuzhoj-skript.sh"

    если_живой = list(пути_строки(живой, КОРЕНЬ))
    if len(если_живой) == 1 and если_живой[0].exists():
        print("  ок    существующий файл гейт не трогает")
    else:
        ok = False
        print(f"  ПЛОХО живой путь не разобран: {если_живой}")

    если_мёртвый = list(пути_строки(мёртвый, КОРЕНЬ))
    if len(если_мёртвый) == 1 and not если_мёртвый[0].exists():
        print("  ок    БОЛЬНОЙ СЛУЧАЙ: относительный путь после `cd` разобран и назван мёртвым")
    else:
        ok = False
        print(f"  ПЛОХО мёртвый путь после cd не найден: {если_мёртвый}")

    юнит = f"ExecStart={КОРЕНЬ}/scripts/net-takogo.sh --boot"
    если_юнит = list(пути_строки(юнит, КОРЕНЬ))
    if len(если_юнит) == 1 and если_юнит[0].name == "net-takogo.sh":
        print("  ок    БОЛЬНОЙ СЛУЧАЙ: путь в строке юнита отделяется от ExecStart=")
    else:
        ok = False
        print(f"  ПЛОХО строка юнита разобрана неверно: {если_юнит}")

    if not list(пути_строки(чужой, КОРЕНЬ)):
        print("  ок    чужой путь вне проекта не судится")
    else:
        ok = False
        print("  ПЛОХО чужой путь попал под суд")

    # Процесс прочитал свои части при старте: правка одной части — тот же старый код в памяти.
    with tempfile.TemporaryDirectory(prefix="external-callers-") as двор:
        вход = Path(двор) / "scripts/tg-dispatcher.sh"
        часть = Path(двор) / "scripts/lib/dispatcher_a.sh"
        часть.parent.mkdir(parents=True)
        for файл, правлен in ((вход, 1000), (часть, 5000)):
            файл.write_text("", encoding="utf-8")
            os.utime(файл, (правлен, правлен))
        for старт, ждём, зачем in ((2000, [часть], "БОЛЬНОЙ СЛУЧАЙ: новее процесса только часть — служба на старом коде"),
                                   (6000, [], "процесс новее всех файлов — служба свежая")):
            вышло = новее_запуска(service_code(вход, Path(двор)), старт)
            ok = ok and вышло == ждём
            print(f"  {'ок   ' if вышло == ждём else 'ПЛОХО'} {зачем}" + ("" if вышло == ждём else f": {вышло}"))

    with tempfile.TemporaryDirectory(prefix="external-callers-") as двор:
        журнал, прежний = Path(двор) / "calls", os.environ["PATH"]
        for право, ждём, зачем in ((1, (None, ["-n -l cat /x"]), "БОЛЬНОЙ СЛУЧАЙ: права нет — сама команда под sudo не звана"),
                                   (0, ("ответ\n", ["-n -l cat /x", "-n cat /x"]), "право есть — команда под sudo прочитана")):
            журнал.write_text("", encoding="utf-8")
            (Path(двор) / "sudo").write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{журнал}"\n[ "$2" = -l ] && exit {право}\necho ответ\n',
                                             encoding="utf-8")
            (Path(двор) / "sudo").chmod(0o755)
            os.environ["PATH"] = f"{двор}:{прежний}"
            вышло = (read_as_root("cat", "/x"), журнал.read_text(encoding="utf-8").splitlines())
            os.environ["PATH"] = прежний
            ok = ok and вышло == ждём
            print(f"  {'ок   ' if вышло == ждём else 'ПЛОХО'} {зачем}" + ("" if вышло == ждём else f": {вышло}"))

    with tempfile.TemporaryDirectory(prefix="external-callers-") as двор:
        вход, прежний = Path(двор) / "scripts/wall.sh", os.environ["PATH"]
        вход.parent.mkdir()
        вход.write_text("", encoding="utf-8")
        os.utime(вход, (5000, 5000))
        os.environ["PATH"] = f"{двор}:{прежний}"
        for старт, состояние, ждём, зачем in (
                (2000, "running", (1, 0), "БОЛЬНОЙ СЛУЧАЙ: живой процесс на старом коде — красное"),
                (2000, "exited", (0, 1), "БОЛЬНОЙ СЛУЧАЙ: oneshot отработал до правки файла — долг, не красное"),
                (6000, "exited", (0, 0), "oneshot отработал после правки — долга нет")):
            (Path(двор) / "systemctl").write_text(
                f'#!/bin/sh\n[ "$1" = list-units ] && {{ echo "harness-wall.service loaded active {состояние}"; exit; }}\n'
                f'echo "ActiveEnterTimestamp=@{старт}"; echo ActiveState=active; echo SubState={состояние}\n'
                f'echo "ExecStart={{ path={вход} ; argv[]={вход} ; }}"\n', encoding="utf-8")
            (Path(двор) / "systemctl").chmod(0o755)
            вышло = tuple(len(строки) for строки in устаревшие_сервисы(Path(двор)))
            ok = ok and вышло == ждём
            print(f"  {'ок   ' if вышло == ждём else 'ПЛОХО'} {зачем}" + ("" if вышло == ждём else f": {вышло}"))
        os.environ["PATH"] = прежний

    print("САМОТЕСТ %s: 11 путей, шесть — больные случаи"
          % ("ПРОЙДЕН" if ok else "ПРОВАЛЕН"))
    return 0 if ok else 1


def main():
    if "--selftest" in sys.argv:
        return самотест()
    # Раскладке нужны только службы на старом коде: расписания и права sudo ей незачем читать.
    беды, проверено = ([], 0) if "--службы" in sys.argv else находки()
    старые, долги = устаревшие_сервисы(ЗОВУТ)
    беды += старые
    for строка in долги:
        print("   ", строка)
    if беды:
        print(f"[внешние вызовы] СЛОМАНЫ: {len(беды)} из {проверено}")
        for строка in беды[:20]:
            print("   ", строка)
        return 1
    print(f"[внешние вызовы] расписания и юниты зовут существующие файлы ({проверено})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
