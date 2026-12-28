#!/usr/bin/env python3
"""Возраст последней удачной копии данных — судит сами копии, а не их расписание.

Демона копии можно снять вместе с меткой: строку крона закомментировать, срок убрать
из HEARTBEAT_PERIODS. Сторож меток судит только метки из списка, поэтому тогда молчит,
а копия стареет. Здесь ни расписание, ни список меток не читаются. Зовёт sentinel.sh.

    backup_age.py --copies <BACKUP_DIR> --mark <метка копии> --seen <файл> \
                  --paths "<путь> …" --max-hours N

--copies    каталог ночных копий: удачная — целая по печати (copy_seal.py) либо снятая до
            появления печатей; время — из имени.
--mark      метка демона копии. Она лишь доказывает, что копия когда-то удавалась.
--seen      помнит то же без метки: ставится, когда удачная копия найдена.
--paths     внешние копии через пробел: файл, который задание трогает при удаче, или каталог
            копий (время новейшего непустого файла, кроме *.part). Названный путь обязан существовать.

Код 0 — свежо или копий никогда не было; 10 — беда, текст в stdout.
"""
from __future__ import annotations

import argparse
import fnmatch
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import copy_seal  # noqa: E402

OWN_COPY = "20[0-9][0-9]-[01][0-9]-[0-3][0-9]_[0-2][0-9][0-5][0-9]"    # имя даёт backup.sh, COPY_NAME_FORMAT
DEFAULT_HOURS = 48
CLOCK_SKEW = timedelta(hours=1)
UNFINISHED = ".part"    # так задание называет файл, который ещё пишет


class Trouble(Exception):
    """Судить нечем или копии нет — текст для владельца."""


def exists(path: Path) -> bool:
    """Path.exists() принимает часть отказов чтения за «нет»; здесь «нет» — только «нет»."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def is_ready(copy: Path) -> bool:
    if exists(copy / copy_seal.SEAL):
        return copy_seal.is_whole(copy)
    return not exists(copy / copy_seal.STARTED) and any(copy_seal.files_of(copy).values())


def newest_own(where: Path, mark: Path, seen: Path, now: datetime, limit: timedelta) -> datetime | None:
    """Время последней удачной ночной копии; None — их никогда не было."""
    try:
        names = [entry.name for entry in where.iterdir() if fnmatch.fnmatchcase(entry.name, OWN_COPY)]
    except FileNotFoundError:
        names = []
    except OSError as error:
        raise Trouble(f"каталог копий {where} не читается ({error.strerror})") from error
    taken = {name: copy_seal.taken_at(name) for name in names}
    dated = sorted(((at, name) for name, at in taken.items() if at and at <= now + CLOCK_SKEW), reverse=True)
    ahead = [at for at in taken.values() if at and at > now + CLOCK_SKEW]
    unreadable = []
    for at, name in dated:
        try:
            if is_ready(where / name):
                return at
        except OSError:
            unreadable.append(name)
    if unreadable:
        raise Trouble(f"копии в {where} не читаются, удачной среди остальных нет")
    if ahead:
        raise Trouble(f"в {where} время последней копии в будущем ({max(ahead):%d.%m.%Y %H:%M}), другой удачной нет")
    try:
        had = exists(mark) or exists(seen)
    except OSError as error:
        raise Trouble(f"метка копии {mark} не читается ({error.strerror})") from error
    # Первая копия новой установки ещё пишется — не беда; попытки старше предела без удачи — беда.
    if had or (dated and now - dated[-1][0] > limit):
        raise Trouble(f"в {where} нет ни одной удачной копии")
    return None


def newest_external(place: Path) -> datetime:
    try:
        if not exists(place):
            raise Trouble(f"внешней копии {place} нет")
        if place.is_file():
            return datetime.fromtimestamp(place.stat().st_mtime)
        times = [(place / name).stat().st_mtime for name, size in copy_seal.files_of(place).items()
                 if size and not name.endswith(UNFINISHED)]
    except OSError as error:
        raise Trouble(f"внешняя копия {place} не читается ({error.strerror})") from error
    if not times:
        raise Trouble(f"во внешней копии {place} нет ни одного дописанного файла")
    return datetime.fromtimestamp(max(times))


def judged(name: str, taken: datetime, now: datetime, limit: timedelta) -> str | None:
    """Беда о возрасте или None. Время из будущего возраста не доказывает."""
    if taken > now + CLOCK_SKEW:
        return f"{name}: время последней копии в будущем ({taken:%d.%m.%Y %H:%M})"
    if now - taken <= limit:
        return None
    hours = int((now - taken).total_seconds() // 3600)
    return f"{name}: последняя удачная копия {taken:%d.%m.%Y %H:%M}, ей {hours} ч при пределе {limit // timedelta(hours=1)} ч"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--copies", default="")
    parser.add_argument("--mark", type=Path, required=True)
    parser.add_argument("--seen", type=Path, required=True)
    parser.add_argument("--paths", default="")
    parser.add_argument("--max-hours", default="")
    args = parser.parse_args()
    now, troubles = datetime.now(), []
    hours = DEFAULT_HOURS
    if re.fullmatch(r"[1-9]\d{0,4}", args.max_hours):
        hours = int(args.max_hours)
    elif args.max_hours:
        print(f"BACKUP_AGE_MAX_HOURS=«{args.max_hours}» не целое от 1 — сужу по {hours} ч", file=sys.stderr)
    limit = timedelta(hours=hours)

    def look(name: str, find) -> None:
        try:
            taken = find()
            trouble = taken and judged(name, taken, now, limit)
        except Trouble as error:
            trouble = str(error)
        if trouble:
            troubles.append(trouble)

    def own() -> datetime | None:
        taken = newest_own(Path(args.copies), args.mark, args.seen, now, limit)
        if taken:
            args.seen.touch()
        return taken

    if args.copies:
        look("ночная копия", own)
    for path in args.paths.split():
        look(f"внешняя копия {path}", lambda place=Path(path): newest_external(place))
    if not troubles:
        return 0
    print("Свежей резервной копии данных нет: " + "; ".join(troubles)
          + ". Задание копии выключено или падает, разбираюсь.")
    return 10


if __name__ == "__main__":
    sys.exit(main())
