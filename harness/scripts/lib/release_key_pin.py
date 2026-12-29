#!/usr/bin/env python3
"""Root-часть доставки ключа выпуска: положить ключ и вписать его в паспорт, и только это.

Спека: docs/specs/2026-12-24-release-key-delivery.md, §4.3. Зовут write-key.py --pin-release-key
(правило sudo панели) и установщик при --resume. Шагов два, и паспорт последний: файл без строки
паспорта безвреден, а между ними агент проверяет, что ключ читается и сходится с выпуском.
Лежащий чужой ключ не заменяется никогда.

    release_key_pin.py key|passport <отпечаток>   # под root
    release_key_pin.py --fingerprint <файл>       # отпечаток строки подписанта
    release_key_pin.py --allowed <файл> <копия>   # 0 — список рядом с файлом пускает копию, 1 — причина в stderr
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import fcntl
import hashlib
import os
import re
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

PASSPORT_KEY = "RELEASE_SIGNERS_FILE"
FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
SIGNER = re.compile(r'harness-release namespaces="git" ssh-ed25519 ([A-Za-z0-9+/]+={0,2})\n?')
PASSPORT_LINE = re.compile(rf"^\s*(?:export\s+)?{PASSPORT_KEY}\s*=.*(?:\n|\Z)", re.M)
SOURCE_MAX_BYTES = 1024
KEY_MODE = 0o644
# RFC 8709: строка типа и строка из 32 байт, у каждой длина в 4 байтах (RFC 4251); хвоста нет.
ED25519_HEAD = b"\0\0\0\x0bssh-ed25519\0\0\0\x20"
ED25519_BYTES = len(ED25519_HEAD) + 32


@dataclass(frozen=True)
class Place:
    """Место root; проба подставляет своё, у запущенной двери оно постоянное."""
    etc: Path = Path("/etc/harness")
    owner: int = 0

    @property
    def key(self) -> Path:
        return self.etc / "release-signers"

    @property
    def passport(self) -> Path:
        return self.etc / "install.conf"


class Refusal(Exception):
    pass


def parse_signer(text: str) -> tuple[str, str]:
    """(строка подписанта, отпечаток) — из ровно одной строки заданного вида."""
    found = SIGNER.fullmatch(text)
    if not found:
        raise Refusal("не одна строка подписанта harness-release с ключом ssh-ed25519")
    try:
        blob = base64.b64decode(found[1], validate=True)
    except binascii.Error:
        raise Refusal("ключ не разбирается") from None
    if len(blob) != ED25519_BYTES or not blob.startswith(ED25519_HEAD):
        raise Refusal("ключ не ssh-ed25519 из 32 байт")
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
    line = f'harness-release namespaces="git" ssh-ed25519 {base64.b64encode(blob).decode()}\n'
    return line, f"SHA256:{digest}"


def read_signer(path: Path) -> tuple[str, str]:
    """Как parse_signer, из файла: не по ссылке и не больше предела."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            raw = handle.read(SOURCE_MAX_BYTES + 1)
    except OSError as trouble:
        raise Refusal(f"{path} не прочитан: {trouble.strerror}") from None
    if len(raw) > SOURCE_MAX_BYTES:
        raise Refusal(f"{path} длиннее {SOURCE_MAX_BYTES} байт")
    return parse_signer(raw.decode("utf-8", errors="replace"))


def list_refusal(source: Path, name: str) -> str:
    """Почему копии name ключ source не закрепляется; пусто — список рядом с ним её пускает."""
    try:
        lines = source.with_name("release-signers-copies").read_text(encoding="utf-8").split("\n")
    except OSError as trouble:
        return f"список копий не прочитан: {trouble.strerror}"
    except UnicodeDecodeError:
        return "список копий не прочитан: не UTF-8"
    if not any(line.strip() for line in lines):
        return "список копий пуст"
    listed = "*" in lines or bool(name) and hashlib.sha256(name.encode()).hexdigest() in lines
    return "" if listed else "копии нет в списке выпуска"


def require_root_only(path: Path, kind, place: Place) -> os.stat_result:
    info = path.lstat()
    if not kind(info.st_mode):
        raise Refusal(f"{path} — ссылка или не тот вид файла")
    if info.st_uid != place.owner:
        raise Refusal(f"{path}: владелец не root")
    if info.st_mode & 0o022:
        raise Refusal(f"{path}: права дают запись не только root")
    return info


