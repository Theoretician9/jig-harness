#!/usr/bin/env python3
"""Постановка версии нового вида панели: сверить файлы с описью, положить рядом, переставить ссылку.

    python3 harness/panel/view_install.py <каталог сборки> <версия> <sha256 файла SHA256SUMS> [--место <каталог>]

Скрипт вида работает на адресе панели, поэтому ставятся только сверенные файлы. Опись SHA256SUMS
лежит в сборке, а её отпечаток приходит отдельно, от того, кто сборку выпустил: подменить файлы
вместе с описью недостаточно. Каталоги закрыты от записи группой: служба панели свои страницы
лишь читает. Её группу называет EVENTS_GROUP в harness.conf, а файлы получают группу от каталога состояния; прочесть
их служба не сможет — это отказ, а не «поставлен».

Версия уже стоит — она сверяется заново, и переставляется только ссылка; так и откатываются.
Коды: 0 — ссылка current указывает на версию; 1 — отказ, стоит прежняя.
"""
import argparse
import grp
import hashlib
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

import settings

LIST = "SHA256SUMS"
CURRENT = "current"
FOLDER_MODE = 0o2750        # 2 — новое внутри наследует группу каталога, а не основную группу того, кто ставит
VERSION = re.compile(r"\d[\w.-]*")
ROW = re.compile(r"([0-9a-f]{64})  ([\w-][\w.-]*(?:/[\w-][\w.-]*)*)")


class Refusal(Exception):
    """Ставить нельзя; причина — словами."""


def content(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        return file.read()


def checked(folder: Path, finger: str | None = None) -> dict[str, bytes]:
    """{имя: содержимое} сборки, где всё сошлось: файлы — с описью, лишних нет. finger — отпечаток самой описи;
    служба его не знает и сверяет только файлы."""
    try:
        listing = content(folder / LIST)
        if finger is not None and hashlib.sha256(listing).hexdigest() != finger:
            raise Refusal(f"отпечаток {LIST} не тот, что назван")
        rows = [ROW.fullmatch(line) for line in listing.decode().splitlines()]
        if not rows or not all(rows):
            raise Refusal(f"{LIST} не разобран")
        wanted = {row[2]: row[1] for row in rows}
        present = {(Path(place) / name).relative_to(folder).as_posix()
                   for place, folders, names in os.walk(folder)
                   for name in names + [f for f in folders if (Path(place) / f).is_symlink()]}
        if present != {*wanted, LIST}:
            raise Refusal(f"состав файлов разошёлся с описью: {sorted(present ^ {*wanted, LIST})[:5]}")
        found = {}
        for name, digest in wanted.items():
            if not stat.S_ISREG((folder / name).lstat().st_mode):
                raise Refusal(f"{name} — не обычный файл")
            found[name] = content(folder / name)
            if hashlib.sha256(found[name]).hexdigest() != digest:
                raise Refusal(f"{name} не сошёлся с описью")
        if "index.html" not in found:
            raise Refusal("в сборке нет index.html")
        return {**found, LIST: listing}
    except (OSError, UnicodeDecodeError) as error:
        raise Refusal(f"сборка не прочитана: {error}") from error


def service_group() -> int:
    name = settings.значение("EVENTS_GROUP")[0]
    try:
        return grp.getgrnam(name or "").gr_gid
    except KeyError:
        raise Refusal(f"группы службы панели нет: EVENTS_GROUP=«{name or ''}»") from None


def opened(path: Path, group: int) -> None:
    """Каталог проходим, файл читается группой службы."""
    info = path.lstat()
    need = 0o5 if stat.S_ISDIR(info.st_mode) else 0o4
    given = info.st_mode >> 3 if info.st_gid == group else info.st_mode
    if given & need != need:
        raise Refusal(f"служба панели не прочтёт {path.name}: группа {info.st_gid}, права {stat.S_IMODE(info.st_mode):o}, "
                      f"а группа службы — {group}")


def readable(version: Path, group: int) -> None:
    for path in (version, *version.rglob("*")):
        opened(path, group)


def shown(place: Path) -> None:
    """Служба читает вид по пути из настройки: поставленное в другое место она не покажет."""
    wanted = settings.значение("PANEL_UI_DIR")[0]
    if not wanted or Path(os.path.abspath(wanted)) != Path(os.path.abspath(place)) / CURRENT:
        raise Refusal(f"служба читает вид из PANEL_UI_DIR=«{wanted or ''}», а место — {place}")


def claim(place: Path) -> None:
    """Каталог места: свой и настоящий. Рядом пишет и служба, она могла подставить ссылку, а смена прав ушла бы
    в чужой каталог, — поэтому судится и меняется один и тот же открытый каталог."""
    place.mkdir(exist_ok=True)
    try:
        folder = os.open(place, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except NotADirectoryError:
        raise Refusal(f"{place} — ссылка, а не каталог: её могли подставить") from None
    try:
        if os.fstat(folder).st_uid != os.geteuid():
            raise Refusal(f"{place} — чужой каталог")
        os.fchmod(folder, FOLDER_MODE)
    finally:
        os.close(folder)


def lay(files: dict[str, bytes], target: Path, group: int) -> None:
    """Пишутся уже сверенные байты, а не файлы сборки: между сверкой и копией их могли подменить."""
    with tempfile.TemporaryDirectory(prefix=".ставится-", dir=target.parent) as draft:
        root = Path(draft) / "вид"
        root.mkdir()
        for name, body in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
            path.chmod(0o640)
        for place, _, _ in os.walk(root):
            os.chmod(place, FOLDER_MODE)
        readable(root, group)
        root.rename(target)


def switch(place: Path, version: str) -> None:
    draft = place / f".current.{os.getpid()}"
    draft.symlink_to(version)
    draft.replace(place / CURRENT)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Поставить сверенную версию вида панели")
    parser.add_argument("build", type=Path)
    parser.add_argument("version")
    parser.add_argument("finger")
    parser.add_argument("--место", dest="place", type=Path, default=Path(settings.конф.конфиг()["PANEL_STATE_DIR"]) / "ui")
    args = parser.parse_args(argv)
    try:
        if not VERSION.fullmatch(args.version):
            raise Refusal(f"версия «{args.version}» не похожа на номер")
        files = checked(args.build, args.finger)
        group = service_group()
        shown(args.place)
        claim(args.place)
        target = args.place / args.version
        if target.exists():
            checked(target, args.finger)
        else:
            lay(files, target, group)
        # Соседние версии не судятся: испорченная прежняя не должна мешать поставить новую.
        opened(args.place, group)
        readable(target, group)
        switch(args.place, args.version)
    except (Refusal, OSError) as error:
        print(f"вид панели не поставлен: {error}", file=sys.stderr)
        return 1
    print(f"вид панели {args.version} поставлен: {args.place / CURRENT}, файлов {len(files) - 1}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
