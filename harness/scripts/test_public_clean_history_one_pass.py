#!/usr/bin/env python3
"""Проба: судья чистоты ищет след в истории одним проходом git grep, а ответ — прежний.

Находка 13.12.2026: ход поезда держал место пула тяжёлых прогонов почти 2 ч, из
них 15+ мин — check-public-clean.py, который звал `git grep` по всей истории
публичной сборки ОТДЕЛЬНО на каждый из 37 образцов. Договор пробы:

1. git grep по содержимому истории зовётся один раз при любом числе образцов
   (имя копии тоже ищется буквально, границу слова судит питон) — БОЛЬНОЙ СЛУЧАЙ;
2. набор находок равен ответу прежнего способа «проход на образец» (он здесь —
   образцовый ответ) на стенде: перекрытые образцы в одной строке, кириллица в
   другом регистре, имя копии целым словом и внутри чужого слова, двоеточие в
   пути, больше пяти файлов на образец, след только в старом коммите;
3. строка, которую git нашёл, а питон не узнал, — находка «не распознан», не тишина;
4. имя файла находку не прячет: хвост «-g<хэш>» (git читает его как описание коммита),
   возврат каретки, перевод строки, байты не в UTF-8;
5. значение образца не печатается и там, где строку рвёт одиночный возврат каретки;
6. пустой ответ git при непустой истории и отказ git при сборе образцов — «судить нечем»;
   каталог без git и репозиторий без коммитов — законно пусты.

Дверь мутаций: PUBLIC_CLEAN_UNDER_TEST — путь к копии check-public-clean.py.

    python3 scripts/test_public_clean_history_one_pass.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ЗДЕСЬ = Path(__file__).resolve().parent
СУДЬЯ = Path(os.environ.get("PUBLIC_CLEAN_UNDER_TEST") or ЗДЕСЬ / "check-public-clean.py")
sys.path.insert(0, str(ЗДЕСЬ / "lib"))
import test_public_clean_one_pass_tree  # noqa: E402
from stand import git_with, host_isolated_env  # noqa: E402

# Значения следов — ОДИН раз: из них собирается и стенд, и пары образцов. Публичная сборка
# обезличивает домашний путь в тексте пробы (находка sample-34 19.12: «17 против 17», вида
# «почта автора» в стенде нет); значение, выведенное из того же литерала, меняется вместе.
ЗАПРЕТНОЕ = "shop-name.example"
ДОМ = "/home/user"
АВТОР = ДОМ.rsplit("/", 1)[-1]
ПРОДУКТ = "Продукт"
СОСЕДКА = "Соседка"
КОПИЯ = "sample-34"
НЕТ_В_СТЕНДЕ = "нет-такого"


def загрузить(путь: Path):
    sys.path.insert(0, str(путь.resolve().parent / "lib"))
    спец = importlib.util.spec_from_file_location("судья_чистоты", путь)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


git = git_with(config=("user.name=t", "user.email=t@t"))


def стенд(корень: Path) -> Path:
    """Репозиторий из трёх коммитов: след в старом, удалённый в новом, и чистый хвост."""
    репо = корень / "сборка"
    (репо / "dir").mkdir(parents=True)
    git(репо, "init", "-q", "-b", "master")
    for н in range(7):  # больше пяти файлов на один образец
        (репо / "dir" / f"f{н}.txt").write_text(f"строка {н} со следом {ЗАПРЕТНОЕ}\n",
                                                encoding="utf-8")
    # Две строки со следом в одном файле: файл — одна находка, как у `-l`.
    (репо / "dir" / "f0.txt").write_text(f"{ЗАПРЕТНОЕ}\nи снова {ЗАПРЕТНОЕ.upper()}\n", encoding="utf-8")
    (репо / "dir" / "a:b.txt").write_text(f"путь с двоеточием: {ДОМ}/x\n", encoding="utf-8")
    (репо / "перекрытие.txt").write_text(f"адрес {ДОМ} и PRODUCT вместе\n", encoding="utf-8")
    (репо / "старое.py").write_text(f'ИМЯ = "{ПРОДУКТ}"\n', encoding="utf-8")
    (репо / "копии.md").write_text(f"пишет {СОСЕДКА}; а в слове a{КОПИЯ}x имени нет; {КОПИЯ}-сервер\n",
                                    encoding="utf-8")
    # Имя копии только внутри чужого слова: git -F строку найдёт, а следом она не будет.
    (репо / "внутри.txt").write_text(f"слово a{КОПИЯ}x без границы\n", encoding="utf-8")
    # Что читать, решает git по пути: двоичное по .gitattributes пропущено, текст с нулём прочитан,
    # ссылка не читается. Имена — в своих каталогах: срез «5 на образец» их не вытесняет.
    (репо / ".gitattributes").write_text("*.dat binary\n*.nul diff\n", encoding="utf-8")
    (репо / "скрыто.dat").write_text(f"{ПРОДУКТ}\n", encoding="utf-8")
    (репо / "a.nul").write_bytes(f"x\0y\n{ПРОДУКТ}\n".encode())
    (репо / "ссылка").symlink_to(ПРОДУКТ)
    git(репо, "add", "-A")
    git(репо, "commit", "-qm", "первый")
    (репо / "старое.py").unlink()
    (репо / "a.nul").unlink()
    (репо / "dir" / "f6.txt").write_text("уже чисто\n", encoding="utf-8")
    git(репо, "add", "-A")
    git(репо, "commit", "-qm", "второй")
    (репо / "хвост.txt").write_text("ничего\n", encoding="utf-8")
    git(репо, "add", "-A")
    git(репо, "commit", "-qm", "третий")
    return репо


def прежний_ответ(судья, сборка: Path, пары: list) -> list:
    """Прежний способ — git grep -l на каждый образец: образцовый ответ для сверки."""
    коммиты = судья._git(сборка, "rev-list", "--all").split()
    находки = []
    for значение, имя in пары:
        если_слово = имя.startswith(судья.ОБРАЗЕЦ_КОПИИ)
        найдено = судья._git(сборка, "-c", "core.quotepath=false", "grep", "-I", "-i", "-l",
                             "-E" if если_слово else "-F", "-e",
                             rf"(^|[^[:alnum:]]){re.escape(значение)}([^[:alnum:]]|$)"
                             if если_слово else значение, *коммиты, годные=(0, 1))
        for строка in найдено.splitlines()[:5]:
            находки.append(f"история {строка.split(':')[0][:8]}, содержимое "
                           f"{строка.split(':', 1)[-1]}: образец={имя}")
    return находки


def lost_names_repo(root: Path) -> tuple:
    """Репозиторий, где следы лежали в файлах с трудными именами и удалены; и сами имена."""
    repo = root / "имена"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    (repo / "a").write_text("чисто\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "первый")
    first = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short=7", "HEAD"],
                           capture_output=True, text=True, check=True).stdout.strip()
    names = {f"выпуск-g{first}": "хвост «-g<хэш>»", "c\rr.txt": "возврат каретки",
             "n\nl.txt": "перевод строки", os.fsdecode(b"b\xff.txt"): "байт не в UTF-8"}
    for name in names:
        (repo / name).write_text(f"{ЗАПРЕТНОЕ}\n", encoding="utf-8")
    (repo / "cr.txt").write_bytes(f"x {ДОМ}\r{ДОМ} ".encode() + b"\xff\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "второй")
    git(repo, "rm", "-q", "cr.txt", *names)
    git(repo, "commit", "-qm", "третий")
    return repo, names


def refusal(judge, action) -> str:
    """Текст отказа «судить нечем»; иной исход назван своим видом."""
    try:
        return f"без отказа: {action()}"
    except judge.ОтказGit as error:
        return f"ОтказGit: {error}"
    except Exception as error:   # noqa: BLE001 — судится вид отказа
        return type(error).__name__


def lost_names(judge, case) -> None:
    """Случаи 4–6 договора."""
    pairs = [(ЗАПРЕТНОЕ, "запретное слово"), (ДОМ, "домашний каталог агента")]
    real = judge._git

    def answered(command: str, answer: str, repo: Path) -> str:
        """Исход суда истории, когда на `command` git ответил `answer` с кодом 0."""
        judge._git = lambda where, *a, **k: answer if command in a else real(where, *a, **k)
        try:
            return refusal(judge, lambda: judge.найти_в_истории(repo, pairs))
        finally:
            judge._git = real

    with tempfile.TemporaryDirectory(prefix="proba-history-names-") as tmp:
        root = Path(tmp)
        repo, names = lost_names_repo(root)
        try:
            found = judge.найти_в_истории(repo, pairs)
        except Exception as error:   # noqa: BLE001 — упавший судья — красный случай, а не обрыв пробы
            found = [type(error).__name__]
        for name, kind in names.items():
            case(any(f.endswith(f", содержимое {name}: образец=запретное слово") for f in found),
                 f"след в удалённом файле назван, имя — {kind}")
        case(any(f.endswith("содержимое cr.txt: образец=домашний каталог агента") for f in found)
             and not any(ДОМ in f or "не распознан" in f for f in found),
             f"одиночный возврат каретки в строке: значения в находках нет ({len(found)})")
        shown = "".join(map(judge.printable, found)) if hasattr(judge, "printable") else "\r"
        case(shown.isprintable(), "находка печатается одной строкой без управляющих и битых знаков")

        for command in ("log", "rev-list", "ls-tree"):
            told = answered(command, "", repo)
            case(told.startswith("ОтказGit"), f"пустой ответ git {command} при непустой истории — отказ: {told[:60]}")
        told = answered("grep", "мусор без имени\n", repo)
        case(told.startswith("ОтказGit") and "мусор" not in told, f"неразобранный ответ git grep — отказ: {told[:60]}")

        empty = root / "пустой"
        empty.mkdir()
        case(judge.образцы({}, empty, empty) == judge.образцы({}, root / "нет", root / "нет"),
             "каталог без git: образцов из него нет, отказа нет")
        git(empty, "init", "-q", "-b", "master")
        told = refusal(judge, lambda: judge.найти_в_истории(empty, pairs) + judge.образцы({}, empty, empty)[:0])
        case(told == "без отказа: []", f"репозиторий без коммитов: законно пуст ({told[:60]})")
        git(empty, "commit", "-q", "--allow-empty", "-m", "без файлов")
        told = refusal(judge, lambda: judge.найти_в_истории(empty, pairs))
        case(told == "без отказа: []", f"коммит без файлов: законно пуст ({told[:60]})")

        bin_dir, path = root / "bin", os.environ["PATH"]
        bin_dir.mkdir()
        for command in ("remote", "log"):
            (bin_dir / "git").write_text(
                f'#!/bin/sh\nfor a in "$@"; do [ "$a" = {command} ] && {{ echo "fatal: {repo}" >&2; exit 128; }}; done\n'
                f'exec "{shutil.which("git", path=path)}" "$@"\n', encoding="utf-8")
            (bin_dir / "git").chmod(0o755)
            os.environ["PATH"] = f"{bin_dir}:{path}"
            try:
                told = refusal(judge, lambda: len(judge.образцы({}, repo, repo)))
            finally:
                os.environ["PATH"] = path
            case(told.startswith("ОтказGit") and str(repo) not in told,
                 f"git {command} отказал при сборе образцов — отказ без пути проекта: {told[:60]}")


def main() -> int:
    судья = загрузить(СУДЬЯ)
    # git стенда и судьи — без конфига git машины и с проверенной UTF-8-локалью: цвет или
    # lineNumber из ~/.gitconfig копии ломают разбор вывода git grep у обоих способов.
    os.environ.update(host_isolated_env())
    пары = [(ЗАПРЕТНОЕ, "запретное слово"), (ДОМ, "домашний каталог агента"),
            (АВТОР, "почта автора коммитов"), (ПРОДУКТ.lower(), "PRODUCT_ALIASES"),
            (НЕТ_В_СТЕНДЕ, "запретное слово"),
            (СОСЕДКА, f"{судья.ОБРАЗЕЦ_КОПИИ} {СОСЕДКА}"), (КОПИЯ, f"{судья.ОБРАЗЕЦ_КОПИИ} {КОПИЯ}")]
    неудач = 0

    def случай(ок: bool, текст: str) -> None:
        nonlocal неудач
        неудач += not ок
        print(f"  {'ок   ' if ок else 'ПЛОХО'} {текст}")

    with tempfile.TemporaryDirectory(prefix="proba-history-one-pass-") as к:
        сборка = стенд(Path(к))
        ждём = прежний_ответ(судья, сборка, пары)
        зовы = []
        настоящий = судья._git

        def считать(сб, *доводы, **кл):
            зовы.append(доводы)
            return настоящий(сб, *доводы, **кл)

        судья._git = считать
        try:
            ответ = судья.найти_в_истории(сборка, пары)
        finally:
            судья._git = настоящий
        проходов = sum("grep" in д for д in зовы)
        случай(проходов == 1,
               f"БОЛЬНОЙ СЛУЧАЙ: git grep по истории на {len(пары)} образцов — проходов {проходов}, ждём 1")
        содержимое = [н for н in ответ if ", содержимое " in н]
        случай(содержимое == ждём,
               f"находки по содержимому равны прежнему способу: {len(содержимое)} против {len(ждём)}"
               + ("" if содержимое == ждём else
                  f"; лишние {sorted(set(содержимое) - set(ждём))[:3]}, нет {sorted(set(ждём) - set(содержимое))[:3]}"))
        # Стенд обязан нести то, что сверяет: пустой образцовый ответ — зелень ни от чего.
        имена = {н.rsplit("образец=", 1)[-1] for н in ждём}
        случай({имя for значение, имя in пары if значение != НЕТ_В_СТЕНДЕ} <= имена
               and sum("запретное слово" in н for н in ждём) == 5,
               f"стенд: образцовый ответ несёт все виды следа и срез «5 на образец» ({len(ждём)} находок)")
        # git строку нашёл, а питон в ней ни одного значения не узнал (складывание
        # регистра у них разное): след остаётся находкой без имени образца, а не тишиной.
        def git_с_чужой_строкой(сб, *доводы, **кл):
            вывод = настоящий(сб, *доводы, **кл)
            return вывод + "0123456789abcdef:чужое.txt\0строка без значений\n" if "grep" in доводы else вывод

        судья._git = git_с_чужой_строкой
        try:
            ответ = судья.найти_в_истории(сборка, пары)
        finally:
            судья._git = настоящий
        случай(any(н == "история 01234567, содержимое чужое.txt: образец=(не распознан)" for н in ответ),
               "строка git без узнанного значения — находка «не распознан», не тишина")
    lost_names(судья, случай)

    if неудач:
        print(f"ПРОБА ПРОВАЛЕНА: неудач {неудач}")
        return 1
    print("ПРОБА ПРОЙДЕНА")
    return 0


if __name__ == "__main__":
    # Вторая половина договора — дерево — в своём файле; ворота зовут обе этой строкой.
    sys.exit(main() or test_public_clean_one_pass_tree.main())
