#!/usr/bin/env -S python3 -I
"""Дверь укладки: единственное место, где файл пакета ложится в проект.

Нет копии — нет перезаписи. Дверь идёт двумя ходами:
  ход 1 — предпроверка: сличает план с проектом и готовит архив; в проект не пишет
          ничего. Любая беда — «РАСКЛАДКА НЕ НАЧАТА», все беды списком, код 3.
  ход 2 — запись в порядке плана: строка журнала → копия → временный файл →
          сверка blob → os.replace → «готово». Сбой середины — код 1.

Лишнее по прежней описи (было положено дверью, пакет его больше не несёт и на диске оно
нетронуто) дверь не удаляет, а переносит в files/ архива прогона: строка «снят» в журнал
ДО переноса, «готово» после. Судит о лишнем модуль описи в ходе 1: так недоступный архив
отказывает до первой записи в проект.

После удачного хода 2 дверь обновляет опись <PROJECT_DIR>/.layout-manifest: что
она положила, что снято и что осталось.

Затравка: файл корней укладки, которого нет ни в плане, ни в описи, дверь снимает в архив, только
если его путь И содержимое встречались в истории пакета (--package-root) и владелец после вопроса
(update.py) ответил «да, убрать». Без ответа файл лишь называется.

Откат (--rollback-of <архив прямого прогона>): та же дверь кладёт план прежней версии, затем по
журналу прямого прогона снимает то, что новая версия положила, и возвращает своё из его копий.
Что судит диск, а не строка «готово»: журнал обрывается между записью и «готово».

Запуск: layout-door.py --plan <файл> --project <PROJECT_DIR> [--package-commit <sha|->]
                       [--package-root <каталог|->]
                       [--lift-threshold <причина> | --rollback-of <архив>]
        layout-door.py --plan <файл> --project <PROJECT_DIR> --release-held <архив прямого прогона>
            снять удержание правок копии: файлы плана ложатся поверх, правка — в files/ того же архива и
            строкой «перекрыт» в его журнал, поэтому откат прогона вернёт её как любой перекрытый файл
План: записи «<группа>\\t<источник абс.>\\t<назначение от PROJECT_DIR>» через \\0.
Источник «-» значит «группа без источника в этом пакете»: не беда, а пометка для описи.
"""
import datetime
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402
import demon_parts  # noqa: E402
import layout_history  # noqa: E402
import layout_journal  # noqa: E402
import layout_manifest  # noqa: E402
import layout_shelter  # noqa: E402

EXIT_REFUSED = 3
# Без обязательных аргументов дверь раньше шла дальше и падала не по делу: справка и код 2.
EXIT_USAGE = 2
HELP_ARGS = {"--help", "-h"}
REQUIRED_ARGS = ("--plan", "--project")
EXIT_FAILED = 1
MARKER = "РАСКЛАДКА НЕ НАЧАТА: "
# skills пересобирает генератор через rmtree: копия ничего бы не защитила.
REBUILT_GROUP = "skills"
LIMIT_KEY = "LAYOUT_REMOVE_MAX_PERCENT"
LIFT_ARG = "--lift-threshold"
ROLLBACK_ARG = "--rollback-of"
PACKAGE_ROOT_ARG = "--package-root"
RELEASE_ARG = "--release-held"
# Пометка перед «снят»: слово действия новое не вводится (откат Ф-г прочёл бы его как беду),
# а незнакомая строка «#» старые разборщики пропускают.
SEED_MARK = "# по истории пакета: "
HISTORY_RULES = ("harness", "config", "layout-history-paths.yaml")
# Слова суда отката и слова описи (KEPT_REASONS) — разные: перевод в одном месте.
KEPT_WORDS = {"правлен здесь": "правлен после обновления"}
OCCUPIED = "занято"
UPDATER = layout_shelter.UPDATER
UPDATER_PARTS = (UPDATER, "scripts/lib/updater_")
# Сторож команд судит одной сборкой: на время укладки её полный набор лежит запасом (layout_shelter.stage_guard), а разрезанный
# сторож ложится целиком: одна удержанная правка копии заперла бы Bash.
GUARD = layout_shelter.GUARD
GUARD_PARTS = (GUARD, "scripts/lib/guard_")
# Точки входа, разрезанные на части. Карта — из пакета, откуда зовётся дверь: в проекте до укладки лежит
# прежняя, и о новом разрезе она не знает.
SPLIT_ENTRIES = frozenset({**demon_parts.PARTS, **demon_parts.PY_PARTS})
SELFTEST_DOORS = ("HARNESS_LAYOUT_KILL_AFTER_WRITE", "HARNESS_LAYOUT_PLAN_OUT")


