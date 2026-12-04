#!/usr/bin/env python3
"""Журнал поезда выпусков ($LOG_DIR/release-train.jsonl): прошлый выпуск и прошлый зелёный срез.

Один судья на двоих: publish.sh (train_previous_release) и release-train.py спрашивают
«что было прошлым выпуском» здесь, а не каждый своим разбором — два разбора одного факта
разошлись бы (гейт check-one-judge).

CLI для publish.sh:
  train_journal.py previous <журнал> <проект> [<сборка> <удалённый> <ветка>]
    печатает «тег|sha проекта|sha пакета|связь»; код 1 — прошлого выпуска нет
  train_journal.py reuse <журнал> <корень среза> <прошлый> <срез> <часы> <имена через |>
    печатает «<sha прошлого среза> <зачтённые через |>»; зачесть нечего — пустой вывод
"""
from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

JOURNAL = "release-train.jsonl"
TRAIN_SRC = "scripts/release-train.py"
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


def arrival(journal: Path) -> datetime | None:
    """Прибытие прошлого поезда — конец его последнего хода (train.day поезда, любой исход).

    Судят двое: поезд (ждать ли очередь слияния) и допуск («Стоп» — от прибытия). Конец —
    поле «конец»; строки до него несут только «на», начало хода."""
    ends = []
    for row in rows(journal):
        if row.get("src") == TRAIN_SRC and row.get("event") == "train.day":
            try:
                ends.append(datetime.fromisoformat(row["data"].get("конец") or row["data"]["на"]))
            except (KeyError, TypeError, ValueError):
                continue
    return max(ends, default=None)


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


PUBLISHER = "scripts/publish.sh"
TRAIN_YAML = "harness/config/release-train.yaml"


def row_age_ok(row: dict, hours: float) -> bool:
    try:
        stamp = datetime.fromisoformat(str(row.get("ts")).replace("Z", "+00:00"))
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - stamp <= timedelta(hours=hours)


def selection_inputs(project: Path | str, ref: str) -> list[str]:
    """Шаблоны `выбор_входы:` release-train.yaml в ref; пусто — ключа нет или файл не разобран."""
    raw = git(project, "show", f"{ref}:{TRAIN_YAML}")
    try:
        listed = (yaml.safe_load(raw) or {}).get("выбор_входы") if raw else None
    except (yaml.YAMLError, AttributeError):
        return []
    return [str(p) for p in listed] if isinstance(listed, list) else []


def rules_moved(project: Path | str, past: str, cut: str) -> bool:
    """Сдвиг past..cut задел сами правила выбора (как rules_moved в merge-queue.py): зачёта нет."""
    shift = git(project, "diff", "--name-only", past, cut).splitlines()
    groups = [selection_inputs(project, ref) for ref in (past, cut)]
    if not shift or not all(groups):
        return True
    return any(fnmatch.fnmatchcase(path, pattern) for path in shift for group in groups for pattern in group)


def affected(root: Path, past: str, cut: str) -> set[str] | None:
    """Имена, которые выбор поезда берёт по сдвигу past..cut; None — выбор не получен."""
    done = subprocess.run(["python3", "-I", str(root / "scripts/select-checks.py"), "--корень", str(root),
                           "--поезд", "--имена", "--диапазон", f"{past}..{cut}"],
                          capture_output=True, text=True)
    return set(filter(None, done.stdout.strip().split("|"))) if done.returncode == 0 else None


def gate_verdicts(log: Path) -> tuple[set[str], set[str]]:
    """(зелёные, красные) строки верхнего уровня журнала ворот."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set(), set()
    green = set(re.findall(r"^  ок · (.+?) — ", text, re.M))
    red = set(re.findall(r"^  ПЛОХО · (.+?) \(код \d+\)", text, re.M))
    return green, red


def reuse(journal: Path, root: Path, past: str, cut: str, hours: float,
          names: list[str]) -> tuple[str, list[str]] | None:
    """Зелёное прошлых ходов того же прошлого выпуска, не задетое сдвигом: судится прошлым итогом.

    Каждое имя ищется по ВСЕМ ходам в пределах срока, от новых к старым: повтор гонит лишь
    красные, и журнал его хода уже не несёт прежних зелёных — цепочка повторов иначе стала бы
    полным прогоном. Имя, замеченное (зелёным или красным) в более новом ходе, из старого не берётся."""
    credited: dict[str, str] = {}
    open_names = list(names)
    for row in reversed(rows(journal)):
        data = row["data"]
        gates = Path(str(data.get("журнал_ворот") or ""))
        before = str(data.get("срез_проекта") or "")
        if (row.get("src") != PUBLISHER or data.get("прошлый_sha_проекта") != past or not open_names
                or not row_age_ok(row, hours) or not HEX40.match(before)
                or not fnmatch.fnmatchcase(gates.name, "release-train-gates-*.log")
                or gates.parent.resolve() != journal.parent.resolve()
                or rules_moved(root, before, cut)):
            continue
        touched = affected(root, before, cut)
        if touched is None:
            continue
        green, red = gate_verdicts(gates)
        for name in list(open_names):
            if name in green and name not in touched:
                credited[name] = before
            if name in green | red:
                open_names.remove(name)
    if not credited:
        return None
    return next(iter(credited.values())), [n for n in names if n in credited]


def main(argv: list[str]) -> int:
    if len(argv) == 8 and argv[1] == "reuse":
        found = reuse(Path(argv[2]), Path(argv[3]), argv[4], argv[5], float(argv[6]),
                      [n for n in argv[7].split("|") if n])
        if found:
            print(found[0], "|".join(found[1]))
        return 0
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
