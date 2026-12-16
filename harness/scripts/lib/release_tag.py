#!/usr/bin/env python3
"""Судья тега выпуска: единственное место, где publish.sh ставит и отправляет тег.

  release_tag.py <сборка> <remote> <ветка> <тег>

Тег годен, только если VERSION на HEAD сборки равен номеру тега, а HEAD — предок ветки
удалённого (по ls-remote): тег на неотправленный коммит — версия, которой нет ни у кого.
Тег, уже стоящий на другом коммите (удалённый или местный), не двигается: у склонировавших
метка версии не должна врать. Force нет. Тег уже на HEAD — код 0 без изменений.
Код 0 — помечен, 1 — отказ строкой «ОТКАЗ: …».

Необязательные окружение: RELEASE_TAG_MESSAGE (текст тега), PUBLIC_COMMIT_NAME/PUBLIC_COMMIT_EMAIL.
"""
from __future__ import annotations

import os
import subprocess
import sys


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


def make_tag(build: str, tag: str) -> None:
    """Единственная точка создания тега: подпись, если появится, встаёт сюда."""
    ident = []
    if os.environ.get("PUBLIC_COMMIT_NAME"):
        ident += ["-c", f"user.name={os.environ['PUBLIC_COMMIT_NAME']}"]
    if os.environ.get("PUBLIC_COMMIT_EMAIL"):
        ident += ["-c", f"user.email={os.environ['PUBLIC_COMMIT_EMAIL']}"]
    git(build, *ident, "tag", "-a", tag, "-m", os.environ.get("RELEASE_TAG_MESSAGE") or f"релиз {tag}")


def judge(build: str, remote: str, branch: str, tag: str) -> str:
    head = git(build, "rev-parse", "HEAD").stdout.strip()
    version = git(build, "show", "HEAD:VERSION", check=False).stdout.strip()
    if not version or tag != f"v{version}":
        raise Refusal(f"VERSION на HEAD «{version}» не отвечает тегу {tag}")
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
    local = local_tag_commit(build, tag)
    if local and local != head:
        raise Refusal(f"местный тег {tag} стоит на другом коммите — не двигаю")
    if not local:
        make_tag(build, tag)
    pushed = git(build, "push", "--quiet", remote, f"refs/tags/{tag}", check=False)
    if pushed.returncode != 0:
        raise Refusal(f"тег {tag} не отправлен: {(pushed.stderr or pushed.stdout).strip()}")
    return head


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("ОТКАЗ: нужно <сборка> <remote> <ветка> <тег>")
        return 1
    try:
        judge(*argv)
    except Refusal as why:
        print(f"ОТКАЗ: {why}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
