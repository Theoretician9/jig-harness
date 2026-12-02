#!/usr/bin/env python3
"""Журнал поезда выпусков ($LOG_DIR/release-train.jsonl): прошлый выпуск и прошлый зелёный срез.

Один судья на двоих: publish.sh (train_previous_release) и release-train.py спрашивают
«что было прошлым выпуском» здесь, а не каждый своим разбором — два разбора одного факта
разошлись бы (гейт check-one-judge).

CLI для publish.sh:
  train_journal.py previous <журнал> <проект> [<сборка> <удалённый> <ветка>]
    печатает «тег|sha проекта|sha пакета|связь»; код 1 — прошлого выпуска нет
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

JOURNAL = "release-train.jsonl"
RELEASED = "выпущен"
GREEN_GATES = "зелёные"
LINK_RECORD = "запись"
LINK_TIME = "связь по времени"
HEX40 = re.compile(r"^[0-9a-f]{40}$")


def rows(journal: Path) -> list[dict]:
    """Строки с конвертом и словарём data; строка без data (фаза 1, 17.11) читателем пропускается."""
    try:
        lines = journal.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("data"), dict):
            found.append(row)
    return found


def git(repo: Path | str, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def previous_release(journal: Path, project: Path | str, build: Path | str | None = None,
                     remote: str = "", branch: str = "") -> dict | None:
    """Прошлый выпуск: {тег, срез_проекта, срез_пакета, связь} или None.

    Есть сборка с тегом публичной ветки — это ТЕГ выпуска, а пару «проект, пакет» ищет запись
    «выпущен» с этим тегом; записи нет (выпуск словом, до поезда) — последний master проекта до
    времени тега. Сборки нет — последняя запись «выпущен» своего журнала."""
    released = [r["data"] for r in rows(journal)
                if r["data"].get("состояние") == RELEASED and r["data"].get("срез_проекта")]
    tag = git(build, "describe", "--tags", "--abbrev=0", f"{remote}/{branch}") if build else ""
    if not tag:
        last = released[-1] if released else None
        return None if last is None else {
            "тег": str(last.get("тег") or ""), "срез_проекта": last["срез_проекта"],
            "срез_пакета": str(last.get("срез_пакета") or ""), "связь": LINK_RECORD}
    by_tag = [d for d in released if d.get("тег") == tag]
    if by_tag:
        return {"тег": tag, "срез_проекта": by_tag[-1]["срез_проекта"],
                "срез_пакета": str(by_tag[-1].get("срез_пакета") or ""), "связь": LINK_RECORD}
    stamp = git(build, "log", "-1", "--format=%cI", tag)
    sha = git(project, "rev-list", "-1", f"--before={stamp}", "master") if stamp else ""
    return {"тег": tag, "срез_проекта": sha, "срез_пакета": "", "связь": LINK_TIME} if sha else None


def previous_green(journal: Path, project: Path | str, since: str, window: int) -> dict | None:
    """Последний зелёный срез поезда НОВЕЕ прошлого выпуска (since — его срез проекта).

    Берётся только из своего журнала со строк publish.sh: хэши очереди слияния скрыты, а её
    «зелёно» до фазы 4 значит лишь pre-commit-gate. Срез годен, если прошлый выпуск — его предок
    (иначе выпуск повёз бы назад) и до master проекта не дальше window коммитов."""
    for row in reversed(rows(journal)):
        data = row["data"]
        sha, pkg = str(data.get("срез_проекта") or ""), str(data.get("срез_пакета") or "")
        if (row.get("src") != "scripts/publish.sh" or data.get("ворота") != GREEN_GATES
                or not HEX40.match(sha) or not HEX40.match(pkg) or sha == since):
            continue
        ancestor = subprocess.run(["git", "-C", str(project), "merge-base", "--is-ancestor", since, sha],
                                  capture_output=True).returncode == 0
        behind = git(project, "rev-list", "--count", f"{sha}..master")
        if ancestor and behind.isdigit() and int(behind) <= window:
            return {"срез_проекта": sha, "срез_пакета": pkg}
    return None


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[1] != "previous":
        print(__doc__)
        return 2
    rest = argv[4:] + ["", "", ""]
    found = previous_release(Path(argv[2]), argv[3], rest[0] or None, rest[1], rest[2])
    if found is None:
        return 1
    print("|".join(found[k] for k in ("тег", "срез_проекта", "срез_пакета", "связь")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
