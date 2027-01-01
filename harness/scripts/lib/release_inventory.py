#!/usr/bin/env python3
"""Опись папки версии: у всех копий одна и та же папка, побайтно.

Выпуск везёт файл harness/release-folder.sha256 — строку «<sha256> <755|644> <путь>» на каждый файл
папки. Отдельной подписи у описи нет: подписанный тег несёт sha256 каждого файла выпуска, значит и её.
Копия сверяет папку с описью до переключения: подпись, sha256, право исполнения, лишнее и недостающее.

    release_inventory.py --write  <каталог сборки>
    release_inventory.py --check  <репозиторий> <коммит>             опись выпуска равна его файлам
    release_inventory.py --lay    <пакет> <коммит> <папка>           папка версии из файлов выпуска
    release_inventory.py --verify <пакет> <тег> <коммит> <папка> [<файл ключа вместо паспорта>]

Код 0 — сошлось, 1 — отказ строкой «отказ: …», 2 — кривые доводы.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_links  # noqa: E402
import release_signature  # noqa: E402

INVENTORY = "harness/release-folder.sha256"
# Та же опись в корне папки, видом sha256sum: переключатель (release_links.py) сверяет по ней папку
# после укладки, когда пакета уже может не быть.
SUMS = "SHA256SUMS"
# Каталог выпуска → место в папке. Длинное раньше короткого; главы у пакета в корне, у сборки в sluzhebnoe.
PLACES = (("harness/scripts/", "scripts/"), ("harness/hooks/", "scripts/hooks/"), ("harness/", "harness/"),
          ("sluzhebnoe/UNIFIED/", "UNIFIED/"), ("UNIFIED/", "UNIFIED/"))
# Чего раскладка в scripts, harness и UNIFIED проекта не кладёт: заготовки его живых файлов, свой код
# раскладчика и опись. Равенство раскладке держит проба (test_release_inventory.py --раскладка).
NOT_IN_FOLDER = (INVENTORY, "harness/STATE.md", "harness/dev-map.yaml", "harness/mechanisms.yaml",
                 "harness/razlozhit-harnes.sh", "harness/config/logrotate-harness",
                 "harness/hooks/project-settings.json", "harness/self/MANIFEST.sha256",
                 "harness/agents/*", "harness/память/*")
# Раскладка ставит им +x сама, каким бы ни было право в git. fnmatch пускает «*» через «/», отсюда [!/].
EXECUTABLE = re.compile(r"(scripts/(hooks/)?|harness/demons/)[^/]+\.sh"
                        r"|harness/vozmozhnosti/[^/]+/(install\.sh|bin/[^/]+)")
ROW = re.compile(r"([0-9a-f]{64}) (755|644) (.+)")


class Broken(Exception):
    """Опись или папка не годятся; текст — причина."""


def folder_path(path: str) -> str | None:
    """Место файла выпуска в папке версии; None — в папку не едет."""
    if any(fnmatchcase(path, mask) for mask in NOT_IN_FOLDER):
        return None
    return next((place + path[len(start):] for start, place in PLACES if path.startswith(start)), None)


def tree_entries(repo, tree: str) -> list:
    """[(право git, sha блоба, путь)] дерева или коммита."""
    listing = release_signature._git(repo, "ls-tree", "-r", "-z", tree)
    if listing.returncode != 0:
        raise Broken(f"дерево {tree[:12]} не читается")
    rows = (entry.split(b"\t", 1) for entry in listing.stdout.split(b"\0") if entry)
    return [(meta.split()[0].decode(), meta.split()[2].decode(), release_signature._text(raw)) for meta, raw in rows]


def blobs(repo, shas: list) -> list:
    """Содержимое блобов одним вызовом git, в порядке shas."""
    batch = release_signature._git(repo, "cat-file", "--batch", stdin="".join(f"{sha}\n" for sha in shas).encode())
    if batch.returncode != 0:
        raise Broken("блобы не читаются")
    found, out, at = [], batch.stdout, 0
    for _sha in shas:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[2])
        found.append(out[end + 1:end + 1 + size])
        at = end + size + 2
    return found


def commit_files(repo, commit: str) -> dict:
    """{место в папке: (право, байты)} по блобам коммита."""
    taken = [entry for entry in tree_entries(repo, commit) if folder_path(entry[2])]
    odd = next((path for mode, _, path in taken if mode not in ("100644", "100755")), None)
    if odd:
        raise Broken(f"в папку версии едет не обычный файл: {odd}")
    files = {}
    for (mode, _, path), content in zip(taken, blobs(repo, [sha for _, sha, _ in taken])):
        _add(files, folder_path(path), mode == "100755", content)
    return files


def tree_files(root) -> dict:
    """То же по каталогу сборки: опись пишется до коммита."""
    files = {}
    for path in sorted(Path(root).rglob("*")):
        rel = path.relative_to(root).as_posix()
        place = None if path.is_dir() and not path.is_symlink() else folder_path(rel)
        if place is None:
            continue
        if path.is_symlink() or not path.is_file():
            raise Broken(f"в папку версии едет не обычный файл: {rel}")
        _add(files, place, bool(path.stat().st_mode & 0o100), path.read_bytes())
    return files


def _add(files: dict, place: str, executable: bool, content: bytes) -> None:
    if "\n" in place:
        raise Broken(f"перевод строки в имени файла: {place!r}")
    if place in files:
        raise Broken(f"два файла выпуска на одно место папки: {place}")
    files[place] = ("755" if executable or EXECUTABLE.fullmatch(place) else "644", content)


def render(files: dict) -> str:
    order = sorted(files, key=lambda path: path.encode("utf-8", "surrogateescape"))
    return "".join(f"{hashlib.sha256(files[path][1]).hexdigest()} {files[path][0]} {path}\n" for path in order)


def parse(text: str) -> dict:
    """{путь: (sha256, право)}; кривая строка, повтор и пустая опись — отказ, а не короткая папка."""
    rows = {}
    for line in text.split("\n")[:-1]:
        row = ROW.fullmatch(line)
        if not row or row[3] in rows or row[3].startswith("/") or ".." in row[3].split("/"):
            raise Broken(f"строка описи не читается: {line!r}")
        rows[row[3]] = (row[1], row[2])
    if not rows or not text.endswith("\n"):
        raise Broken("опись папки пуста или оборвана")
    return rows


def sums(rows: dict) -> bytes:
    """SHA256SUMS папки по строкам описи: порядок и содержание у всех копий одни."""
    order = sorted(rows, key=lambda path: path.encode("utf-8", "surrogateescape"))
    return "".join(f"{rows[path][0]}  {path}\n" for path in order).encode("utf-8", "surrogateescape")


def write(build) -> int:
    """Опись в каталог сборки → сколько файлов в папке."""
    files = tree_files(build)
    if not files:
        raise Broken("в сборке нет ни одного файла папки версии")
    (Path(build) / INVENTORY).write_bytes(render(files).encode("utf-8", "surrogateescape"))
    return len(files)


def shipped(repo, commit: str) -> bytes | None:
    """Байты описи, которую везёт выпуск; None — выпуск вышел без описи."""
    done = release_signature._git(repo, "cat-file", "blob", f"{commit}:{INVENTORY}")
    return done.stdout if done.returncode == 0 else None


def check_release(repo, commit: str) -> str | None:
    """Почему опись выпуска не равна его файлам; None — равна или выпуск её не везёт."""
    raw = shipped(repo, commit)
    if raw is None:
        return None
    try:
        declared, actual = parse(release_signature._text(raw)), parse(render(commit_files(repo, commit)))
    except Broken as why:
        return str(why)
    wrong = _first_difference(declared, actual)
    return f"опись папки разошлась с файлами выпуска: {wrong}" if wrong else None


def lay(repo, commit: str, target) -> int:
    """Положить папку версии из файлов коммита в пустой target → сколько файлов. Запись закрывает зовущий."""
    files = commit_files(repo, commit)
    for place, (mode, content) in files.items():
        path = Path(target) / place
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(int(mode, 8))
    listing = Path(target) / SUMS
    listing.write_bytes(sums(parse(render(files))))
    listing.chmod(0o644)
    return len(files)


def folder_rows(folder) -> dict:
    """Папка на диске в виде описи. Ссылка внутри — отказ: её цель подпись не покрывает."""
    def refuse(error: OSError) -> None:
        raise Broken(f"папка версии не читается: {error.filename}")

    rows = {}
    for base, folders, names in os.walk(folder, onerror=refuse):
        for name in folders + names:
            path = Path(base) / name
            rel = path.relative_to(folder).as_posix()
            if path.is_symlink():
                raise Broken(f"ссылка в папке версии: {rel}")
            if name in folders or release_links.is_stopper(path):
                continue
            if not path.is_file():
                raise Broken(f"не обычный файл в папке версии: {rel}")
            mode = "755" if path.stat().st_mode & 0o100 else "644"
            rows[rel] = (hashlib.sha256(path.read_bytes()).hexdigest(), mode)
    return rows


def _first_difference(declared: dict, actual: dict) -> str:
    for path in sorted(set(declared) | set(actual)):
        if path not in actual:
            return f"нет файла {path}"
        if path not in declared:
            return f"лишний файл {path}"
        if declared[path][0] != actual[path][0]:
            return f"изменён файл {path}"
        if declared[path][1] != actual[path][1]:
            return f"право исполнения не то: {path}"
    return ""


def _tag_names_itself(repo, tag: str) -> bool:
    """Имя ссылки подпись не покрывает: под новым именем прошёл бы прежний подписанный выпуск."""
    raw = release_signature._text(release_signature._git(repo, "cat-file", "tag", f"refs/tags/{tag}").stdout)
    return f"tag {tag}" in raw.split("\n\n", 1)[0].splitlines()


def verify_folder(repo, tag: str, commit: str, folder, signers_file) -> dict:
    """Сверка до переключения → {"accepted", "reason"}. Любой сбой — отказ: копия остаётся на прежней."""
    verdict = release_signature.verify_release(repo, tag, commit, signers_file)
    if not verdict["accepted"]:
        return {"accepted": False, "reason": verdict["reason"]}
    if not _tag_names_itself(repo, tag):
        return {"accepted": False, "reason": f"под именем {tag} подписан другой выпуск"}
    raw = shipped(repo, commit)
    if raw is None:
        return {"accepted": False, "reason": "выпуск не везёт описи папки"}
    # Подпись судила манифест тега; опись берётся ровно та, чей sha256 в нём назван.
    if hashlib.sha256(raw).hexdigest() != verdict["manifest"].get(INVENTORY):
        return {"accepted": False, "reason": "опись папки не та, что подписана"}
    try:
        declared = parse(release_signature._text(raw))
        declared[SUMS] = (hashlib.sha256(sums(declared)).hexdigest(), "644")
        wrong = _first_difference(declared, folder_rows(folder))
    except (Broken, OSError) as why:
        return {"accepted": False, "reason": str(why)}
    return {"accepted": not wrong, "reason": f"папка разошлась с описью: {wrong}" if wrong else ""}


def version_name(tag: str, commit: str) -> str:
    return tag or commit[:12]


def lay_verified(repo, tag: str, commit: str, draft) -> None:
    """Черновик папки версии из файлов выпуска, сверенный с подписанной описью; не сошёлся — Broken.
    Ключа в паспорте нет — тоже: переходного срока, как у прежней постановки, у папки версии нет."""
    signers = release_signature.signers_file()
    if not signers:
        raise Broken("ключ проверки не закреплён в паспорте")
    lay(repo, commit, draft)
    checked = verify_folder(repo, tag, commit, draft, signers)
    if not checked["accepted"]:
        raise Broken(f"папка выпуска {version_name(tag, commit)} не принята: {checked['reason']}")


def signature_refusal(folder) -> str:
    """Почему папку версии включать нельзя; пусто — она побайтно и с теми же правами из подписанного
    выпуска. Опись внутри папки перепишет тот же, кто правил файл, поэтому судит тег её имени в пакете."""
    import config
    repo, tag = config.katalog_paketa(), Path(folder).name
    try:
        commit = release_signature._git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}").stdout.decode()
        return verify_folder(repo, tag, commit.strip(), folder, release_signature.signers_file())["reason"]
    except (OSError, subprocess.SubprocessError) as why:
        return f"подпись не сверена: {why}"


def signed_rows(folder) -> dict | None:
    """Опись папки из подписанного выпуска её имени; None — подпись не сошлась. Выпуск целиком не читается: подпись
    называет sha256 описи, а опись — sha256 файла. Сторож команд спрашивает это на каждое сообщение в канал."""
    import config
    repo, tag, signers = config.katalog_paketa(), Path(folder).name, release_signature.signers_file()
    if not signers or not signers.is_absolute() or release_signature._signature_refusal(repo, tag, signers) \
            or not _tag_names_itself(repo, tag):
        return None
    raw = shipped(repo, f"refs/tags/{tag}^{{commit}}")
    if raw is None or hashlib.sha256(raw).hexdigest() != release_signature._tag_manifest(repo, tag).get(INVENTORY):
        return None
    return parse(release_signature._text(raw))


def is_signed_file(folder, path) -> bool:
    """Файл папки версии — побайтно из подписанного выпуска её имени."""
    row = (signed_rows(folder) or {}).get(Path(path).relative_to(folder).as_posix())
    return row is not None and hashlib.sha256(Path(path).read_bytes()).hexdigest() == row[0]


def standing_fault(folder) -> str:
    """Чем стоящая папка расходится с подписанным выпуском; пусто — ничем. Опись внутри папки перепишет тот же,
    кто правил файл, поэтому сверяется подписанная."""
    try:
        declared = signed_rows(folder)
        if declared is None:
            return "подпись выпуска не сошлась"
        found, listing = folder_rows(folder), (hashlib.sha256(sums(declared)).hexdigest(), "644")
        # Опись папки — последней: правщик переписал бы и её, а назвать надо сам файл.
        changed = found.pop(SUMS, None) != listing
        return _first_difference(declared, found) or (f"изменён файл {SUMS}" if changed else "")
    except (Broken, OSError, subprocess.SubprocessError) as why:
        return str(why)


def main(argv: list) -> int:
    command, rest = (argv[1:2] or [""])[0], argv[2:]
    try:
        if command == "--write" and len(rest) == 1:
            print(f"опись папки версии: файлов {write(rest[0])}")
            return 0
        if command == "--lay" and len(rest) == 3:
            print(f"папка версии: файлов {lay(*rest)}")
            return 0
        if command == "--check" and len(rest) == 2:
            reason = check_release(*rest)
        elif command == "--verify" and len(rest) in (4, 5):
            repo, tag, commit, folder = rest[:4]
            signers = rest[4] if len(rest) == 5 else release_signature.signers_file()
            reason = verify_folder(repo, tag, commit, folder, signers)["reason"]
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (Broken, OSError, subprocess.SubprocessError) as why:
        reason = str(why)
    print(f"отказ: {reason}" if reason else "сошлось")
    return 1 if reason else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
