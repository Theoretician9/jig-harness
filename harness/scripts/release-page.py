#!/usr/bin/env python3
"""Страницы Releases: у последних выпусков vX.Y.Z — своя у каждого, с «Что нового» этого выпуска.

Зовёт сценарий GitHub Actions публичной сборки (harness/config/release-page.yaml) на машине
GitHub, где есть git, gh и python3. Ставит только недостающие, от новейшей к старым; готовые не
читает и не меняет, поэтому повтор ничего не делает. «Последним» помечается новейший по номеру:
GitHub сам пометил бы тот, что создан последним. Старше последних <сколько> страниц не заводит:
о каждой новой GitHub пишет подписчикам, и пачка писем о давних выпусках им не нужна.

    release-page.py <клон публичного репозитория с тегами> <сколько последних>    # 0 — всё на месте, 1 — отказ

Репозиторий и ключ gh берёт из GH_REPO и GH_TOKEN.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import release_notes  # noqa: E402
import release_tags  # noqa: E402

NO_NOTES = "Записи простым языком у этого выпуска нет. Что изменилось — в файле CHANGELOG.md."
PAUSE_SEC = 1   # GitHub: не больше 80 созданий в минуту
CALL_SEC = 120
FAILURES = (subprocess.CalledProcessError, subprocess.TimeoutExpired)


def run(*args: str, text: str = "") -> str:
    return subprocess.run(args, input=text, stdout=subprocess.PIPE, text=True, check=True, timeout=CALL_SEC).stdout


def notes_of(clone: str, tag: str) -> str:
    # Файла в старом теге может не быть — это тот же случай, что и нет записи.
    shown = subprocess.run(["git", "-C", clone, "show", f"{tag}:{release_notes.ИМЯ_ФАЙЛА}"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=CALL_SEC)
    return release_notes.release_entry(shown.stdout, tag.removeprefix("v")) or NO_NOTES


def main(argv: list[str]) -> int:
    if len(argv) != 3 or not argv[2].isdecimal():
        print(__doc__, file=sys.stderr)
        return 2
    clone, newest = argv[1], int(argv[2])
    try:
        tags = release_tags.tags_newest_first(clone)
        ready = set(run("gh", "api", "--paginate", "repos/{owner}/{repo}/releases?per_page=100",
                        "--jq", ".[].tag_name").split())
    except FAILURES as failure:
        print(f"ОТКАЗ: перечень тегов или страниц не прочитан: {failure}", file=sys.stderr)
        return 1
    missing = [tag for tag in tags[:newest] if tag not in ready]
    refused = []
    for tag in missing:
        try:
            run("gh", "release", "create", tag, "--verify-tag", "--title", f"Выпуск {tag.removeprefix('v')}",
                "--notes-file", "-", f"--latest={str(tag == tags[0]).lower()}", text=notes_of(clone, tag))
            print(f"страница {tag} создана", flush=True)
        except FAILURES as failure:
            # Один негодный тег не держит остальные; его самого повторит следующий прогон.
            refused.append(tag)
            print(f"ОТКАЗ: страница {tag} не создана: {failure}", file=sys.stderr)
        time.sleep(PAUSE_SEC)
    print(f"тегов выпусков {len(tags)}, создано страниц {len(missing) - len(refused)}, отказов {len(refused)}")
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
