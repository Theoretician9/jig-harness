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
import json
import os
import re
import subprocess
import sys
import time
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


def placed_by_name(command: str, cwd: str, root_real: str) -> str | None:
    """Файл харнеса, который mv, cp, ln или install кладут в каталог под именем источника: разбор путей
    видит один каталог, а на месте ссылки встаёт чужой файл. В каталог сторожей так не кладут ничего."""
    for tokens in orders_write_guard.split_segments(command):
        words, _ = orders_write_guard.split_redirects(tokens)
        if words[:1] == ["cd"] and len(words) > 1:
            cwd = orders_write_guard.absolute(words[1], cwd)
        for at, word in enumerate(words):
            if word == "-c" and at + 1 < len(words):
                inner = placed_by_name(words[at + 1], cwd, root_real)
                if inner:
                    return inner
            placer = os.path.basename(word)
            if placer not in PLACERS:
                continue
            # У rsync -t — «сохранить время», а источник с косой чертой — содержимое каталога, а не он сам.
            named, plain, onto = (None, [w for w in words[at + 1:] if not w.startswith("-")], False) \
                if placer == "rsync" else destination(words[at + 1:])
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
                      places="; ".join(p["место"] for p in places)) + note, file=sys.stderr)
    return 2


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
