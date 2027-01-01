#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сторож файлов харнеса у копии: что положила раскладка, копия не правит.

PreToolUse на Write|Edit|NotebookEdit|Bash. Файл харнеса — путь из описи раскладки
<проект>/.layout-manifest: правка на месте у копии теряется следующим обновлением
и не доезжает до других копий. Улучшение харнеса идёт только через хозяина —
находкой в сеть HarnessEvolution (слово владельца 14.11.2026). Отказ называет эту
дверь и слой копии (harness/config/copy-layer.yaml): места, где копия пишет своё, —
сперва ближайшее к файлу: копия упиралась в «только для чтения» и не знала, куда писать.

Харнес папкой версии (.harness/current): файл харнеса — ссылка туда, и настоящий путь лежит в
.harness. Тогда файлы scripts, harness и UNIFIED судит сама папка, а не опись раскладки: опись
осталась от прежнего выпуска. Не ссылка, а файл на том же месте — файл копии.

Хозяин — установка с EVOLUTION_ROLE=host в harness.conf: она и пишет харнес, и
отвечает на находки. У неё хук молчит. Сломанный сторож команд закрывает Bash целиком, и
починить его можно только Edit и Write, поэтому копии открыто ВОССТАНОВЛЕНИЕ его файлов: итог
правки побайтно равен последнему коммиту, след — в guard_exceptions.log. Пути записи Bash разбирает общий разбор
orders_write_guard.write_targets (перенаправление, tee, sed -i, cp/mv, dd, python).

