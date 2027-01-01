#!/usr/bin/env python3
"""Судья тега выпуска: единственное место, где publish.sh ставит и отправляет тег.

  release_tag.py <сборка> <remote> <ветка> <тег>
  release_tag.py --подписать <сборка> <тег>

Тег годен, только если VERSION на HEAD сборки равен номеру тега, а HEAD — предок ветки
удалённого (по ls-remote): тег на неотправленный коммит — версия, которой нет ни у кого.
Тег, уже стоящий на другом коммите (удалённый или местный), не двигается: у склонировавших
метка версии не должна врать. Force нет. Тег уже на HEAD у удалённого — код 0 без изменений.

Тег выпуска — подписанный (П10, lib/release_signature.py): ключ — RELEASE_SIGNING_KEY_FILE
паспорта, в теле тега запись «Что нового» этого выпуска и манифест sha256. Ключа нет или подпись не вышла — отказ; местный тег
без годной подписи не отправляется. --подписать ставит подписанный тег на HEAD и ничего не
отправляет: publish.sh зовёт его ДО отправки ветки, чтобы без подписи не ушло ничего.
Код 0 — помечен, 1 — отказ строкой «ОТКАЗ: …».

Необязательные окружение: RELEASE_TAG_MESSAGE (заголовок тега), PUBLIC_COMMIT_NAME/PUBLIC_COMMIT_EMAIL,
HARNESS_INSTALL_CONF (паспорт с ключом подписи).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_inventory  # noqa: E402
import release_notes  # noqa: E402
import release_signature  # noqa: E402


SHIPPED_KEY = "harness/config/release-signers"


class Refusal(Exception):
    pass


def git(build: str, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(["git", "-C", build, *args], capture_output=True, text=True)
    if check and done.returncode != 0:
        raise Refusal(f"git {args[0]}: {(done.stderr or done.stdout).strip()}")
    return done


def remote_state(build: str, remote: str, branch: str, tag: str) -> tuple[str, str]:
    """(вершина ветки удалённого, коммит тега у удалённого) по ls-remote; нет — пусто."""
    out = git(build, "ls-remote", remote, f"refs/heads/{branch}", f"refs/tags/{tag}",
              f"refs/tags/{tag}^{{}}").stdout
    refs = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        refs[ref] = sha
    tag_commit = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}", "")
    return refs.get(f"refs/heads/{branch}", ""), tag_commit


def local_tag_commit(build: str, tag: str) -> str:
    done = git(build, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}", check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def make_tag(build: str, tag: str, head: str) -> None:
    """Единственная точка создания тега: подписанный тег с манифестом sha256."""
    # Автор тега — committer ident git: имя публичных коммитов, если задано.
    for var, ident in (("PUBLIC_COMMIT_NAME", "GIT_COMMITTER_NAME"), ("PUBLIC_COMMIT_EMAIL", "GIT_COMMITTER_EMAIL")):
        if os.environ.get(var):
            os.environ[ident] = os.environ[var]
    # Из коммита, а не с диска: замки чистоты судили то, что в нём.
    text = git(build, "show", f"{head}:{release_notes.ИМЯ_ФАЙЛА}", check=False).stdout
    notes = release_notes.release_entry(text, tag.removeprefix("v"))
    done, words = release_signature.sign(build, tag, head, os.environ.get("RELEASE_TAG_MESSAGE", ""), notes)
    if not done:
        raise Refusal(words)
    print(words)


def release_head(build: str, tag: str) -> str:
    """HEAD сборки, если VERSION на нём отвечает номеру тега."""
    head = git(build, "rev-parse", "HEAD").stdout.strip()
    version = git(build, "show", "HEAD:VERSION", check=False).stdout.strip()
    if not version or tag != f"v{version}":
        raise Refusal(f"VERSION на HEAD «{version}» не отвечает тегу {tag}")
    return head


def signed_on_head(build: str, tag: str) -> str:
    """Местный тег на HEAD с годной подписью: нет — ставится, есть без подписи — отказ."""
    head = release_head(build, tag)
    stale = release_inventory.check_release(build, head)
    if stale:
        raise Refusal(f"{stale} — копии отвергли бы папку версии, не отправляю")
    local = local_tag_commit(build, tag)
    if local and local != head:
        raise Refusal(f"местный тег {tag} стоит на другом коммите — не двигаю")
    if not local:
        make_tag(build, tag, head)
    else:
        verdict = release_signature.verify_own(build, tag, head)
        if not verdict["accepted"]:
            raise Refusal(f"местный тег {tag} не подписан ключом паспорта ({verdict['reason']}) — не отправляю")
    require_shipped_key(build, tag, head)
    return head


def require_shipped_key(build: str, tag: str, head: str) -> None:
    """Ключ, который выпуск везёт копиям, обязан открывать сам этот выпуск: закрепив иной,
    копия отвергла бы все следующие."""
    shipped = git(build, "show", f"{head}:{SHIPPED_KEY}", check=False)
    if shipped.returncode != 0:
        return
    with tempfile.NamedTemporaryFile("w", prefix="release-signers-") as signers:
        signers.write(shipped.stdout)
        signers.flush()
        verdict = release_signature.verify_release(build, tag, head, signers.name)
    if not verdict["accepted"]:
        raise Refusal(f"{SHIPPED_KEY} не открывает тег {tag} ({verdict['reason']}) — не отправляю")


def judge(build: str, remote: str, branch: str, tag: str) -> str:
    head = release_head(build, tag)
    branch_sha, remote_tag = remote_state(build, remote, branch, tag)
    if not branch_sha:
        raise Refusal(f"ветки {branch} у удалённого {remote} нет — тегу не на что встать")
    if git(build, "cat-file", "-e", f"{branch_sha}^{{commit}}", check=False).returncode != 0:
        git(build, "fetch", "--quiet", remote, branch)
    if git(build, "merge-base", "--is-ancestor", head, branch_sha, check=False).returncode != 0:
        raise Refusal(f"HEAD сборки не предок {remote}/{branch}: тег встал бы на неотправленный коммит")
    if remote_tag:
        if remote_tag != head:
            raise Refusal(f"тег {tag} у удалённого уже на другом коммите — не двигаю")
        print(f"тег {tag} уже стоит")
        return head
    signed_on_head(build, tag)
    pushed = git(build, "push", "--quiet", remote, f"refs/tags/{tag}", check=False)
    if pushed.returncode != 0:
        raise Refusal(f"тег {tag} не отправлен: {(pushed.stderr or pushed.stdout).strip()}")
    return head


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 3 and argv[0] == "--подписать":
            signed_on_head(*argv[1:])
        elif len(argv) == 4:
            judge(*argv)
        else:
            print("ОТКАЗ: нужно <сборка> <remote> <ветка> <тег> или --подписать <сборка> <тег>")
            return 1
    except Refusal as why:
        print(f"ОТКАЗ: {why}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
