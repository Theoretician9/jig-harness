#!/usr/bin/env python3
"""Какие резервные копии лишние: один судья для ночных, предвыкатных и предобновленческих.

Старую копию можно убрать, только когда есть хотя бы keep ЦЕЛЫХ новее неё. Целая —
та, на которую создатель, закончив, поставил печать: опись «размер<TAB>путь» всех файлов;
судья сверяет её с диском, поэтому недоснятая, пустая и обрезанная копии не считаются.
Копия без печати (снята до появления печатей) сама никого не заменяет, а убирается по тому
же счёту. Начатую и брошенную копию отличает от неё метка начала: её ставит создатель, а
печать снимает. Дата в имени из будущего не считается и не убирается: возраст такой копии неизвестен.

    copy_seal.py start <каталог>                                 # копия начата (каталог создаёт сама)
    copy_seal.py seal <каталог>                                  # копия готова: печать
    copy_seal.py surplus <где> <маска> <keep> [--days N] [--same-files] [--records <каталог>]
        # имена лишних построчно; код 1 — судить нечем, лишних не названо
    copy_seal.py leftovers <где> <маска> --keep N [--tight]
        # имена брошенных (метка начала без печати) сверх N новейших; --tight — диск тесен:
        # и те, кого заменяет копия новее; с дампом базы — только целая. Последний «….НЕПОЛНЫЙ» остаётся
    copy_seal.py parts <где> <маска> [--records <каталог>]
        # обрывки «….part»; пусто, если готовой копии рядом нет
  --days N       только старше N суток по дате в имени
  --same-files   новее считается лишь копия, где есть каждый файл старой, и неполный тоже: ночная копия без
                 дампа базы (продукт выключен) не заменяет последнюю, где он есть
  --records      записи постановок обновления: копия, названная в незаконченной, не лишняя
                 никогда — по ней вернутся правки хозяина; запись не читается — код 1
"""
import argparse
import fnmatch
import json
import math
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

SEAL = ".copy-seal"
STARTED = ".copy-started"
PART = ".part"
UNFINISHED_RECORDS = "*.не-закончена.json"    # так их зовёт updater_rollback.py
STAMP = re.compile(r"(\d{4})-?(\d{2})-?(\d{2})[-_](\d{2})(\d{2})(\d{2})?(?!\d)")
UNFINISHED = ".НЕПОЛНЫЙ"    # так backup.sh называет оборванный дамп


def files_of(copy: Path) -> dict:
    """{путь: размер} обычных файлов копии; каталог, который не читается, — OSError."""
    def fail(error):
        raise error
    found = {}
    for folder, _, names in os.walk(copy, onerror=fail):
        for name in names:
            path = Path(folder) / name
            if name not in (SEAL, SEAL + PART, STARTED) and not name.endswith(UNFINISHED) and not path.is_symlink():
                found[str(path.relative_to(copy))] = path.stat().st_size
    return found


def torn_of(copy: Path) -> dict:
    """{имя, под которым лежал бы целый файл: размер} непустых «….НЕПОЛНЫЙ» копии."""
    return {str(path.relative_to(copy)).removesuffix(UNFINISHED): path.stat().st_size
            for path in copy.rglob("*" + UNFINISHED)
            if path.is_file() and not path.is_symlink() and path.stat().st_size}


def start(copy: Path) -> None:
    copy.mkdir(mode=0o700, parents=True, exist_ok=True)
    (copy / STARTED).touch()


def seal(copy: Path) -> None:
    draft = copy / (SEAL + PART)
    listing = "".join(f"{size}\t{path}\n" for path, size in sorted(files_of(copy).items()))
    draft.write_text(listing, encoding="utf-8", errors="surrogateescape")
    draft.rename(copy / SEAL)
    (copy / STARTED).unlink(missing_ok=True)


def is_whole(copy: Path) -> bool:
    try:
        rows = (copy / SEAL).read_text(encoding="utf-8", errors="surrogateescape").splitlines()
        listed = {path: int(size) for size, path in (row.split("\t", 1) for row in rows)}
        present = files_of(copy)
    except (OSError, ValueError):
        return False
    return any(listed.values()) and all(present.get(path) == size for path, size in listed.items())


def taken_at(name: str) -> datetime | None:
    match = STAMP.search(name)
    try:
        return datetime(*(int(part or 0) for part in match.groups())) if match else None
    except ValueError:
        return None


def needed(records: Path | None) -> set:
    """Имена копий, на которые ссылаются незаконченные обновления; нечитаемая запись — ValueError."""
    return {Path(json.loads(file.read_text(encoding="utf-8"))["копия"]).name
            for file in (records.glob(UNFINISHED_RECORDS) if records else ())}


def is_dump(path: str) -> bool:
    return fnmatch.fnmatchcase(Path(path).name, "db-*.dump") or Path(path).name == "база.dump"


def being_written(copy: Path, now: datetime) -> bool:
    """Создатель другого процесса ещё пишет: что-то в копии менялось меньше часа назад."""
    latest = max(p.lstat().st_mtime for p in (copy, *copy.rglob("*")))
    return now.timestamp() - latest < 3600


