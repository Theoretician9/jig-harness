#!/usr/bin/env python3
"""Проба: судья чистоты не зависит от машины — ни от конфига git, ни от набора локалей.

Находка С6-B (21.12.2026): `_git` судьи читал ~/.gitconfig машины, и
`color.grep=always` с `grep.lineNumber=true` портили разбор вывода `git grep -z`;
локаль ставилась жёстко `C.UTF-8` — где её нет, glibc молча падает в C, и
`git grep -i` слепнет на кириллице. Договор пробы:

1. HOME с .gitconfig (цвет всегда, номера строк) — находки истории те же, что
   без конфига машины;
2. на машине без C.UTF-8 (`locale -a` её не знает) git зовётся под UTF-8-локалью,
   которая на машине ЕСТЬ;
3. на машине без единой UTF-8-локали — отказ ОтказGit, а не тихая слепота.

Дверь мутаций: PUBLIC_CLEAN_UNDER_TEST — путь к копии check-public-clean.py.

    python3 scripts/test_public_clean_host_git.py
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import importlib.util
import os
import shutil
import sys
import tempfile
from functools import partial
from pathlib import Path

ЗДЕСЬ = Path(__file__).resolve().parent
СУДЬЯ = Path(os.environ.get("PUBLIC_CLEAN_UNDER_TEST") or ЗДЕСЬ / "check-public-clean.py")
sys.path.insert(0, str(ЗДЕСЬ / "lib"))
from stand import git_run  # noqa: E402

ЧИСТЫЙ_GIT = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def загрузить(путь: Path):
    sys.path.insert(0, str(ЗДЕСЬ / "lib"))
    спец = importlib.util.spec_from_file_location("судья_чистоты_машина", путь)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


def стенд(корень: Path) -> Path:
    """Два коммита: след в старом (кириллица в другом регистре и латиница), удалённый в новом."""
    репо = корень / "сборка"
    репо.mkdir()
    среда = {**os.environ, **ЧИСТЫЙ_GIT, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    git = partial(git_run, репо, env=среда, inherit_env=False)

    git("init", "-q", "-b", "master")
    (репо / "a.txt").write_text("первая\nадрес shop-name.example\n", encoding="utf-8")
    (репо / "б.py").write_text('ИМЯ = "Продукт"\n', encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "первый")
    (репо / "б.py").unlink()
    git("add", "-A")
    git("commit", "-qm", "второй")
    return репо


def подложить(каталог: Path, имя: str, тело: str) -> None:
    (каталог / имя).write_text("#!/bin/sh\n" + тело, encoding="utf-8")
    (каталог / имя).chmod(0o755)


def забыть_локаль(судья) -> None:
    """Судья помнит выбранную локаль на процесс; проба меняет машину между случаями."""
    кэш = getattr(судья, "_локаль_utf8", None)
    if hasattr(кэш, "cache_clear"):
        кэш.cache_clear()


def main() -> int:
    судья = загрузить(СУДЬЯ)
    пары = [("shop-name.example", "запретное слово"), ("продукт", "PRODUCT_ALIASES")]
    неудач = 0

    def случай(ок: bool, текст: str) -> None:
        nonlocal неудач
        неудач += not ок
        print(f"  {'ок   ' if ок else 'ПЛОХО'} {текст}")

    прежняя = dict(os.environ)

    def машина(**поверх) -> None:
        os.environ.clear()
        os.environ.update(прежняя, **поверх)
        забыть_локаль(судья)

    with tempfile.TemporaryDirectory(prefix="proba-public-clean-host-") as к:
        корень = Path(к)
        сборка = стенд(корень)
        try:
            машина(**ЧИСТЫЙ_GIT)
            ждём = sorted(судья.найти_в_истории(сборка, пары))
            случай(len(ждём) == 3 and any("PRODUCT_ALIASES" in н for н in ждём),
                   f"стенд: без конфига машины находок 3, кириллица в другом регистре узнана ({ждём})")

            дом = корень / "дом"
            дом.mkdir()
            (дом / ".gitconfig").write_text(
                "[color]\n\tui = always\n\tgrep = always\n[grep]\n\tlineNumber = true\n", encoding="utf-8")
            машина(HOME=str(дом))
            os.environ.pop("GIT_CONFIG_GLOBAL", None)
            ответ = sorted(судья.найти_в_истории(сборка, пары))
            случай(ответ == ждём, f"~/.gitconfig машины (color.grep=always, grep.lineNumber) "
                                  f"не меняет находки: {ответ}")

            приборы = корень / "приборы"
            приборы.mkdir()
            запись = корень / "локали-git.txt"
            подложить(приборы, "git", f'echo "$LC_ALL" >> "{запись}"\nexec "{shutil.which("git")}" "$@"\n')
            подложить(приборы, "locale", 'printf "C\\nPOSIX\\nen_US.utf8\\n"\n')
            машина(PATH=f"{приборы}:{прежняя['PATH']}")
            судья.найти_в_истории(сборка, пары)
            локали = set(запись.read_text(encoding="utf-8").split()) if запись.exists() else set()
            случай(локали == {"en_US.utf8"},
                   f"нет C.UTF-8 в locale -a — git под локалью, которая есть: {sorted(локали)}")

            подложить(приборы, "locale", 'printf "C\\nPOSIX\\n"\n')
            машина(PATH=f"{приборы}:{прежняя['PATH']}")
            try:
                судья.найти_в_истории(сборка, пары)
                отказ = ""
            except судья.ОтказGit as о:
                отказ = str(о)
            случай("UTF-8" in отказ, f"нет ни одной UTF-8-локали — отказ, а не слепота: {отказ!r}")
        finally:
            os.environ.clear()
            os.environ.update(прежняя)

    if неудач:
        print(f"ПРОБА ПРОВАЛЕНА: неудач {неудач}")
        return 1
    print("ПРОБА ПРОЙДЕНА")
    return 0


if __name__ == "__main__":
    sys.exit(main())
