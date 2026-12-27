#!/usr/bin/env python3
"""Подписанный выпуск (П10): машина харнеса подписывает тег, копия проверяет его.

Спека: П10 разбора docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md. Тело тега несёт манифест sha256
по блобам коммита, поэтому подпись тега покрывает и файлы. Ключ проверки берётся ТОЛЬКО
из паспорта машины (RELEASE_SIGNERS_FILE): всё, что лежит в самом пакете, подделывает
тот, кто подделал пакет.

    release_signature.py --sign   <репозиторий> <тег> <коммит>
    release_signature.py --verify <репозиторий> <тег> <коммит> [<файл ключа вместо паспорта>]
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PRINCIPAL = "harness-release"
MANIFEST_HEADER = "манифест-sha256:"
SIGNATURE_MARK = "-----BEGIN SSH SIGNATURE-----"
ARMOR_MARK = "-----BEGIN "
KEY_MASK = "<ключ подписи>"
GIT_TIMEOUT = 120


def _git(repo, *args, stdin: bytes | None = None, extra: tuple = ()) -> subprocess.CompletedProcess:
    # Без tty: ключ с паролем без агента должен отказать, а не висеть на запросе пароля.
    # Обрыв по времени — обычный отказ без текста команды: в ней бывает путь ключа (И-3).
    try:
        return subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=false", *extra, *args],
                              input=stdin if stdin is not None else b"", capture_output=True,
                              timeout=GIT_TIMEOUT, start_new_session=True)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(["git"], 124, b"", "git не ответил за отведённое время".encode())


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="surrogateescape")


def _commit_blobs(repo, commit: str) -> dict:
    """{путь: sha256} по блобам коммита; содержимое берётся из git, а не с диска."""
    tree = _git(repo, "ls-tree", "-r", "-z", commit)
    if tree.returncode != 0:
        raise RuntimeError(f"коммит {commit[:12]} не читается")
    entries = []
    for entry in filter(None, tree.stdout.split(b"\0")):
        meta, path = entry.split(b"\t", 1)
        _mode, kind, sha = meta.split()
        if kind == b"blob":
            entries.append((path, sha))
    batch = _git(repo, "cat-file", "--batch", stdin=b"".join(sha + b"\n" for _, sha in entries))
    if batch.returncode != 0:
        raise RuntimeError("блобы коммита не читаются")
    out, pos, result = batch.stdout, 0, {}
    for path, _ in entries:
        end = out.index(b"\n", pos)
        size = int(out[pos:end].split()[2])
        result[_text(path)] = hashlib.sha256(out[end + 1:end + 1 + size]).hexdigest()
        pos = end + 1 + size + 1
    return result


def build_manifest(repo, commit: str) -> str:
    blobs = _commit_blobs(repo, commit)
    order = sorted(blobs, key=lambda p: p.encode("utf-8", "surrogateescape"))
    return "".join(f"{blobs[p]}  {p}\n" for p in order)


def _passport() -> dict:
    """Паспорта нет — пустой словарь; есть, но не читается — OSError наверх: это не
    «ключа нет», и переходный режим без ключа из такого паспорта начинаться не должен."""
    # Импорт здесь: root-копия (root-act.py) судит подпись без паспорта и без кода проекта.
    import config as конф
    путь = Path(конф.путь_install_conf())
    if not путь.exists():
        return {}
    return конф.из_текста(путь.read_text(encoding="utf-8", errors="replace"))


def signers_file() -> Path | None:
    """Файл разрешённых подписантов — только из паспорта машины, запасного пути нет."""
    значение = _passport().get("RELEASE_SIGNERS_FILE") or ""
    return Path(значение) if значение else None


def _refuse(reason: str) -> dict:
    return {"accepted": False, "reason": reason, "manifest": {}}


def _tag_manifest(repo, tag: str) -> dict:
    raw = _text(_git(repo, "cat-file", "tag", f"refs/tags/{tag}").stdout)
    message = raw.split("\n\n", 1)[1] if "\n\n" in raw else ""
    message = message.split(SIGNATURE_MARK, 1)[0]
    if MANIFEST_HEADER not in message:
        return {}
    lines = message.split(MANIFEST_HEADER + "\n", 1)[1].splitlines()
    return {path: sha for sha, path in (line.split("  ", 1) for line in lines if "  " in line)}


def _signature_refusal(repo, tag: str, signers: Path) -> str | None:
    ref = f"refs/tags/{tag}"
    if _text(_git(repo, "cat-file", "-t", ref).stdout).strip() != "tag":
        return "нет подписи: тег не аннотированный"
    if SIGNATURE_MARK not in _text(_git(repo, "cat-file", "tag", ref).stdout):
        return "нет подписи"
    # Ключи -c старше .git/config пакета: подставленный там файл подписантов не читается.
    check = _git(repo, "verify-tag", "--raw", ref, extra=(
        "-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={signers}",
        "-c", "gpg.ssh.program=ssh-keygen",
        "-c", "gpg.openpgp.program=false", "-c", "gpg.x509.program=false"))
    return None if check.returncode == 0 else "подпись не сошлась"


def verify_release(repo, tag: str, commit: str, signers_file) -> dict:
    """Первый провал — отказ без манифеста: освобождения от суда файлов нет."""
    if not signers_file:
        return _refuse("ключ проверки не закреплён в паспорте")
    if not Path(signers_file).is_absolute():
        return _refuse("путь файла подписантов в паспорте не абсолютный")
    if not Path(signers_file).is_file():
        return _refuse(f"нет файла ключа, который называет паспорт: {signers_file}")
    # ssh-keygen на нечитаемом файле отвечает так же, как на чужой подписи.
    if not os.access(signers_file, os.R_OK):
        return _refuse(f"файл ключа не читается: {signers_file}")
    if not tag or _git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}").returncode != 0:
        return _refuse("нет тега")
    refusal = _signature_refusal(repo, tag, Path(signers_file))
    if refusal:
        return _refuse(refusal)
    tagged = _text(_git(repo, "rev-parse", f"refs/tags/{tag}^{{commit}}").stdout).strip()
    if tagged != commit:
        return _refuse("тег не на ставимом коммите")
    try:
        actual = _commit_blobs(repo, commit)
    except RuntimeError as беда:
        return _refuse(str(беда))
    declared = _tag_manifest(repo, tag)
    for path in sorted(set(actual) | set(declared)):
        if actual.get(path) != declared.get(path):
            return _refuse(f"файл не совпал с манифестом: {path}")
    return {"accepted": True, "reason": "", "manifest": actual}


def _signing_key() -> Path | None:
    name = _passport().get("RELEASE_SIGNING_KEY_FILE") or ""
    if not name:
        return None
    path = Path(name)
    if not path.is_absolute():
        import config as конф
        path = Path(конф.конфиг()["SECRETS_DIR"]) / name
    return path if path.is_file() else None


def _masked(text: str, key: Path) -> str:
    """Текст git без пути ключа (И-3): строка, где остался хвост пути, выпадает целиком."""
    text = text.replace(str(key), KEY_MASK)
    return "\n".join(line for line in text.splitlines()
                     if key.name not in line and str(key.parent) not in line)


def _self_verify(repo, tag: str, commit: str, key: Path) -> dict:
    """git 2.43 при плохом ключе или пароле без агента выходит с 0 и оставляет НЕподписанный
    тег: коду выхода не верим, свой тег проверяем публичной частью того же ключа."""
    try:
        pub = subprocess.run(["ssh-keygen", "-y", "-f", str(key)], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT, start_new_session=True)
    except subprocess.TimeoutExpired:
        return _refuse("ключ подписи не читается: ssh-keygen не ответил за отведённое время")
    if pub.returncode != 0 or not pub.stdout.split():
        return _refuse("ключ подписи не читается")
    with tempfile.TemporaryDirectory(prefix="release-signers-") as tmp:
        signers = Path(tmp) / "signers"
        signers.write_text(f'{PRINCIPAL} namespaces="git" {" ".join(pub.stdout.split()[:2])}\n')
        return verify_release(repo, tag, commit, signers)


NO_KEY = "ключ подписи выпуска не найден (RELEASE_SIGNING_KEY_FILE в паспорте)"


def verify_own(repo, tag: str, commit: str) -> dict:
    """Уже стоящий тег проверяется публичной частью ключа паспорта — тот, что отправится."""
    key = _signing_key()
    return _refuse(NO_KEY) if key is None else _self_verify(repo, tag, commit, key)


def _notes_refusal(notes: str) -> str | None:
    """Почему этот текст нельзя поставить перед описью; None — можно. Копии всех версий берут
    опись после ПЕРВОГО заголовка и режут тело по метке подписи: своя строка в заметках их обманет."""
    if not notes:
        return "записи этого выпуска нет"
    if MANIFEST_HEADER in notes:
        return "в тексте строка описи"
    if ARMOR_MARK in notes:
        return "в тексте метка подписи"
    return None


def sign(repo, tag: str, commit: str, title: str = "", notes: str = "") -> tuple[bool, str]:
    """notes — «Что нового» для страницы тега; не годится — тег без него, причина в ответе."""
    key = _signing_key()
    if key is None:
        return False, NO_KEY
    if _git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}").returncode == 0:
        return False, f"тег {tag} уже есть"
    left_out = _notes_refusal(notes)
    human = "" if left_out else f"{notes}\n\n"
    body = f"{title or 'релиз ' + tag}\n\n{human}{MANIFEST_HEADER}\n{build_manifest(repo, commit)}"
    # verbatim: иначе git выбросит из заметок строки с «#», а это их заголовки.
    made = _git(repo, "tag", "-s", "--cleanup=verbatim", tag, commit, "-F", "-", stdin=body.encode(), extra=(
        "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}"))
    detail = _masked(_text(made.stderr + made.stdout), key)
    if made.returncode != 0:
        return False, f"тег не подписан: {detail}".strip()
    verdict = _self_verify(repo, tag, commit, key)
    if not verdict["accepted"]:
        _git(repo, "tag", "-d", tag)
        return False, f"тег не подписан, снят: {verdict['reason']} {detail}".strip()
    return True, f"тег {tag} подписан" + (f", без «Что нового»: {left_out}" if left_out else "")


def main(argv: list) -> int:
    if len(argv) != 5 and not (len(argv) == 6 and argv[1] == "--verify") or argv[1] not in ("--sign", "--verify"):
        print(__doc__, file=sys.stderr)
        return 2
    repo, tag, commit = argv[2:5]
    if argv[1] == "--sign":
        done, words = sign(repo, tag, commit)
        print(words, file=sys.stdout if done else sys.stderr)
        return 0 if done else 1
    verdict = verify_release(repo, tag, commit, argv[5] if len(argv) == 6 else signers_file())
    print("принят" if verdict["accepted"] else f"отказ: {verdict['reason']}")
    return 0 if verdict["accepted"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
