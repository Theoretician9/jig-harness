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

CLI для publish.sh (поезд берёт итог постоянного прогона, спека §5.3):
  train_journal.py master-gates <файл строк> <проект> <пакет> <release-train.yaml> <прошлый sha> <судья> [<довод пакета>]
    печатает «sha проекта|sha пакета|ts|выбрано|в карантине через ;» годной строки; годной нет — пусто
  train_journal.py judge-id <каталог скриптов>   отпечаток судьи: sha256 judge-slice.sh и publish.sh рядом

CLI для harness/demons/master-gates.sh (постоянный прогон master, журнал постоянный-прогон.jsonl):
  train_journal.py cpu-today <журнал>              процессорных секунд судьи за сутки
  train_journal.py judged-from <журнал> <проект> <прошлый sha> <S>
    с чего судить прирост: sha последней судимой строки того же прошлого выпуска (если он предок S)
  train_journal.py last-refusal <журнал> <S>       код 0, если последняя строка — отказ на этом S
  train_journal.py refusal-row <журнал> <S> <причина>   строка отказа (бюджет): судья не звался
  train_journal.py master-row <журнал> <корень> <тег> <прошлый sha> <S0> <S> <пакет> <код> <журнал судьи>
                              <файл судьи> <стена с> <цпу с>   дописывает строку, печатает «покрыто …»