@contextlib.contextmanager
def draft(target: Path, text: str, mode: int, owner: tuple[int, int] | None = None):
    """Готовый временный файл рядом с целью; имя убирается, если его не забрали."""
    handle, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with open(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            # mkstemp даёт 0600: такой ключ прочёл бы root, но не агент, и копия заперлась бы.
            os.fchmod(out.fileno(), mode)
            if owner:
                os.fchown(out.fileno(), *owner)
            os.fsync(out.fileno())
        yield Path(name)
    finally:
        Path(name).unlink(missing_ok=True)


def key_info(finger: str, place: Place) -> os.stat_result | None:
    """stat лежащего нашего ключа, None — файла нет; чужой ключ и чужой файл — отказ."""
    try:
        info = require_root_only(place.key, stat.S_ISREG, place)
    except FileNotFoundError:
        return None
    try:
        laid = read_signer(place.key)[1]
    except Refusal as why:
        raise Refusal(f"на месте ключа другое содержимое, не трогаю: {why}") from None
    if laid != finger:
        raise Refusal(f"закреплён другой ключ {laid}, не трогаю")
    return info


def lay_key(line: str, finger: str, place: Place) -> str:
    info = key_info(finger, place)
    if info is None:
        with draft(place.key, line, KEY_MODE) as ready:
            try:
                os.link(ready, place.key)   # rename затёр бы ключ, появившийся после сверки
            except FileExistsError:
                raise Refusal("ключ появился во время записи, не трогаю") from None
        return "ключ положен"
    if stat.S_IMODE(info.st_mode) != KEY_MODE:
        os.chmod(place.key, KEY_MODE)   # каталог пишет только root: подменить имя некому
        return "права ключа исправлены"
    return "ключ уже лежит"


def write_passport(finger: str, place: Place) -> str:
    info = key_info(finger, place)
    if info is None or stat.S_IMODE(info.st_mode) != KEY_MODE:
        raise Refusal("ключ не лежит или не читается всем: паспорт не тронут")
    passport = require_root_only(place.passport, stat.S_ISREG, place)
    text = place.passport.read_text(encoding="utf-8")
    values = [config.из_текста(line).get(PASSPORT_KEY, "") for line in PASSPORT_LINE.findall(text)]
    if values == [str(place.key)]:
        return "паспорт уже называет ключ"
    if any(value not in ("", str(place.key)) for value in values):
        raise Refusal("паспорт называет другой файл ключа, не трогаю")
    rest = PASSPORT_LINE.sub("", text)
    rest += "" if not rest or rest.endswith("\n") else "\n"
    mode, owner = stat.S_IMODE(passport.st_mode), (passport.st_uid, passport.st_gid)
    with draft(place.passport, text, mode, owner) as copy:
        os.link(copy, place.passport.with_name(f"install.conf.{time.time_ns()}"))
    with draft(place.passport, f'{rest}{PASSPORT_KEY}="{place.key}"\n', mode, owner) as ready:
        os.replace(ready, place.passport)
    return "паспорт дописан"


def run(step: str, finger: str, source: Path, place: Place = Place()) -> tuple[int, str]:
    """(код, слова). Ключ берётся только из source: его текста и путей вызов не принимает."""
    try:
        if step not in ("key", "passport") or not FINGERPRINT.fullmatch(finger):
            raise Refusal("нужно: key или passport и отпечаток SHA256:…")
        require_root_only(place.etc, stat.S_ISDIR, place)
        line, given = read_signer(source)
        if given != finger:
            raise Refusal(f"в выпуске ключ {given}, а сверен {finger}")
        lock = os.open(place.etc, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return 0, lay_key(line, finger, place) if step == "key" else write_passport(finger, place)
        finally:
            os.close(lock)
    except (Refusal, OSError, UnicodeDecodeError) as trouble:
        return 1, str(trouble)


def main(argv: list[str], source: Path) -> int:
    if len(argv) == 2 and argv[0] == "--fingerprint":
        try:
            print(read_signer(Path(argv[1]))[1])
        except Refusal as why:
            print(f"[ключ выпуска] отказ: {why}", file=sys.stderr)
            return 1
        return 0
    if len(argv) == 3 and argv[0] == "--allowed":
        why = list_refusal(Path(argv[1]), argv[2])
        if why:
            print(why, file=sys.stderr)
        return 1 if why else 0
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("[ключ выпуска] отказ: нужен root — право панели уже закрыто или вызов не через неё", file=sys.stderr)
        return 1
    code, words = run(argv[0], argv[1], source)
    print(f"[ключ выпуска] {'отказ: ' if code else ''}{words}", file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    # Пакет установщика: harness/scripts/lib → harness/config.
    sys.exit(main(sys.argv[1:], Path(__file__).resolve().parents[2] / "config" / "release-signers"))