# Тело двери — части lib/layout_door_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля: подмена
# функции двери в пробе видна каждой части. Все части читаются до первой записи в проект.
PARTS = ("plan", "archive", "rollback", "held", "write", "manifest")
PART_FILES = tuple(Path(__file__).resolve().parent / "lib" / f"layout_door_{part}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"layout-door.py: нет части {_part}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def parse_args(argv: list) -> tuple:
    options = dict(zip(argv[0::2], argv[1::2]))
    commit = options.get("--package-commit", "-")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        commit = "-"
    return (options["--plan"], options["--project"], commit, options.get(LIFT_ARG, ""),
            options.get(ROLLBACK_ARG, ""), lift_troubles(argv, options),
            options.get(PACKAGE_ROOT_ARG, "-"))


def own_archive(ready: Prepared) -> str:
    """Что «разобран» называет: архив этого прогона, даже если каталог не создан."""
    return os.environ.get("HARNESS_LAYOUT_ARCHIVE") or (ready.archive.path if ready.archive else "-")


def exclusions(ready: Prepared, forward: str) -> set:
    return {path for path in (os.environ.get("HARNESS_LAYOUT_ARCHIVE"), forward,
                              ready.archive.path if ready.archive else "") if path}


def finish_rollback(ready: Prepared, package: str, project: str, selftest: bool) -> int:
    rollback = ready.rollback
    print(rollback_line(rollback, ready.removals))
    settle_rollback_manifest(rollback, ready, package, project)
    occupied = sorted(rel for rel, why in rollback.kept.items() if why == OCCUPIED)
    if occupied:
        print("дверь укладки: не возвращено, путь занят: " + ", ".join(occupied), file=sys.stderr)
        return EXIT_FAILED
    read_orphans(own_archive(ready), exclusions(ready, rollback.given), rollback.given, selftest)
    return 0


def release_troubles(entries: list, parsed, archive: str, troubles: list) -> None:
    """Снимается удержанное этой описью в законченный архив прогона; сторож — нет: он бережёт живую базу копии."""
    troubles += [Trouble(f"сторож команд копии не снимается: {e.rel}") for e in entries if e.rel.startswith(GUARD_PARTS)]
    root = os.path.realpath(config.backup_dir() / "раскладка")
    if not is_inside(archive, root) or archive == root:
        troubles.append(Trouble(f"архив прямого прогона вне каталога копий: {archive}"))
        return
    journal, exists = read_forward_journal(archive, troubles)
    if journal is not None and not (exists and journal.has_total):
        troubles.append(Trouble(f"прямой прогон не закончен: {archive}"))
    for entry in entries:
        row = parsed.kept.get(entry.rel) if parsed is not None else None
        if entry.state != "differs" or row is None or row[1] != layout_manifest.REASON_COPY_EDIT:
            troubles.append(Trouble(f"не удержан как правка копии: {entry.rel}"))
        elif os.path.lexists(os.path.join(archive, "files", entry.rel)):
            troubles.append(Trouble(f"копия уже есть в архиве: {entry.rel}"))


def release_held(plan_raw: bytes, project: str, given: str) -> int:
    """Файлы выпуска поверх удержанных правок копии. Опись — последней: обрыв откатят журнал и прежняя опись.

    Копии всех правок — до первой строки журнала: путь из журнала откат перекрывает прежней версией,
    и правка, чья копия не легла (нет места), ушла бы с диска."""
    troubles: list = []
    real, archive_dir = os.path.realpath(project), os.path.realpath(given)
    entries = [e for e in (classify(r, project, real, troubles, [], []) for r in parse_plan(plan_raw)) if e]
    parsed = read_prior(project).parsed
    release_troubles(entries, parsed, archive_dir, troubles)
    if troubles or not entries:
        return refuse(troubles or [Trouble("снимать нечего")])
    archive = Archive(archive_dir, os.open(os.path.join(archive_dir, "journal.tsv"), os.O_WRONLY | os.O_APPEND))
    try:
        for entry in entries:
            make_copy(entry, archive)
        for entry in entries:
            if blob(entry.dst) != entry.blob_old:
                raise Stop(f"правлен во время снятия: {entry.rel}")
            write_journal_line(archive.fd, layout_journal.RELEASED_PREFIX + entry.rel)
            archive.log("перекрыт", entry.blob_old, entry.blob_new, entry.rel)
            replace_file(entry)
            archive.log("готово", "-", "-", entry.rel)
    except (Stop, OSError) as failure:
        print(f"дверь укладки: удержание не снято, дальше не пишу: {failure}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        os.close(archive.fd)
    for entry in entries:
        del parsed.kept[entry.rel]
        parsed.body[entry.rel] = (entry.blob_new, entry.group)
        print(f"опись: удержание снято: {entry.rel}; прежний файл — {os.path.join(archive_dir, 'files', entry.rel)}")
    write_manifest(project, layout_manifest.render(parsed).encode("utf-8"))
    return 0


def usage_wanted(argv: list) -> bool:
    given = dict(zip(argv[0::2], argv[1::2]))
    return bool(HELP_ARGS & set(argv)) or any(name not in given for name in REQUIRED_ARGS)


def main(argv: list) -> int:
    if usage_wanted(argv):
        print(__doc__)
        return EXIT_USAGE
    plan_file, project, package, lift, rollback_of, bad_args, package_root = parse_args(argv)
    if bad_args:
        return refuse(bad_args)
    releasing = dict(zip(argv[0::2], argv[1::2])).get(RELEASE_ARG)
    if releasing is not None:
        return release_held(Path(plan_file).read_bytes(), project, releasing)
    selftest = os.environ.get("HARNESS_SELFTEST") == "1"
    kill_after = 0
    for name in SELFTEST_DOORS:
        if os.environ.get(name) and not selftest:
            print(f"{name} вне самотеста — не действует")
    if selftest and os.environ.get("HARNESS_LAYOUT_KILL_AFTER_WRITE"):
        kill_after = int(os.environ["HARNESS_LAYOUT_KILL_AFTER_WRITE"])
    plan_raw = Path(plan_file).read_bytes()
    ready = pass_one(plan_raw, project, selftest, lift, rollback_of, PackageHistory(package_root))
    if ready.troubles:
        return refuse(ready.troubles)
    for note in ready.notes + ready.seed_lines:
        print(note)
    plan_out = os.environ.get("HARNESS_LAYOUT_PLAN_OUT") if selftest else None
    if plan_out:
        Path(plan_out).write_bytes(b"".join(
            f"{e.group}\t{e.src}\t{e.rel}\0".encode("utf-8") for e in ready.entries))
    code = pass_two(ready, project, kill_after)
    if code != 0:
        return code
    for line in replaced_lines(ready):
        print(line)
    if ready.rollback is not None:
        return finish_rollback(ready, package, project, selftest)
    settle_manifest(ready, package, project, after_removal_lines(ready.removals, project, lift))
    read_orphans(own_archive(ready), exclusions(ready, ""), "", selftest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