Отказ — код 2, причина в stderr. Сбой самого хука — пропуск со строкой в stderr,
как у соседей: сломанный сторож не должен останавливать работу.
Двери проб: HARNESS_FILES_GUARD_ROOT — корень проекта; HARNESS_CONF — конфиг.
"""
from __future__ import annotations

import difflib
import fnmatch
import glob
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lib"))
import config  # noqa: E402
import layout_manifest  # noqa: E402
import release_links  # noqa: E402
import yaml_fast  # noqa: E402
import orders_write_guard  # noqa: E402
from orders_write_guard import write_targets  # noqa: E402
from roots import project_root, versions_folder  # noqa: E402

# Корень — по месту хука, как у сторожа приказов: CLAUDE_PROJECT_DIR — каталог запуска.
CODE = HERE.parent.parent
ROOT = Path(os.environ.get("HARNESS_FILES_GUARD_ROOT") or project_root(CODE))
VERSIONS = versions_folder(CODE)
if VERSIONS:        # харнес стоит ссылками, и ln поверх ссылки подменяет его файл так же, как запись
    orders_write_guard.DEST_LAST_WRITERS.add("ln")
# Каталоги сторожа команд и его библиотек. Предел git заметно короче предела хука в settings.json:
# снятый по сроку хук запись пропускает, а не отменяет.
GUARD_DIRS = ("scripts/hooks", "scripts/lib")
PLACERS = {"mv", "cp", "ln", "install", "rsync"}
UNKNOWN_NAME = re.compile(r"[*?\[$`{]")
# Слова, за которыми стоит сама команда. Прочим программам «rm», «tar» и «git» — доводы: grep, which, npm, docker.
WRAPPERS = {"sudo", "env", "nohup", "setsid", "timeout", "nice", "ionice", "stdbuf", "xargs", "time", "exec", "command",
            "builtin", "eval", "if", "then", "elif", "else", "while", "until", "do", "!", "{"}
SHELLS = {"bash", "sh", "dash", "zsh"}
JUDGED = PLACERS | {"rm", "tar", "bsdtar", "unzip", "git"}
BEFORE_COMMAND = re.compile(r"-.*|\w+=.*|\d+(?:\.\d+)?[smhd]?", re.S)
LISTED_ARCHIVE = 32 << 20       # байт: длиннее хук читал бы дольше своего срока, и запись прошла бы
GIT_TIMEOUT_SEC = 5
DIFF_LINES = 60
LAID = ("положен раскладкой, .layout-manifest",
        "Правка самого файла харнеса при обновлении уходит строителю патчем, а раскладка её удержит.")
VERSIONED = ("папка версии .harness, одна у всех копий",
             "Папку версии меняет только переключатель; вернуть прежнюю: python3 scripts/switch-release.py --вернуть")
DENY = ("{rel} — это файл харнеса ({origin}): у копии только для чтения.\n"
        "Своё — в слой: {nearest}. Все места слоя копии: {places}.\n"
        "{fate}\n"
        "Хочешь изменить — находка строителю харнеса в репозиторий HarnessEvolution "
        "(ляжет в находки/<сервер>/<ГГГГ-ММ-ДД>-<суть>.md; формат записи — README сети). "
        "Запиши файл <ГГГГ-ММ-ДД>-<суть>.md вне файлов харнеса, затем:\n"
        "  python3 scripts/evolution-net.py --находка <файл>    # печатает sha подписанного коммита\n"
        "  python3 scripts/evolution-net.py --отправить <sha>")
# Опись — указатель второй двери сторожа секретов (secret_read.laid_by_package): её строка с
# коммитом пакета пускает скрипт к секретам. Слой советный: хук открыт при сбое, а признак
# хозяина — в правимом harness.conf; якорь доверия — коммит пакета, а не этот отказ.
WHOLE_ROOT = ("\nКоманда кладёт дерево в корень проекта, а там стоят ссылки харнеса. Назови каталог или пути, "
              "которых среди них нет: своё в них ложится свободно.")
MANIFEST_DENY = (f"{layout_manifest.MANIFEST_NAME} — опись раскладки: у копии её пишет только "
                 "дверь укладки scripts/layout-door.py своим процессом. Правка руками ломает "
                 "следующее обновление и вторую дверь сторожа секретов (файл раскладки без "
                 "коммита). Расхождение описи — находка строителю харнеса в HarnessEvolution.")

# Из запаса сторож команд и обновлятор берут свои части вместо scripts/lib: положенное туда подменило бы запреты.
SHELTERS = "scripts/.updater-"
SHELTER_DENY = (f"{SHELTERS}* — запас частей на время обновления: его кладёт и снимает только дверь укладки "
                "scripts/layout-door.py своим процессом.")


def is_host() -> bool:
    return config.конфиг(config.путь_harness_conf()).get("EVOLUTION_ROLE") == "host"


def harness_files(masks: list) -> set:
    manifest = layout_manifest.parse_bytes((ROOT / layout_manifest.MANIFEST_NAME).read_bytes())
    if isinstance(manifest, layout_manifest.ManifestBroken):
        raise ValueError(f"опись нечитаема: {manifest.reason}")
    return {rel for rel in manifest.body if not any(fnmatch.fnmatchcase(rel, m) for m in masks)
            and not (VERSIONS and rel.split("/", 1)[0] in release_links.CODE_ROOTS)}


def hard_linked(path: str) -> str | None:
    """Файл папки версии, у которого path — второе имя: по пути такую запись не узнать."""
    if not os.path.isfile(path) or os.stat(path).st_nlink < 2:
        return None
    return next((name for base, _, names in os.walk(VERSIONS) for name in (os.path.join(base, n) for n in names)
                 if os.path.samefile(name, path)), None)


def version_file(path: str, root_real: str) -> str | None:
    """Путь файла папки версии от её корня; None — файл не её. Снятая ссылка место за харнесом держит."""
    if not VERSIONS:
        return None
    inside = relative(hard_linked(path) or path, str(VERSIONS))
    if inside:
        return inside.partition("/")[2] or inside
    inside = relative(path, str(VERSIONS.parent))
    if inside:
        return f"{VERSIONS.parent.name}/{inside}"
    rel = relative(path, root_real)
    return rel if rel and (CODE / rel).is_file() and not os.path.exists(path) else None


def harness_folder(folder: str, root_real: str) -> str | None:
    """Каталог от корня своего дерева. Главное дерево и рабочие папки помощников узнаются по ссылкам на версию."""
    for entry in os.scandir(folder) if os.path.isdir(folder) else ():
        inside = relative(entry.path, str(VERSIONS)) if entry.is_symlink() else None
        if inside:
            return os.path.dirname(inside.partition("/")[2])
    return relative(folder, root_real) or relative(folder, str(VERSIONS.parent.parent))


def destination(words: list) -> tuple:
    """(каталог из ключа -t или --target-directory | None, источники и последнее слово, класть ли поверх самого каталога)."""
    named, plain, onto, words = None, [], False, iter(words)
    for word in words:
        if word == "--target-directory" or re.fullmatch(r"-[a-zA-Z]*t", word):
            named = next(words, None)
        elif word.startswith("--target-directory="):
            named = word.partition("=")[2]
        elif re.fullmatch(r"-t.+", word):
            named = word[2:]
        elif word.startswith("-"):
            onto = onto or word == "--no-target-directory" or bool(re.fullmatch(r"-[a-zA-Z]*T[a-zA-Z]*", word))
        else:
            plain.append(word)
    return named, plain, onto


def rsync_places(words: list) -> tuple:
    """То же для rsync: у него -t — «сохранить время», а слово после --exclude — не источник."""
    plain, rest = [], iter(words)
    for word in rest:
        if word in ("--exclude", "--include", "--filter", "--exclude-from", "--include-from", "--rsh", "-e", "-f"):
            next(rest, None)
        elif not word.startswith("-"):
            plain.append(word)
    return None, plain, False


def nested_commands(words: list) -> list:
    """Тексты команд внутри команды: bash -c и eval."""
    if words[:1] == ["eval"]:
        return [" ".join(words[1:])]
    return [text for flag, text in zip(words, words[1:]) if re.fullmatch(r"-[a-z]*c", flag)] \
        if SHELLS & {os.path.basename(word) for word in words} else []


def own_commands(words: list) -> list:
    """Команды звена от имени программы: за обёртками, после find -exec и после «--» у сценария."""
    at, wrapped = 0, False
    while at < len(words):
        name = os.path.basename(words[at])
        if name in WRAPPERS:
            wrapped = True
        elif not BEFORE_COMMAND.fullmatch(words[at]) and not (
                wrapped and name not in JUDGED and re.fullmatch(r"-\w", words[at - 1])):      # значение ключа обёртки
            break
        at += 1
    program = os.path.basename((words[at:] or [""])[0])
    doors = {"find": ("-exec", "-execdir", "-ok", "-okdir")}.get(
        program, ("--",) if program in SHELLS or program.endswith(".sh") else ())
    inner = [words[i + 1:-1] if words[-1] == "+" else words[i + 1:] for i, word in enumerate(words) if word in doors]
    return [tail for tail in (words[at:], *inner) if tail]


def placed_by_name(command: str, cwd: str, root_real: str) -> str | None:
    """Файл харнеса, который mv, cp, ln или install кладут в каталог под именем источника: разбор путей
    видит один каталог, а на месте ссылки встаёт чужой файл. В каталог сторожей так не кладут ничего."""
    for tokens in orders_write_guard.split_segments(command):
        words, _ = orders_write_guard.split_redirects(tokens)
        if words[:1] == ["cd"] and len(words) > 1:
            cwd = orders_write_guard.absolute(words[1], cwd)
        for text in nested_commands(words):
            inner = placed_by_name(text, cwd, root_real)
            if inner:
                return inner
        for run in own_commands(words):
            placer, given = os.path.basename(run[0]), run[1:]
            whole = written_whole(placer, given, cwd, root_real)
            if whole:
                return whole
            if placer not in PLACERS:
                continue
            named, plain, onto = rsync_places(given) if placer == "rsync" else destination(given)
            sources, last = (plain, named) if named else (plain[:-1], (plain or ["/"])[-1])
            folder = harness_folder(orders_write_guard.absolute(last, cwd), root_real)
            if folder in GUARD_DIRS:
                return f"{folder}/"
            if folder and (CODE / folder).is_dir():
                for source in sources:
                    name = "." if onto or placer == "rsync" and source.endswith("/") else os.path.basename(source.rstrip("/"))
                    if UNKNOWN_NAME.search(name) or name in (".", "..") or (CODE / folder / name).exists():
                        return f"{folder}/{name}"
    return None


def in_own_tree(place: str, root_real: str) -> str | None:
    """Путь от корня своего дерева, «.» — сам корень; None — не проект и не его рабочая папка."""
    path, main = Path(place), VERSIONS.parent.parent
    for folder in (path, *path.parents):
        if str(folder) == root_real or folder == main or is_worktree(folder, main):
            return path.relative_to(folder).as_posix()
    return None


def is_worktree(folder: Path, main: Path) -> bool:
    """Рабочая папка помощника; у вложенного хранилища продукта .git тоже файл, но ведёт не в worktrees."""
    mark = folder / ".git"
    return mark.is_file() and mark.read_text(encoding="utf-8", errors="replace").startswith(f"gitdir: {main}/.git/worktrees/")


def holds_harness(path: str, root_real: str) -> bool:
    """Запись на место path целиком задела бы файлы харнеса: это корень дерева, папка версий или путь выпуска."""
    path = os.path.normpath(path)
    # Ссылка на файл версии — место в проекте: настоящий путь ищется у её каталога, а не у неё.
    place = os.path.realpath(path) if os.path.isdir(path) \
        else os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
    rel = in_own_tree(place, root_real)
    own_file = os.path.isfile(place) and not os.path.islink(place)
    return rel is not None and not own_file and (
        rel == "." or rel.split("/")[0] == VERSIONS.parent.name or (CODE / rel).exists())


def tree_sources(placer: str, words: list, sources: list, folder: str, cwd: str, onto: bool) -> list:
    """Места, куда cp, mv и rsync кладут источники: под именем, полным путём или содержимым каталога."""
    relative_paths = "--parents" in words or "--relative" in words or \
        placer == "rsync" and any(re.fullmatch(r"-[a-zA-Z]*R[a-zA-Z]*", word) for word in words)
    places = []
    for source in sources:
        name = os.path.basename(source.rstrip("/"))
        if relative_paths:
            places.append(os.path.join(folder, source.rpartition("/./")[2].lstrip("/")))
        elif onto or name in (".", "..", "") or placer == "rsync" and source.endswith("/"):
            inside = orders_write_guard.absolute(source, cwd)
            names = os.listdir(inside) if os.path.isdir(inside) else release_links.CODE_ROOTS   # ещё нет — неизвестно что
            places += [os.path.join(folder, name) for name in names]
        elif UNKNOWN_NAME.search(name):
            found = [os.path.basename(path) for path in glob.glob(orders_write_guard.absolute(source, cwd))]
            places += [os.path.join(folder, name) for name in found
                       or [root for root in release_links.CODE_ROOTS if fnmatch.fnmatchcase(root, name)]]
        else:
            places.append(os.path.join(folder, name))
    return places


def archive_places(path: str, folder: str, words: list) -> list:
    """Куда лягут файлы архива; что в нём, не узнать (поток, чужой вид, слишком большой) — сам каталог."""
    strip = next((int(found[1]) for found in (re.fullmatch(r"--strip(?:-components)?=(\d+)", word) for word in words) if found), 0)
    try:
        if os.path.getsize(path) > LISTED_ARCHIVE:
            return [folder]
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as packed:
                names = [name for name in packed.namelist() if not name.endswith("/")]
        else:
            with tarfile.open(path) as packed:
                names = [entry.name for entry in packed if not entry.isdir()]
    except (OSError, EOFError, ValueError, tarfile.TarError, zipfile.BadZipFile):
        return [folder]
    inner = ["/".join(os.path.normpath(name).lstrip("/").split("/")[strip:]) for name in names]
    return [os.path.join(folder, name) for name in inner if name]


def unpacked_places(tool: str, words: list, cwd: str) -> list:
    """Места, которые команда переписывает деревом: архив — каталог распаковки, git — названные пути."""
    plain = [word for word in words if not word.startswith("-")]
    if tool in ("tar", "bsdtar"):
        packed = words[0] if words and not words[0].startswith("-") else ""
        if not ("x" in packed or {"--extract", "--get"} & set(words)
                or any(re.fullmatch(r"-[a-zA-Z]*x[a-zA-Z]*", word) for word in words)):
            return []
        # Ключи без черты: «xzf архив».
        packed = words[1] if "f" in packed and len(words) > 1 else named_value(words, "f", "--file")
        folder = orders_write_guard.absolute(named_value(words, "C", "--directory") or ".", cwd)
        return archive_places(orders_write_guard.absolute(packed or "-", cwd), folder, words)
    if tool == "unzip":
        if not plain or any(re.fullmatch(r"-[a-zA-Z]*[ltpvzZ][a-zA-Z]*", word) for word in words):
            return []
        folder = orders_write_guard.absolute(named_value(words, "d") or ".", cwd)
        return archive_places(orders_write_guard.absolute(plain[0], cwd), folder, words)
    if tool == "git":
        folder, rest = "", iter(words)
        for word in rest:
            if word == "-C":
                folder = os.path.join(folder, next(rest, ""))
            elif word == "-c":
                next(rest, None)
            elif not word.startswith("-"):
                return [os.path.join(folder, path) for path in git_paths(word, list(rest))]
    return plain if tool == "rm" else []


def git_paths(action: str, words: list) -> list:
    """Файлы, которые перепишет git checkout или restore. Новая ветка и один индекс файлов не меняют."""
    short = "".join(word[1:] for word in words if re.fullmatch(r"-[a-zA-Z]+", word))
    index_only = action == "restore" and ("S" in short or "--staged" in words) and not ("W" in short or "--worktree" in words)
    new_branch = action == "checkout" and ({"b", "B"} & set(short) or "--orphan" in words)
    return [] if action not in ("checkout", "restore") or index_only or new_branch \
        else [word for word in words if not word.startswith("-")]


def named_value(words: list, letter: str, long: str = "") -> str | None:
    """Значение ключа: «-C каталог», «-Cкаталог», «--directory каталог» или «--directory=каталог»."""
    for at, word in enumerate(words):
        if re.fullmatch(f"-[a-zA-Z]*{letter}", word) or word == long:
            return words[at + 1] if at + 1 < len(words) else None
        glued = re.fullmatch(f"-{letter}(.+)", word) or long and re.fullmatch(f"{long}=(.+)", word)
        if glued:
            return glued[1]
    return None


def written_whole(tool: str, words: list, cwd: str, root_real: str) -> str | None:
    """Место файлов харнеса, которое команда меняет целым деревом: имён файлов в ней нет вовсе."""
    places = [orders_write_guard.absolute(place, cwd) for place in unpacked_places(tool, words, cwd)]
    if tool in PLACERS:
        named, plain, onto = rsync_places(words) if tool == "rsync" else destination(words)
        sources, last = (plain, named) if named else (plain[:-1], (plain or ["/"])[-1])
        folder = orders_write_guard.absolute(last, cwd)
        places += tree_sources(tool, words, sources, folder, cwd, onto)
        places += [orders_write_guard.absolute(source, cwd) for source in sources] if tool == "mv" else []
    return next((os.path.relpath(place, root_real) for place in places if holds_harness(place, root_real)), None)


def committed(rel: str) -> bytes | None:
    """Файл из последнего коммита; None — в коммите его нет. Молчащий git — TimeoutExpired."""
    done = subprocess.run(["git", "-C", str(ROOT), "show", f"HEAD:./{rel}"], capture_output=True,
                          timeout=GIT_TIMEOUT_SEC)
    return done.stdout if done.returncode == 0 else None


def after_write(tool: str, tool_input: dict, before: bytes) -> bytes | None:
    """Содержимое файла после вызова; None — вызов не Write и не точный Edit."""
    if tool == "Write":
        return tool_input["content"].encode()
    if tool != "Edit":
        return None
    old, new = tool_input["old_string"].encode(), tool_input["new_string"].encode()
    if not old or before.count(old) != 1 and not tool_input.get("replace_all"):
        return None
    return before.replace(old, new)


def leave_trace(rel: str) -> bool:
    try:
        with open(os.path.join(config.log_dir(), "guard_exceptions.log"), "a", encoding="utf-8") as log:
            log.write(json.dumps({"ts": time.time(), "reason": "дверь: восстановление файла сторожа",
                                  "detail": f"{ROOT / rel}: содержимое последнего коммита"},
                                 ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def restore_door(payload: dict, rel: str) -> tuple[bool, str]:
    """(открыта, пояснение к отказу): вернуть испорченный файл сторожа к последнему коммиту.

    Право не править, а восстановить: итог обязан побайтно равняться коммиту. Bash при сломанном
    стороже закрыт, поэтому «git checkout» недоступен, а отказ показывает, чем файл отличается.
    """
    if payload["tool_name"] == "Bash" or os.path.dirname(rel) not in GUARD_DIRS:
        return False, ""
    try:
        whole = committed(rel)
    except (OSError, subprocess.TimeoutExpired) as trouble:
        return False, ("\nВосстановить файл сторожа к последнему коммиту можно, но git не ответил "
                       f"({type(trouble).__name__}): машина перегружена. Повтори тот же вызов.")
    path = ROOT / rel
    before = path.read_bytes() if path.is_file() else b""
    if whole is None or before == whole:
        return False, ""
    if after_write(payload["tool_name"], payload["tool_input"], before) == whole:
        return (True, "") if leave_trace(rel) else (False, "\nВосстановление закрыто: след в журнал не записан.")
    now, then = (text.decode("utf-8", "replace").splitlines() for text in (before, whole))
    lines = list(difflib.unified_diff(now, then, "сейчас", "последний коммит", lineterm="", n=1))
    more = f"\n… ещё строк: {len(lines) - DIFF_LINES}" if len(lines) > DIFF_LINES else ""
    return False, ("\nФайл сторожа испорчен? Восстановить его можно: одна правка Edit или Write, после которой он "
                   "побайтно равен последнему коммиту. Сломан сам коммит — чинит обновление харнеса, оно идёт "
                   "мимо хуков. Отличия:\n" + "\n".join(lines[:DIFF_LINES]) + more)


def nearest_place(rel: str, places: list) -> str:
    """Место слоя в каталоге файла; нет такого — новый файл рядом: опись его не знает."""
    folder = os.path.dirname(rel)
    same = [p["место"] for p in places if p.get("маска") and os.path.dirname(p["маска"]) == folder]
    if same:
        return "; ".join(same)
    return f"новый файл вне описи: {os.path.join(folder, '<своё>')}{os.path.splitext(rel)[1]}"


def relative(path: str, root_real: str) -> str | None:
    real = os.path.realpath(path)
    return os.path.relpath(real, root_real) if real.startswith(root_real + os.sep) else None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read())
        targets = write_targets(payload)
        laid_out = (ROOT / layout_manifest.MANIFEST_NAME).is_file()
        if not (targets or VERSIONS) or is_host() or not (laid_out or VERSIONS):
            return 0
        places = yaml_fast.load((ROOT / "harness" / "config" / "copy-layer.yaml")
                                .read_text(encoding="utf-8"))["места"]
        root_real = os.path.realpath(ROOT)
        laid = harness_files([p["маска"] for p in places if p.get("маска")]) if laid_out else set()
        laid.add(layout_manifest.MANIFEST_NAME)
        written = [rel for rel in (relative(t, root_real) for t in targets) if rel]
        versioned = next(filter(None, (version_file(t, root_real) for t in targets)), None)
        if VERSIONS and not versioned and payload["tool_name"] == "Bash":
            versioned = placed_by_name(payload["tool_input"]["command"], str(payload.get("cwd") or os.getcwd()), root_real)
        hit = next((rel for rel in written if rel in laid or rel.startswith(SHELTERS)), None)
    except Exception as error:  # noqa: BLE001 — сбой хука не запрещает работу
        print(f"harness_files_guard: пропуск, хук не разобрал вход: {type(error).__name__}: {error}",
              file=sys.stderr)
        return 0
    if hit == layout_manifest.MANIFEST_NAME:
        print(MANIFEST_DENY, file=sys.stderr)
        return 2
    if hit and hit.startswith(SHELTERS):
        print(SHELTER_DENY, file=sys.stderr)
        return 2
    if not hit and not versioned:
        return 0
    # Файл папки версии к коммиту не возвращают: в истории ссылка, а папку сверяет переключатель.
    restored, note = restore_door(payload, hit) if hit else (False, "")
    if restored:
        return 0
    rel, (origin, fate) = (hit, LAID) if hit else (versioned, VERSIONED)
    print(DENY.format(rel=rel, origin=origin, fate=fate, nearest=nearest_place(rel, places),
                      places="; ".join(p["место"] for p in places)) + note + (WHOLE_ROOT if rel == "." else ""), file=sys.stderr)
    return 2


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