"""
from __future__ import annotations

import fnmatch
import hashlib
import importlib.util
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


def arrival(journal: Path, gated: bool = False) -> datetime | None:
    """Прибытие прошлого поезда — конец его последнего хода (train.day поезда, любой исход).

    Судят двое: поезд (ждать ли очередь слияния) и допуск («Стоп» — от прибытия). Конец —
    поле «конец»; строки до него несут только «на», начало хода. gated — только ходы, дошедшие
    до вердикта ворот (состояние не None): очередь ждут от выпуска, а отказ до ворот (чек-лист,
    «Стоп») заново заводил бы час ожидания при лежащей починке. Допуску нужен любой ход:
    отказ «Стопом» гасит «Стоп» и слово перезапуска."""
    ends = []
    for row in rows(journal):
        if gated and row["data"].get("состояние") is None:
            continue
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
# Вердикты `ворота`, после которых журнал ворот несёт итог выбора (judge-slice.sh, publish.sh):
# пусто — ход оборван до суда, «не дошли»/«красное ядро»/«отказ» — выбор не судился.
SELECTION_JUDGED = (GREEN_GATES, "красный выбор", "красное живое")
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
    """Сдвиг past..cut задел сами правила выбора (как rules_moved в merge-queue.py): зачёта нет.

    Пустой сдвиг — повтор на том же срезе — правил не задел. Сдвиг, который git не построил,
    отсекает affected(): выбор по тому же диапазону не получен."""
    shift = git(project, "diff", "--name-only", past, cut).splitlines()
    groups = [selection_inputs(project, ref) for ref in (past, cut)]
    if not all(groups):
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
    полным прогоном. Имя, замеченное (зелёным или красным) в более новом ходе, из старого не берётся.
    Ход без вердикта выбора (оборван, не дошёл) не судит: его «ПЛОХО (код 2)» — обрыв, не красное."""
    credited: dict[str, str] = {}
    open_names = list(names)
    for row in reversed(rows(journal)):
        data = row["data"]
        gates = Path(str(data.get("журнал_ворот") or ""))
        before = str(data.get("срез_проекта") or "")
        if (row.get("src") != PUBLISHER or data.get("ворота") not in SELECTION_JUDGED
                or data.get("прошлый_sha_проекта") != past or not open_names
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


MASTER_JUDGE_DONE = (0, 1)     # код судьи с итогом; 2 — судья не дошёл, срез не судим


def plain_rows(journal: Path) -> list[dict]:
    """Строки журнала постоянного прогона — плоские, без конверта поезда."""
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
        if isinstance(row, dict):
            found.append(row)
    return found


def cpu_today(journal: Path) -> float:
    """Процессорные секунды судьи за последние 24 ч: сумма `секунды.цпу` строк."""
    total = 0.0
    for row in plain_rows(journal):
        cpu = (row.get("секунды") or {}).get("цпу")
        if isinstance(cpu, (int, float)) and row_age_ok(row, 24):
            total += cpu
    return total


def judged_from(journal: Path, project: Path | str, prev: str, cut: str) -> str:
    """Начало прироста: sha последней судимой строки с тем же прошлым выпуском, иначе прошлый выпуск.

    Строка без итога (код 2) срез не судит; не предок cut (master переписан) — тоже не точка отсчёта."""
    for row in reversed(plain_rows(journal)):
        sha = str(row.get("sha_проекта") or "")
        if row.get("прошлый_sha_проекта") != prev or row.get("код") not in MASTER_JUDGE_DONE \
                or not HEX40.match(sha):
            continue
        if subprocess.run(["git", "-C", str(project), "merge-base", "--is-ancestor", sha, cut],
                          capture_output=True).returncode == 0:
            return sha
    return prev


def last_is_refusal(journal: Path, cut: str) -> bool:
    found = plain_rows(journal)
    return bool(found) and bool(found[-1].get("отказ")) and found[-1].get("sha_проекта") == cut


def verdicts(text: str) -> dict[str, list[str]]:
    """Вердикты журнала судьи: зелёные, красные и карантин («карантин · имя — красный, …»)."""
    return {
        "зелёные": re.findall(r"^  ок · (.+?) — ", text, re.M),
        "красные": re.findall(r"^  ПЛОХО · (.+?) \(код \d+\)", text, re.M),
        "в_карантине": re.findall(r"^  карантин · (.+?) — красный", text, re.M),
    }


def covered(history: list[dict], root: Path, prev: str, cut: str,
            now: dict[str, list[str]]) -> tuple[list[str] | None, bool]:
    """(выбор поезда «прошлый выпуск..cut», покрыт ли он): имя покрыто, если его последний вердикт
    в этом выпуске зелёный и сдвиг от того среза до cut его не задел — иначе нужен пересуд.

    Выбор даёт affected() — тот же select-checks, что у поезда; второй копии нет."""
    selected = affected(root, prev, cut)
    if selected is None:
        return None, False
    names = sorted(selected)
    seen = [r for r in history if r.get("прошлый_sha_проекта") == prev and r.get("код") in MASTER_JUDGE_DONE
            and HEX40.match(str(r.get("sha_проекта") or ""))]
    seen.append({"sha_проекта": cut, "зелёные": now["зелёные"], "красные": now["красные"]})
    touched: dict[str, set[str] | None] = {}
    for name in names:
        newest = next((r for r in reversed(seen)
                       if name in (r.get("зелёные") or []) + (r.get("красные") or [])), None)
        if newest is None or name not in newest.get("зелёные", []):
            return names, False
        at = newest["sha_проекта"]
        if at not in touched:
            touched[at] = set() if at == cut else affected(root, at, cut)
        if touched[at] is None or name in touched[at]:
            return names, False
    return names, True


def refusal_row(journal: Path, cut: str, why: str) -> None:
    """Строка отказа: судья не звался (бюджет), на срезе cut."""
    row = {"ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), "отказ": why,
           "sha_проекта": cut, "секунды": {"цпу": 0}}
    with journal.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def judge_id(scripts_dir: Path) -> str:
    """Отпечаток судьи: байты judge-slice.sh, за ними publish.sh из одного каталога.

    Строка постоянного прогона годна поезду только при том же отпечатке: иная версия судьи или
    самого поезда судила бы иначе. Демон пишет его в строку, поезд сверяет — формула одна."""
    digest = hashlib.sha256()
    for name in ("judge-slice.sh", "publish.sh"):
        try:
            digest.update((scripts_dir / name).read_bytes())
        except OSError:
            pass
    return digest.hexdigest()


def quarantine_covers(project: Path, names: list[str]) -> bool:
    """Каждое имя прикрыто годной записью карантина живого проекта СЕЙЧАС (судит gates-quarantine.py)."""
    if not names:
        return True
    path = Path(__file__).resolve().parent.parent / "gates-quarantine.py"
    spec = importlib.util.spec_from_file_location("gates_quarantine", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    entries = module.load_entries(project / "harness/config/gates-quarantine.yaml")
    try:
        devmap = yaml.safe_load((project / "dev-map.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return False
    card_ids = module.cards.task_ids(devmap)
    gates = [e.get("гейт") for e in entries]
    today = datetime.now().date()
    live = {e.get("гейт") for e in entries if not module.defect(e, today, card_ids, gates)}
    return all(name in live for name in names)


def is_ancestor(repo: Path | str, old: str, new: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", old, new],
                          capture_output=True).returncode == 0


def master_row_fits(row: dict, project: Path, package: Path, past: str, judge: str, hours: float,
                    window: int, wanted_package: str) -> bool:
    """Условия спеки §5.3: итог зелёный, о том же выпуске и судье, свежий, близкий и прикрытый."""
    sha, pkg = str(row.get("sha_проекта") or ""), str(row.get("sha_пакета") or "")
    if (row.get("отказ") or row.get("код") != 0 or row.get("красных") != 0 or row.get("покрыто") is not True
            or row.get("прошлый_sha_проекта") != past or row.get("судья") != judge
            or not HEX40.match(sha) or not HEX40.match(pkg) or sha == past or not row_age_ok(row, hours)):
        return False
    if wanted_package and pkg != wanted_package:
        return False
    behind = git(project, "rev-list", "--count", f"{sha}..master")
    if not (is_ancestor(project, sha, "master") and behind.isdigit() and int(behind) <= window
            and is_ancestor(package, pkg, "HEAD")):
        return False
    return quarantine_covers(project, [str(n) for n in row.get("в_карантине") or []])


def take_master_row(journal: Path, project: Path, package: Path, train_yaml: Path, past: str,
                    judge: str, wanted_package: str = "") -> dict | None:
    """Последняя годная строка постоянного прогона для поезда или None. Битые строки и отказы пропускаются."""
    try:
        agree = yaml.safe_load(train_yaml.read_text(encoding="utf-8")) or {}
        hours, window = float(agree["согласие"]["срок_среза_ч"]), int(agree["окно_срезов"])
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return None
    for row in reversed(plain_rows(journal)):
        if master_row_fits(row, project, package, past, judge, hours, window, wanted_package):
            return row
    return None


def master_gates_row(journal: Path, root: Path, release: dict, start: str, cut: str, package: str,
                     code: int, judge_log: Path, judge_file: Path, wall: float, cpu: float) -> dict:
    """Строка постоянного прогона (спека §5.2); дописывает её в журнал и возвращает."""
    text = judge_log.read_text(encoding="utf-8", errors="replace") if judge_log.is_file() else ""
    seen = verdicts(text)
    names, whole = covered(plain_rows(journal), root, release["срез_проекта"], cut, seen) \
        if code in MASTER_JUDGE_DONE else (None, False)
    row = {"ts": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), "отказ": None,
           "sha_проекта": cut, "sha_пакета": package, "прошлый_выпуск": release["тег"],
           "прошлый_sha_проекта": release["срез_проекта"], "судимый_с": start, "код": code,
           "красных": len(seen["красные"]), **seen, "выбрано": None if names is None else len(names),
           "судья": judge_id(judge_file.parent), "покрыто": whole, "секунды": {"стена": round(wall), "цпу": round(cpu, 1)},
           "место": "обычное"}
    with journal.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "judge-id" and len(argv) == 3:
        print(judge_id(Path(argv[2])))
        return 0
    if cmd == "master-gates" and len(argv) in (8, 9):
        row = take_master_row(Path(argv[2]), Path(argv[3]), Path(argv[4]), Path(argv[5]), argv[6], argv[7],
                              argv[8] if len(argv) == 9 else "")
        if row:
            print("|".join([row["sha_проекта"], row["sha_пакета"], str(row["ts"]), str(row.get("выбрано") or 0),
                            ";".join(str(n) for n in row.get("в_карантине") or [])]))
        return 0
    if cmd == "cpu-today" and len(argv) == 3:
        print(cpu_today(Path(argv[2])))
        return 0
    if cmd == "judged-from" and len(argv) == 6:
        print(judged_from(Path(argv[2]), argv[3], argv[4], argv[5]))
        return 0
    if cmd == "last-refusal" and len(argv) == 4:
        return 0 if last_is_refusal(Path(argv[2]), argv[3]) else 1
    if cmd == "refusal-row" and len(argv) == 5:
        refusal_row(Path(argv[2]), argv[3], argv[4])
        return 0
    if cmd == "master-row" and len(argv) == 14:
        row = master_gates_row(Path(argv[2]), Path(argv[3]), {"тег": argv[4], "срез_проекта": argv[5]},
                               argv[6], argv[7], argv[8], int(argv[9]), Path(argv[10]), Path(argv[11]),
                               float(argv[12]), float(argv[13]))
        print(f"покрыто {row['покрыто']}, красных {row['красных']}")
        return 0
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