def leftovers(where: Path, mask: str, now: datetime, keep: int, tight: bool) -> list:
    """Имена брошенных копий, которые можно убрать. Всегда — та, у которой не меньше keep неполных новее
    с теми же файлами: неудачные ночи подряд не копятся. При тесном диске ещё и та, чьи файлы есть в
    целой новее, а без дампа — в более новой или в готовой с дампом: место нужнее новому дампу.
    Где базы нет, старая готовая свежую неполную не заменяет: имена те же, а данные старые.
    Копия, которую сейчас пишут, не отдаётся никогда, как и та, чей «….НЕПОЛНЫЙ» нечем заменить: в новее
    его нет ни целым, ни неполным того же размера или больше."""
    names = [e.name for e in where.iterdir() if e.is_dir() and not e.is_symlink()
             and fnmatch.fnmatchcase(e.name, mask) and taken_at(e.name)]
    names.sort(key=taken_at, reverse=True)
    content = {n: {path for path, size in files_of(where / n).items() if size} for n in names}
    ready = [n for n in names if not (where / n / STARTED).exists()]

    def replacing(name: str) -> list:
        return [content[n] for n in ready if taken_at(n) > taken_at(name) or any(map(is_dump, content[n]))]

    dead, whole, newer = [], [], []
    held = {}        # {имя: наибольший размер} в остающихся копиях новее; целый файл больше любого обрывка
    for name in names:
        files, torn = content[name], torn_of(where / name)
        if name in ready:
            if is_whole(where / name):
                whole.append(files)
                held.update(dict.fromkeys(files, math.inf))
            continue
        covered = any(files <= other for other in (whole if any(map(is_dump, files)) else replacing(name) + newer))
        crowd = sum(files <= other for other in newer) >= keep
        if (crowd or tight and covered) and all(size <= held.get(path, 0) for path, size in torn.items()) \
                and not being_written(where / name, now):
            dead.append(name)
        else:
            newer.append(files)
            for path, size in {**torn, **dict.fromkeys(files, math.inf)}.items():
                held[path] = max(size, held.get(path, 0))
    return dead


def parts(where: Path, mask: str, records: Path | None, now: datetime) -> list:
    """Обрывки «<имя копии>.part»: готовая копия рядом есть, их не пишут и ни одна запись их не ждёт."""
    kept = needed(records)
    entries = [e for e in where.iterdir() if e.is_dir() and not e.is_symlink()]
    if not any(fnmatch.fnmatchcase(e.name, mask) for e in entries):
        return []
    return [e.name for e in entries if fnmatch.fnmatchcase(e.name, mask + PART) and e.name not in kept
            and not being_written(e, now)]


def surplus(where: Path, mask: str, keep: int, now: datetime, days: int = 0, same_files: bool = False,
            records: Path | None = None) -> list:
    """Имена лишних копий, старые последними."""
    kept, dated = needed(records), []
    for entry in where.iterdir():
        taken = taken_at(entry.name)
        if fnmatch.fnmatchcase(entry.name, mask) and entry.is_dir() and not entry.is_symlink() \
                and taken and taken <= now:
            dated.append((taken, entry.name))
    extra, whole = [], []       # whole — состав каждой целой, новые первыми
    for taken, name in sorted(dated, reverse=True):
        try:
            files = {path for path, size in files_of(where / name).items() if size}
            contents = files | set(torn_of(where / name))
        except OSError as error:
            print(f"{name} не прочитана: {error}", file=sys.stderr)
            continue
        newer = [content for content in whole if not same_files or contents <= content]
        if name not in kept and len(newer) >= keep and now - taken > timedelta(days=days):
            extra.append(name)
        elif is_whole(where / name):
            whole.append(files)
    return extra


def count(text: str) -> int:
    if not re.fullmatch(r"[1-9]\d{0,3}", text):
        raise argparse.ArgumentTypeError(f"«{text}» не целое от 1 до 9999")
    return int(text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "seal"):
        commands.add_parser(name).add_argument("copy", type=Path)
    for name in ("leftovers", "parts"):
        dead = commands.add_parser(name)
        dead.add_argument("where", type=Path)
        dead.add_argument("mask")
        dead.add_argument("--records", type=Path)
        dead.add_argument("--keep", type=count, default=3)
        dead.add_argument("--tight", action="store_true")
    judge = commands.add_parser("surplus")
    judge.add_argument("where", type=Path)
    judge.add_argument("mask")
    judge.add_argument("keep", type=count)
    judge.add_argument("--days", type=count, default=0)
    judge.add_argument("--same-files", action="store_true")
    judge.add_argument("--records", type=Path)
    args = parser.parse_args()
    try:
        if args.command in ("start", "seal"):
            {"start": start, "seal": seal}[args.command](args.copy)
            return 0
        now = datetime.now()
        if args.command == "leftovers":
            found = leftovers(args.where, args.mask, now, args.keep, args.tight)
        elif args.command == "parts":
            found = parts(args.where, args.mask, args.records, now)
        else:
            found = surplus(args.where, args.mask, args.keep, now, args.days, args.same_files, args.records)
        for name in found:
            print(name)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
