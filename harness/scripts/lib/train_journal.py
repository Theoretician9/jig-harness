#!/usr/bin/env python3
"""Журнал поезда выпусков ($LOG_DIR/release-train.jsonl): прошлый выпуск и прошлый зелёный срез.

Один судья на двоих: publish.sh (train_previous_release) и release-train.py спрашивают
«что было прошлым выпуском» здесь, а не каждый своим разбором — два разбора одного факта
разошлись бы (гейт check-one-judge).

CLI для publish.sh:
  train_journal.py previous <журнал> <проект> [<сборка> <удалённый> <ветка>]
    печатает «тег|sha проекта|sha пакета|связь»; код 1 — прошлого выпуска нет
  train_journal.py reuse <журнал> <корень среза> <прошлый> <срез> <часы> <имена через |> [<пакет> <sha пакета>]
    печатает «<sha прошлого среза> <зачтённые через |>»; зачесть нечего — пустой вывод
    зачитывает и итоги пачек очереди (<журнал>/../merge-queue/итоги), слитых до среза; кто ручается за какие
    имена — строками «зачёт: …» в stderr; с пакетом запись годна, только если пакет ушёл от судимого вслед за проектом
  train_journal.py known-reds <журнал> <прошлый> <часы> <имена через |>
    печатает через | имена, красные и соло в последнем ходе того же прошлого выпуска (им соло не гонится)

CLI среза поезда (release-train.py зовёт cut_slice прямо):
  train_journal.py cut <журнал> <проект> <пакет> [<sha пакета>]
    печатает «sha проекта|sha пакета»; довод мимо истории пакета — «ОТКАЗ: …», код 1
  train_journal.py pair <журнал> <полный sha пакета>   срез проекта из записи журнала; записи нет — код 1
  train_journal.py queue-pair <проект> <пакет>   «sha проекта sha пакета» по метке очереди на HEAD пакета,
    без замка очереди; метки нет или её коммит не в master — код 1

CLI для publish.sh (поезд берёт итог постоянного прогона, спека §5.3):
  train_journal.py master-gates <файл строк> <проект> <пакет> <release-train.yaml> <прошлый sha> <судья> <срез проекта> <срез пакета>
    печатает «sha проекта|sha пакета|ts|выбрано|в карантине через ;» годной строки о ТОЧНО этой паре; годной нет — пусто
  train_journal.py judge-id <каталог скриптов>   отпечаток судьи: sha256 judge-slice.sh и publish.sh рядом

CLI для publish.sh (тень моста при выключенном ключе, спека «спека-тень-моста.md»):
  train_journal.py bridge-shadow-row <файл строк> <проект> <пакет> <release-train.yaml> <прошлый sha> <судья> <sha проекта хода> <sha пакета хода>
    печатает «зелёные|ts» или «красные|ts» последней строки о ТОЧНО этой паре; такой нет — пусто
  train_journal.py bridge-shadow <release-train.jsonl>   «тень моста: совпал N, разошёлся M, неприменим K»

CLI для harness/demons/master-gates.sh (постоянный прогон master, журнал постоянный-прогон.jsonl):
  train_journal.py cpu-today <журнал>              процессорных секунд судьи за сутки
  train_journal.py judged-from <журнал> <проект> <прошлый sha> <S>
    с чего судить прирост: sha последней судимой строки того же прошлого выпуска (если он предок S)
  train_journal.py last-refusal <журнал> <S>       код 0, если последняя строка — отказ на этом S
  train_journal.py refusal-row <журнал> <S> <причина>   строка отказа (бюджет): судья не звался
  train_journal.py master-row <журнал> <корень> <тег> <прошлый sha> <S0> <S> <пакет> <код> <журнал судьи>
                              <файл судьи> <стена с> <цпу с>   дописывает строку, печатает «покрыто …»
  train_journal.py typical-due <журнал> <S>        код 0, если последняя строка S зелёная, покрытая и без типовая_копия
  train_journal.py typical-row <журнал> <S> <код> <ключ> <вывод>   дописывает типовая_копия в ту же строку
  train_journal.py typical-judged <журнал> <прошлый тег> <sha пакета>   код 0, если 6г этой пары уже записан
  train_journal.py add-cpu <журнал> <S> <цпу-с> [<поле>]   прибавляет цпу 6г (или ступени <поле>) к последней строке среза
  train_journal.py typical-take <журнал> <release-train.yaml> <sha пакета (можно короткий)> <прошлый тег> <ключ>
    печатает «sha проекта|ts» строки с годным итогом 6г (код 0, тот же ключ); годной нет — код 1
"""
from __future__ import annotations

import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_tags  # noqa: E402
import yaml_fast  # noqa: E402

JOURNAL = "release-train.jsonl"
TRAIN_SRC = "scripts/release-train.py"
RELEASED = "выпущен"
GREEN_GATES = "зелёные"
LINK_RECORD = "запись"
LINK_TIME = "связь по времени"
TYPICAL_OUT_MAX = 4000
HEX40 = re.compile(r"^[0-9a-f]{40}$")
# Ход не поехал красными ворот (train.day): 3 — красный выбор, 4 — красное ядро.
RED_STATES = (3, 4)
# Метка, которую очередь слияния ставит в коммит пакета: ветка и вершина проекта — пара прицепа.
QUEUE_LABEL = re.compile(r"^Очередь слияния: \S+ ([0-9a-f]{12})$", re.MULTILINE)
MASTER_GATES_JOURNAL = "постоянный-прогон.jsonl"


def split_names(text: str | None) -> list[str]:
    """Имена проверок из строкового поля журнала. Разделитель — «, »; запятая внутри имени стоит с двумя
    пробелами: так пишут publish.sh и judge-slice.sh (paste -sd, и sed 's/,/, /g'), так же — join_names."""
    return [name.replace(",  ", ", ") for name in re.split(r", (?! )", text or "") if name]


def join_names(names: list[str]) -> str:
    return ", ".join(name.replace(", ", ",  ") for name in names)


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


CUT_TTL_SEC = 6 * 3600


def open_admission(journal: Path, package_sha: str | None, now: float) -> dict | None:
    """Допуск идущего хода: поле «допуск» его последней train.cut или None — суд полный.

    Ход идёт, пока после train.cut нет train.day. Срез назван — он обязан сойтись со срезом хода;
    запись старше CUT_TTL_SEC не верится: оборванный ход не должен годиться вечно. Допуск —
    годный вердикт с началом окна «Стопа» (число); любое сомнение — None."""
    cut = None
    for row in rows(journal):
        if row.get("src") != TRAIN_SRC:
            continue
        if row.get("event") == "train.cut":
            cut = row["data"]
        elif row.get("event") == "train.day":
            cut = None
    if cut is None or (package_sha and cut.get("срез_пакета") != package_sha):
        return None
    admission = cut.get("допуск")
    try:
        cut_at = datetime.fromisoformat(cut["на"]).timestamp()
        since = float(admission["с"])
    except (KeyError, TypeError, ValueError):
        return None
    # Окно хода начинается не позже самого хода (прибытие и перезапуск — до «на»): окно позже
    # прятало бы от пересчёта «Стоп», сказанный до него.
    fresh = -60 <= now - cut_at <= CUT_TTL_SEC
    return admission if fresh and admission.get("годно") is True and 0 <= since <= cut_at else None


def git(repo: Path | str, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def previous_release(journal: Path, project: Path | str, build: Path | str | None = None,
                     remote: str = "", branch: str = "") -> dict | None:
    """Прошлый выпуск: {тег, срез_проекта, срез_пакета, связь} или None.

    Есть сборка с выпуском (release_tags.last_release) — это ТЕГ выпуска, а пару «проект, пакет»
    ищет запись «выпущен» с этим тегом; записи нет (выпуск словом, до поезда) — пакет из заголовка
    коммита выпуска и последний master проекта до его времени. Сборки нет — последняя запись
    «выпущен» своего журнала."""
    released = [r["data"] for r in rows(journal)
                if r["data"].get("состояние") == RELEASED and r["data"].get("срез_проекта")]
    release = release_tags.last_release(build, remote, branch) if build else None
    if release is None:
        last = released[-1] if released else None
        return None if last is None else {
            "тег": str(last.get("тег") or ""), "срез_проекта": last["срез_проекта"],
            "срез_пакета": str(last.get("срез_пакета") or ""), "связь": LINK_RECORD}
    tag = release["тег"]
    by_tag = [d for d in released if d.get("тег") == tag]
    if by_tag:
        return {"тег": tag, "срез_проекта": by_tag[-1]["срез_проекта"],
                "срез_пакета": str(by_tag[-1].get("срез_пакета") or ""), "связь": LINK_RECORD}
    stamp = git(build, "log", "-1", "--format=%cI", release["коммит"])
    sha = git(project, "rev-list", "-1", f"--before={stamp}", "master") if stamp else ""
    return {"тег": tag, "срез_проекта": sha, "срез_пакета": release["пакет"], "связь": LINK_TIME} if sha else None


def journal_pair(journal: Path, package_sha: str) -> str:
    """Срез проекта из последней строки журнала со срезом пакета, или "".

    Пару среза несут только срез хода (train.cut) и ход publish.sh (train.step). Отказы хода
    (train.day, train.skip) и train.cut «без_метки» пишут master и HEAD, прочитанные без замка
    очереди: посреди слияния master уже с веткой, а пакет ещё без неё."""
    found = [str(r["data"]["срез_проекта"]) for r in rows(journal)
             if r.get("event") in ("train.cut", "train.step") and r["data"].get("срез_пакета") == package_sha
             and r["data"].get("срез_проекта") and not r["data"].get("без_метки")]
    return found[-1] if found else ""


def cut_slice(journal: Path, project: Path | str, package: Path | str, package_sha: str = "") -> dict | None:
    """Срез поезда: пакет — довод или HEAD, проект — из записи хода, резавшего этот срез, иначе master.

    Коммиты проекта мимо пакета (передача, карта) срез не меняют: суд по master гонял бы ворота на
    том же срезе каждый заход. Довод мимо истории пакета и нечитаемый master — None."""
    head = git(package, "rev-parse", "--verify", "-q", "HEAD")
    sha = git(package, "rev-parse", "--verify", "-q", f"{package_sha or 'HEAD'}^{{commit}}")
    in_history = bool(head and sha) and subprocess.run(
        ["git", "-C", str(package), "merge-base", "--is-ancestor", sha, head], capture_output=True).returncode == 0
    master = git(project, "rev-parse", "--verify", "-q", "master")
    pinned = journal_pair(journal, sha) if in_history else ""
    project_sha = (red_fixed(journal, project, package, pinned, sha, master) or pinned or master) if in_history else ""
    return {"срез_проекта": project_sha, "срез_пакета": sha} if project_sha else None


def labeled_project(project: Path | str, package: Path | str, package_sha: str) -> str:
    """Коммит проекта, из которого очередь слияния сделала этот коммит пакета, или ""."""
    label = QUEUE_LABEL.search(git(package, "log", "-1", "--format=%B", package_sha))
    return git(project, "rev-parse", "--verify", "-q", f"{label.group(1)}^{{commit}}") if label else ""


def queue_merges(results: Path) -> list[dict]:
    """Отчёты слитых заявок очереди из merge-queue/итоги."""
    reports = []
    for path in results.glob("*.json"):
        try:  # очередь сама убирает итоги: файл может пропасть между glob и чтением
            report = json.loads(path.read_text(encoding="utf-8"))["отчёт"]
            if report["итог"] == "слито" and HEX40.match(report["sha_после"]):
                reports.append(report)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return reports


def project_only_tip(results: Path, project: Path | str, package: Path | str, project_sha: str,
                     package_sha: str) -> str:
    """Последнее слияние очереди после пары, всё содержимое которого в срезе пакета есть, или project_sha.

    Слияние без файлов пакета метки в пакете не даёт: 23.12 починка только проекта ждала чужого
    слияния с пакетом, а ход вёз прежний срез. Дальше слияния, чьи файлы пакет получил после
    package_sha или не получил вовсе, срез не идёт — пара разошлась бы. Прямой коммит master
    вершиной среза не бывает: ворот очереди он не проходил."""
    merges = [r for r in queue_merges(results) if r["sha_после"] != project_sha
              and is_ancestor(project, project_sha, r["sha_после"]) and is_ancestor(project, r["sha_после"], "master")]
    if not merges:
        return project_sha
    later = git(package, "rev-list", f"{package_sha}..HEAD").split()
    barriers = {labeled_project(project, package, sha) for sha in later} - {""}
    barriers |= {r["sha_после"] for r in merges if r.get("пакет_файлов") != 0 or r.get("не_перенесено")}
    barriers = {sha for sha in barriers if not is_ancestor(project, sha, project_sha)}
    tip = project_sha
    for sha in (r["sha_после"] for r in merges):
        if is_ancestor(project, tip, sha) and not any(is_ancestor(project, b, sha) for b in barriers):
            tip = sha
    return tip


def moved_files(repo: Path | str, since: str, now: str, deleted: bool) -> list[str] | None:
    """Файлы сдвига since..now (deleted — и удалённые); None — git сдвига не построил."""
    kinds = [] if deleted else ["--diff-filter=d"]
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames",
                           "-z", *kinds, f"{since}..{now}"], capture_output=True, text=True)
    return [path for path in done.stdout.split("\0") if path] if since and done.returncode == 0 else None


def blob(repo: Path | str, sha: str, path: str) -> bytes | None:
    done = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{sha}:{path}"], capture_output=True)
    return done.stdout if done.returncode == 0 else None


def unmatched(project: Path | str, package: Path | str, since: dict, pair: dict) -> list[str] | None:
    """Файлы проекта, сдвинутые в нём или в пакете после пары since и разные в коммитах pair; None — сдвиг
    не построен. Сверяются коммиты, замок не нужен.

    Удалённое в проекте не судится: очередь его из пакета не убирает."""
    ours = moved_files(project, since["срез_проекта"], pair["срез_проекта"], deleted=False)
    theirs = moved_files(package, since["срез_пакета"], pair["срез_пакета"], deleted=True)
    if ours is None or theirs is None:
        return None
    # Соседи пакета — одна таблица соответствий, у гейта сверки; имя с дефисом иначе не импортируется.
    spec = importlib.util.spec_from_file_location(
        "compare_with_package", Path(__file__).resolve().parent.parent / "compare-with-package.py")
    compare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare)
    skills, apart = compare.скилы_наборов(Path(package)), []
    for path in {*ours, *filter(None, map(compare.место_в_проекте, theirs))}:
        twin = compare.место_в_пакете(path)
        if twin is None or compare.живой(path, skills):
            continue
        mine, packed = blob(project, pair["срез_проекта"], path), blob(package, pair["срез_пакета"], twin)
        if mine is None or packed is None or compare.сравнимое(path, mine) != compare.сравнимое(path, packed):
            apart.append(path)
    return sorted(apart)


def coherent(project: Path | str, package: Path | str, since: dict, pair: dict) -> bool:
    """Согласована ли пара без метки очереди: расхождений нет, и это проверено."""
    return unmatched(project, package, since, pair) == []


def queue_pair(project: Path | str, package: Path | str) -> tuple[str, str] | None:
    """(коммит проекта метки, HEAD пакета) без замка очереди, или None.

    Замок очереди при чтении пары держал одно: не прочесть master уже с веткой, а пакет ещё без
    неё. Метка же лежит в неизменном коммите пакета, который очередь сделала под своим замком из
    названного коммита проекта, — пара целая, когда бы её ни читали. Коммиты проекта мимо пакета
    (передача, карта) пару не меняют, как и срез поезда по метке. Метки нет или её коммит не в
    master — None: пару даст только замок."""
    head = git(package, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    sha = labeled_project(project, package, head) if head else ""
    return (sha, head) if sha and is_ancestor(project, sha, "master") else None


def red_fixed(journal: Path, project: Path | str, package: Path | str, pinned: str, package_sha: str,
              master: str) -> str:
    """master, если последний ход с воротами не поехал красными на паре (pinned, package_sha), сдвиг
    pinned..master задел красную (выбор select-checks, как reds_untouched) и пакет его файлы уже несёт
    (coherent); иначе "". Без сверки ворота судили бы новый проект, а уехал бы старый пакет.

    Красное, которое чинит коммит только проекта (карта, проверка), иначе не ушло бы без коммита
    пакета: пара липла к срезу отказа, и каждый заход писал «срез не изменился» (19.12)."""
    gated = [r["data"] for r in rows(journal) if r.get("src") == TRAIN_SRC and r.get("event") == "train.day"
             and r["data"].get("состояние") is not None]
    last = gated[-1] if gated else {}
    reds = set(split_names(last.get("красные")))
    if not (reds and pinned and master and master != pinned and last.get("решение") == "не поехал"
            and last.get("состояние") in RED_STATES
            and (last.get("срез_проекта"), last.get("срез_пакета")) == (pinned, package_sha)):
        return ""
    pair = {"срез_проекта": pinned, "срез_пакета": package_sha}
    fits = coherent(project, package, pair, {**pair, "срез_проекта": master})
    return master if fits and reds_touched(Path(project), pinned, master, reds) else ""


def previous_green(journal: Path, project: Path | str, since: str, window: int) -> dict | None:
    """Последний зелёный срез поезда НОВЕЕ прошлого выпуска (since — его срез проекта).

    Берётся только из своего журнала со строк publish.sh: хэши очереди слияния скрыты, а её
    «зелёно» до фазы 4 значит лишь pre-commit-gate. Срез годен, если прошлый выпуск — его предок
    (иначе выпуск повёз бы назад) и до master проекта не дальше window коммитов. Срез, который ворота
    после зелёного судили красным, не зелёный: поезд гонял бы его каждым повтором.

    Журнал копится месяцами, поэтому git отвечает о всех срезах разом, а отставание считается один раз на срез."""
    # Пустой since git прочёл бы как HEAD.
    newer = set(git(project, "rev-list", "--ancestry-path", f"{since}..master").split()) if since else set()
    refused = set()
    for row in reversed(rows(journal)):
        data = row["data"]
        sha, pkg = str(data.get("срез_проекта") or ""), str(data.get("срез_пакета") or "")
        if row.get("src") == PUBLISHER and data.get("ворота") in ("красный выбор", "красное ядро"):
            refused.add((sha, pkg))
        if (row.get("src") != PUBLISHER or data.get("ворота") != GREEN_GATES or (sha, pkg) in refused
                or sha not in newer or not HEX40.match(pkg)):
            continue
        behind = git(project, "rev-list", "--count", f"{sha}..master")
        if behind.isdigit() and int(behind) <= window:
            return {"срез_проекта": sha, "срез_пакета": pkg}
        newer.discard(sha)
    return None


PUBLISHER = "scripts/publish.sh"
# Вердикты `ворота`, после которых журнал ворот несёт итог выбора (judge-slice.sh, publish.sh):
# пусто — ход оборван до суда, «не дошли»/«красное ядро»/«отказ» — выбор не судился.
SELECTION_JUDGED = (GREEN_GATES, "красный выбор", "красное живое")
TRAIN_YAML = "harness/config/release-train.yaml"
QUARANTINE_YAML = "harness/config/gates-quarantine.yaml"


def row_stamp(ts) -> datetime | None:
    """Время строки журнала с поясом (без пояса — UTC) или None, если не разобрано."""
    try:
        stamp = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def row_age_ok(row: dict, hours: float) -> bool:
    stamp = row_stamp(row.get("ts"))
    return stamp is not None and datetime.now(timezone.utc) - stamp <= timedelta(hours=hours)


def selection_inputs(project: Path | str, ref: str) -> list[str]:
    """Шаблоны `выбор_входы:` release-train.yaml в ref; пусто — ключа нет или файл не разобран."""
    raw = git(project, "show", f"{ref}:{TRAIN_YAML}")
    try:
        listed = (yaml_fast.load(raw) or {}).get("выбор_входы") if raw else None
    except (yaml.YAMLError, AttributeError):
        return []
    return [str(p) for p in listed] if isinstance(listed, list) else []


# Данные правил: выбор по сдвигу идёт по версии среза и новую запись видит. Зачёт их правка не снимает, но
# все читатели файла гонятся.
RULE_DATA = ("harness/config/mechanisms.yaml", TRAIN_YAML)
GATES_SH = "scripts/gates.sh"


def gates_cache():
    """Помощник ключа кэша ворот: разбор входов проверки, список судей и переменные хода — одни на кэш и зачёт."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import gates_cache as module  # noqa: PLC0415 — нужен только зачёту
    return module


def gates_only_declared(project: Path | str, past: str, cut: str) -> bool:
    """Сдвиг gates.sh — одни объявления верхнего уровня и комментарии, по суду самого выбора. Правку
    объявления в разделе флага или под условием выбор к проверке не привязывает: зачёта нет."""
    chooser = gates_cache().select_module()
    return chooser.gates_declarations(Path(project), [f"{past}..{cut}"], git(project, "show", f"{cut}:{GATES_SH}")) is not None


def rules_moved(project: Path | str, past: str, cut: str) -> bool:
    """Сдвиг past..cut задел то, чем судят (выбор_входы и судьи кэша ворот, без RULE_DATA и объявлений gates.sh).

    33 слияния из 57 правят mechanisms.yaml: пока любая такая правка снимала зачёт, он не срабатывал почти
    никогда. Пустой сдвиг — повтор на том же срезе — правил не задел. Сдвиг, который git не построил,
    отсекает selection(): выбор по тому же диапазону не получен."""
    shift = git(project, "diff", "--name-only", past, cut).splitlines()
    groups = [selection_inputs(project, ref) for ref in (past, cut)]
    if not all(groups):
        return True
    moved = {path for path in shift for group in groups for pattern in group if fnmatch.fnmatchcase(path, pattern)}
    moved |= set(shift) & set(gates_cache().JUDGE)
    moved -= set(RULE_DATA)
    if GATES_SH in moved and gates_only_declared(project, past, cut):
        moved.remove(GATES_SH)
    return bool(moved)


# Строка stderr select-checks.py о файле, которого правило 4 не раскрыло (читателей сверх потолка).
UNEXPANDED = re.compile(r"^читатели: .* судит полный прогон$", re.M)
# Выбор проверок на большом сдвиге шёл ~20 с; дольше — машина занята, судить нечем, повтор идёт.
SELECT_TIMEOUT_SEC = 300
SHARD = re.compile(r" \d+/\d+$")


def selection(root: Path, past: str, cut: str, scope: str = "--поезд",
              limit: float = SELECT_TIMEOUT_SEC) -> tuple[set[str], bool] | None:
    """(имена выбора по сдвигу past..cut, есть ли в сдвиге нераскрытый файл); None — выбор не получен.
    scope «--всё» — задетое любой ценой: выбор поезда молчит о дверях, стендах и обходах, которые берёт очередь."""
    try:
        done = subprocess.run(["python3", "-I", str(root / "scripts/select-checks.py"), "--корень", str(root),
                               scope, "--имена", "--диапазон", f"{past}..{cut}"],
                              cwd=str(root), capture_output=True, text=True, timeout=limit)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return set(filter(None, done.stdout.strip().split("|"))), bool(UNEXPANDED.search(done.stderr))


# Проба обходит каталоги и в своём стенде; дерево она обходит от постоянной (HERE, SCRIPTS, ROOT), а не от
# временного каталога. Лишнее совпадение стоит прогона, не дыры.
OWN_DIR = r"(?!T\b|TMP|STAND|TEST_)[A-ZА-Я][A-ZА-Я_]{2,}"
WALKS_TREE = re.compile(
    rf"\b{OWN_DIR}\b[^\n]{{0,60}}\.(?:glob|rglob|iterdir)\("
    rf"|\b(?:copytree|walk|listdir|scandir)\((?:str\()?{OWN_DIR}\b"
    rf"|\bfor \w+ in [^\n;]*\$\{{?{OWN_DIR}\b[^\n;]*\*"
    rf"|\b(?:cp -\w*[raR]\w*|find|rsync)\s[^\n;|]*\$\{{?{OWN_DIR}\b"
    rf"|\bgit\b[^\n]{{0,40}}\b{OWN_DIR}\b[^\n]{{0,20}}\b(?:ls-files|ls-tree|archive|clone|worktree|grep|log|rev-list)\b")


class CheckInputs(NamedTuple):
    """Входы проверки по разбору её кода (gates_cache.py), независимому от выбора."""
    files: set[str]
    ranged: bool     # код называет переменную диапазона: вердикт зависит от неё, а не только от дерева
    census: bool     # обходит дерево или историю: входы не перечислить


def check_inputs(root: Path) -> dict[str, CheckInputs | None]:
    """Имя проверки (без шарда) → её входы; None — не разобраны."""
    cache = gates_cache()
    chooser = cache.select_module()
    checks = chooser.parse_checks((root / GATES_SH).read_text(encoding="utf-8"))
    # Правку узлов судит rules_moved(): все они в выбор_входы.
    hubs = frozenset((yaml_fast.load((root / TRAIN_YAML).read_text(encoding="utf-8")) or {}).get("всегда_всё") or ())
    reads = cache.input_reader(root, chooser, {chooser.check_file(c.words) for c in checks} - {None},
                               hubs & set(selection_inputs(root, "HEAD")))
    found: dict[str, CheckInputs | None] = {}
    for check in checks:
        own = chooser.check_file(check.words)
        if check.name in found or own is None or not (root / own).is_file():
            found[check.name] = None
            continue
        seen = reads(own)
        code = check.text + "".join((root / rel).read_text(encoding="utf-8", errors="replace")
                                    for rel in seen.closure if (root / rel).is_file())
        probe = Path(own).name.startswith("test_") or "--selftest" in check.words
        walks = WALKS_TREE.search((root / own).read_text(encoding="utf-8", errors="replace")) if probe else seen.unnamed
        found[check.name] = CheckInputs(seen.files, any(v in code for v in cache.run_vars()), bool(walks))
    return found


def proven(known: CheckInputs | None, moved: set[str], same_span: bool) -> bool:
    """Входы проверки разобраны, перечислимы и сдвигом не задеты."""
    if known is None or known.ranged and not same_span:
        return False
    return not moved or not known.census and not known.files & moved


def quarantine_terms(project: Path | str, ref: str) -> set[tuple[str, str]]:
    """Пары (гейт, срок) карантина ворот в ref; пусто — файла нет или он не разобран."""
    try:
        listed = yaml_fast.load(git(project, "show", f"{ref}:{QUARANTINE_YAML}"))["карантин"]
        return {(str(entry["гейт"]), str(entry["срок"])) for entry in listed}
    except (yaml.YAMLError, KeyError, TypeError):
        return set()


def reds_touched(root: Path, past: str, cut: str, reds: set[str]) -> bool | None:
    """Задел ли сдвиг past..cut хоть одну из reds; None — выбор не получен.

    Нераскрытый файл (dev-map.yaml: читателей сверх потолка) выбор отдаёт полному прогону —
    задета может быть любая. 19.12 «не раскрыт» читалось как «не задет», и красная «пайплайн-история»,
    починенная правкой карты, залипала: «пропуск: сдвиг не задел красные».

    Красная, внесённая сдвигом в карантин (или продлённая: срок другой), ход уже не роняет, а выбор
    запись с гейтом не связывает. Судятся остальные: пока хоть одна не прикрыта и не задета, ход красен."""
    reds = reds - {gate for gate, _ in quarantine_terms(root, cut) - quarantine_terms(root, past)}
    if not reds:
        return True
    chosen = selection(root, past, cut)
    if chosen is None:
        return None
    names, unexpanded = chosen
    return unexpanded or bool(reds & names)


def gate_verdicts(log: Path) -> tuple[set[str], set[str]]:
    """(зелёные, красные) строки верхнего уровня журнала ворот."""
    try:
        text = log.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set(), set()
    green = set(re.findall(r"^  ок · (.+?) — ", text, re.M))
    red = set(re.findall(r"^  ПЛОХО · (.+?) \(код \d+\)", text, re.M))
    return green, red


# Прогнана, но не просто зелёная: старым зелёным такую не покрыть.
NOT_PLAIN_GREEN = re.compile(r"^  (?:флейк|жёлтый|карантин|не дошла|красная в общем прогоне) · (.+?)(?: — | \(|$)", re.M)


class Verdicts(NamedTuple):
    """Запись о прогоне: чьи вердикты, на каком дереве проекта, диапазоне и пакете."""
    at: datetime
    span: tuple[str, str]
    tree: str
    package: str
    source: str
    green: set[str]
    red: set[str]


def fresh(at: datetime | None, hours: float) -> bool:
    """Запись в пределах срока; из будущего (часы шли назад) — нет: она была бы новейшей всегда."""
    return at is not None and timedelta(0) <= datetime.now(timezone.utc) - at <= timedelta(hours=hours)


def queue_verdicts(results: Path, root: Path, past: str, cut: str, hours: float) -> list[Verdicts]:
    """Пачки очереди, слитые после past и не позже cut: без них поезд гонит заново то, что очередь отсудила.

    Зелёное — только названное воротами и на дереве, которое они судили: у ветки в середине пачки это дерево
    вершины, где чужая починка зеленит и сломанное. Итог без этих полей не зачитывается."""
    found = []
    for path in results.glob("*.json"):
        try:  # очередь сама убирает итоги: файл может пропасть между glob и чтением
            at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            report = json.loads(path.read_text(encoding="utf-8"))["отчёт"]
            sha, tree, green = report["sha_после"], report["судили_дерево"], set(report["зелёные"])
            if (report["итог"] == "слито" and fresh(at, hours) and HEX40.match(tree)
                    and is_ancestor(root, sha, cut) and not is_ancestor(root, sha, past)):
                found.append(Verdicts(at, (report["sha_до"], sha), tree, report["пакет_судили"],
                                      f"очередь {path.name}", green, set(report["выбор"]) - green))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def train_verdicts(journal: Path, root: Path, past: str, hours: float) -> list[Verdicts]:
    """Ходы поезда того же прошлого выпуска в пределах срока.

    Ход без вердикта выбора (оборван, не дошёл) не судит: его «ПЛОХО (код 2)» — обрыв, не красное."""
    found = []
    for row in rows(journal):
        data, at = row["data"], row_stamp(row.get("ts"))
        gates = Path(str(data.get("журнал_ворот") or ""))
        before = str(data.get("срез_проекта") or "")
        if (row.get("src") == PUBLISHER and data.get("ворота") in SELECTION_JUDGED
                and data.get("прошлый_sha_проекта") == past and fresh(at, hours) and HEX40.match(before)
                and fnmatch.fnmatchcase(gates.name, "release-train-gates-*.log")
                and gates.parent.resolve() == journal.parent.resolve()):
            green, red = gate_verdicts(gates)
            red |= set(NOT_PLAIN_GREEN.findall(gates.read_text(encoding="utf-8", errors="replace")))
            found.append(Verdicts(at, (past, before), git(root, "rev-parse", "--verify", "-q", f"{before}^{{tree}}"),
                                  str(data.get("срез_пакета") or ""), f"поезд {gates.name}", green - red, red))
    return found


def package_apart(package: str, judged: str, now: str, moved: set[str]) -> bool:
    """Пакет ушёл от судимого иначе, чем проект: у файла пакета нет пары среди moved или сдвиг не построен.
    Сдвиг с парой видит выбор по файлу проекта."""
    if judged == now:
        return False
    shift = moved_files(package, judged, now, deleted=True)
    place = gates_cache().select_module().package_map().место_в_проекте
    return shift is None or any(place(path) not in moved for path in shift)


# Один выбор по сдвигу идёт 1–2 мин; дольше зачёт дороже прогона того, что осталось.
CREDIT_BUDGET_SEC = 240


def reuse(journal: Path, root: Path, past: str, cut: str, hours: float,
          names: list[str], package: tuple[str, str] | None = None) -> tuple[str, list[str]] | None:
    """Зелёное прошлых ходов и пачек очереди, не задетое сдвигом до среза: судится прошлым итогом.

    Имя судит только новейшая запись, где оно есть: красное в ней старым зелёным не покрыть. Записи идут от
    большего числа имён, пока не вышел CREDIT_BUDGET_SEC. Чего зачёт не понял, то гонится."""
    newest: dict[str, Verdicts] = {}
    records = [*queue_verdicts(journal.parent / "merge-queue" / "итоги", root, past, cut, hours),
               *train_verdicts(journal, root, past, hours)]
    for record in sorted(records, key=lambda r: r.at):
        newest.update(dict.fromkeys((record.green | record.red) & set(names), record))
    groups = [(record, [n for n in names if newest.get(n) is record and n in record.green]) for record in records]
    tree = git(root, "rev-parse", f"{cut}^{{tree}}")
    credited: set[str] = set()
    first, inputs, began = "", None, time.monotonic()
    for record, mine in sorted(groups, key=lambda group: -len(group[1])):
        if not mine or time.monotonic() - began > CREDIT_BUDGET_SEC:
            break
        moved = moved_files(root, record.tree, tree, deleted=True)
        if (moved is None or (package and package_apart(package[0], record.package, package[1], set(moved)))
                or (moved and rules_moved(root, record.tree, cut))):
            continue
        same_span = record.span == (past, cut)
        if moved or not same_span:
            inputs = check_inputs(root) if inputs is None else inputs
            mine = [n for n in mine if proven(inputs.get(SHARD.sub("", n)), set(moved), same_span)]
        if mine and moved:  # выбор — самое долгое: только ради тех, кого разбор входов не отсёк
            # Нераскрытый файл не помеха: его читателей уже отсёк разбор — он шире, чем правило «читает файл».
            chosen = selection(root, record.tree, cut, "--всё", max(1, CREDIT_BUDGET_SEC - (time.monotonic() - began)))
            mine = [n for n in mine if n not in chosen[0]] if chosen else []
        if mine:
            first = first or record.span[1]
            credited.update(mine)
            print(f"зачёт: {record.span[1][:8]} {record.source}: {'|'.join(mine)}", file=sys.stderr)
    return (first, [n for n in names if n in credited]) if credited else None


def known_reds(journal: Path, past: str, hours: float, names: list[str]) -> list[str]:
    """Имена, чей последний вердикт в ходах того же прошлого выпуска — красный (и соло): их соло
    в этом ходе только повторил бы известное. Ход берётся тот же, что у reuse; сдвиг не судится:
    починка позеленит общий прогон, а соло нужно лишь красной. Позеленевшая с тех пор в проверке
    поезда (release-train.py check_reds) соло получает: снова красная в общем прогоне — может быть флейк."""
    open_names, red_names = set(names), set()
    for row in reversed(rows(journal)):
        data = row["data"]
        open_names -= set(split_names(data.get("позеленели")))
        gates = Path(str(data.get("журнал_ворот") or ""))
        if (row.get("src") != PUBLISHER or data.get("ворота") not in SELECTION_JUDGED
                or data.get("прошлый_sha_проекта") != past or not open_names
                or not row_age_ok(row, hours)
                or not fnmatch.fnmatchcase(gates.name, "release-train-gates-*.log")
                or gates.parent.resolve() != journal.parent.resolve()):
            continue
        green, red = gate_verdicts(gates)
        red_names |= open_names & red
        open_names -= green | red
    return [n for n in names if n in red_names]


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

    Выбор даёт selection() — тот же select-checks, что у поезда; второй копии нет. Нераскрытый
    файл (судит полный прогон) зачёт снимает: выбор не знает, чьи вердикты он задел."""
    chosen = selection(root, prev, cut)
    if chosen is None:
        return None, False
    names = sorted(chosen[0])
    if chosen[1]:
        return names, False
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
            shift = (set(), False) if at == cut else selection(root, at, cut)
            touched[at] = None if shift is None or shift[1] else shift[0]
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
    """Отпечаток судьи: байты judge-slice.sh, за ними publish.sh и его части lib/publish_*.sh из одного каталога.

    Строка постоянного прогона годна поезду только при том же отпечатке: иная версия судьи или
    самого поезда судила бы иначе. Функции поезда лежат в частях двери, и правка любой из них —
    иной поезд. Демон пишет отпечаток в строку, поезд сверяет — формула одна."""
    digest = hashlib.sha256()
    for path in [scripts_dir / "judge-slice.sh", scripts_dir / "publish.sh",
                 *sorted((scripts_dir / "lib").glob("publish_*.sh"))]:
        try:
            digest.update(path.read_bytes())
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
        devmap = yaml_fast.load((project / "dev-map.yaml").read_text(encoding="utf-8")) or {}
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
                    window: int, pair: tuple[str, str]) -> bool:
    """Условия спеки §5.3: итог зелёный, о том же выпуске и судье, свежий, близкий и прикрытый — и о
    ТОЧНОЙ паре среза хода (разбор выкатов 12.12 §4 П1): итог о предке не о том дереве, что едет."""
    sha, pkg = str(row.get("sha_проекта") or ""), str(row.get("sha_пакета") or "")
    if (row.get("отказ") or row.get("код") != 0 or row.get("красных") != 0 or row.get("покрыто") is not True
            or row.get("прошлый_sha_проекта") != past or row.get("судья") != judge
            or not HEX40.match(sha) or not HEX40.match(pkg) or sha == past or not row_age_ok(row, hours)):
        return False
    if (sha, pkg) != pair:
        return False
    behind = git(project, "rev-list", "--count", f"{sha}..master")
    if not (is_ancestor(project, sha, "master") and behind.isdigit() and int(behind) <= window
            and is_ancestor(package, pkg, "HEAD")):
        return False
    return quarantine_covers(project, [str(n) for n in row.get("в_карантине") or []])


def take_master_row(journal: Path, project: Path, package: Path, train_yaml: Path, past: str,
                    judge: str, pair: tuple[str, str]) -> dict | None:
    """Последняя годная строка постоянного прогона для поезда или None. Битые строки и отказы пропускаются."""
    try:
        agree = yaml_fast.load(train_yaml.read_text(encoding="utf-8")) or {}
        hours, window = float(agree["согласие"]["срок_среза_ч"]), int(agree["окно_срезов"])
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return None
    for row in reversed(plain_rows(journal)):
        if master_row_fits(row, project, package, past, judge, hours, window, pair):
            return row
    return None


def master_gates_cut(journal: Path, project: Path, package: Path, train_yaml: Path, past: str,
                     judge: str, lag: int, packages: set[str]) -> dict | None:
    """Строка, по паре которой поезд режет срез: последняя годная мосту (master_row_fits) о
    прицепе этого хода (sha пакета в packages), не дальше lag коммитов от master; иначе None.

    Окно — меньшее из lag и окна моста: строку дальше окна мост не возьмёт, и тень звала бы
    такой срез «неприменим»."""
    try:
        agree = yaml_fast.load(train_yaml.read_text(encoding="utf-8")) or {}
        hours, window = float(agree["согласие"]["срок_среза_ч"]), int(agree["окно_срезов"])
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return None
    for row in reversed(plain_rows(journal)):
        pair = (str(row.get("sha_проекта") or ""), str(row.get("sha_пакета") or ""))
        if pair[1] in packages and master_row_fits(row, project, package, past, judge, hours,
                                                   min(lag, window), pair):
            return row
    return None


def shadow_row(journal: Path, project: Path, package: Path, train_yaml: Path, past: str, judge: str,
               pair_project: str, pair_package: str, moment: str) -> tuple[str, str] | None:
    """Что сказал бы мост о ТОЧНОЙ паре хода: («зелёные»|«красные», ts строки) или None.
    Пара сравнивается полными sha: короткий префикс совпал бы с чужой строкой. moment — ISO-время,
    когда мост решал бы (до своих ворот): строка, дописанная позже, мосту не видна."""
    try:
        agree = yaml_fast.load(train_yaml.read_text(encoding="utf-8")) or {}
        hours, window = float(agree["согласие"]["срок_среза_ч"]), int(agree["окно_срезов"])
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return None
    seen_by = row_stamp(moment)
    for row in reversed(plain_rows(journal)):
        if (row.get("sha_проекта") != pair_project or row.get("sha_пакета") != pair_package
                or not row_age_ok(row, hours) or row_stamp(row.get("ts")) > seen_by
                or row.get("отказ") or row.get("код") not in (0, 1)
                or row.get("прошлый_sha_проекта") != past or row.get("судья") != judge):
            continue
        if master_row_fits(row, project, package, past, judge, hours, window, (pair_project, pair_package)):
            return "зелёные", str(row.get("ts"))
        if row.get("код") == 1 or (row.get("красных") or 0) > 0:
            return "красные", str(row.get("ts"))
        return None
    return None


def bridge_shadow_count(journal: Path) -> tuple[int, int, int]:
    """(совпал, разошёлся, неприменим) по событиям train.bridge_shadow; чужие и битые строки не считаются."""
    found = {"мост_совпал": 0, "мост_разошёлся": 0, "мост_неприменим": 0}
    for row in rows(journal):
        if row.get("event") == "train.bridge_shadow" and row["data"].get("тень") in found:
            found[row["data"]["тень"]] += 1
    return found["мост_совпал"], found["мост_разошёлся"], found["мост_неприменим"]


def last_cut_index(lines: list[str], cut: str) -> tuple[int, dict] | None:
    """Номер и строка последней строки среза cut без «отказ»."""
    found = None
    for number, line in enumerate(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("sha_проекта") == cut and not row.get("отказ"):
            found = (number, row)
    return found


def typical_due_index(lines: list[str], cut: str) -> int | None:
    """Номер последней строки среза cut — если она зелёная, покрытая и 6г в ней ещё не записан."""
    found = last_cut_index(lines, cut)
    if found is None:
        return None
    row = found[1]
    green = row.get("код") == 0 and row.get("красных") == 0 and row.get("покрыто") is True
    return found[0] if green and "типовая_копия" not in row else None


def typical_due(journal: Path, cut: str) -> bool:
    try:
        return typical_due_index(journal.read_text(encoding="utf-8").splitlines(), cut) is not None
    except OSError:
        return False


def typical_row(journal: Path, cut: str, code: int, key: str, out: str) -> bool:
    """Дописывает типовая_копия в ТУ ЖЕ последнюю строку среза cut; файл подменяется целиком (tmp + replace)."""
    lines = journal.read_text(encoding="utf-8").splitlines()
    number = typical_due_index(lines, cut)
    if number is None:
        return False
    row = json.loads(lines[number])
    row["типовая_копия"] = {"код": code, "ключ": key, "вывод": out[-TYPICAL_OUT_MAX:]}
    lines[number] = json.dumps(row, ensure_ascii=False)
    tmp = journal.with_name(journal.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(journal)
    return True


def typical_judged(journal: Path, prev_tag: str, package: str) -> bool:
    """Последняя строка с типовая_копия того же прошлого выпуска — о пакете package: 6г этой пары уже есть."""
    for row in reversed(plain_rows(journal)):
        if row.get("прошлый_выпуск") == prev_tag and isinstance(row.get("типовая_копия"), dict):
            return row.get("sha_пакета") == package
    return False


def add_cpu(journal: Path, cut: str, cpu: float, field: str = "цпу_6г") -> bool:
    """Прибавляет цпу-секунды ступени (6г, тяжёлые пробы) к последней строке среза cut; файл подменяется целиком (tmp + replace)."""
    lines = journal.read_text(encoding="utf-8").splitlines()
    found = last_cut_index(lines, cut)
    if found is None:
        return False
    number, row = found
    seconds = row.setdefault("секунды", {})
    seconds["цпу"] = round(float(seconds.get("цпу") or 0) + cpu, 1)
    seconds[field] = round(cpu, 1)
    new_line = json.dumps(row, ensure_ascii=False)
    lines[number] = new_line
    tmp = journal.with_name(journal.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, journal)
    return True


def take_typical(journal: Path, train_yaml: Path, pkg_short: str, prev_tag: str, key: str) -> dict | None:
    """Последняя строка с зелёным итогом 6г того же пакета, прошлого выпуска и ключа, не старше среза."""
    try:
        hours = float(yaml_fast.load(train_yaml.read_text(encoding="utf-8"))["согласие"]["срок_среза_ч"])
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError):
        return None
    if not pkg_short or not prev_tag or not key:
        return None
    for row in reversed(plain_rows(journal)):
        typical = row.get("типовая_копия")
        if (isinstance(typical, dict) and typical.get("код") == 0 and typical.get("ключ") == key
                and str(row.get("sha_пакета") or "").startswith(pkg_short)
                and row.get("прошлый_выпуск") == prev_tag and row_age_ok(row, hours)):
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
    if cmd == "master-gates" and len(argv) == 10:
        row = take_master_row(Path(argv[2]), Path(argv[3]), Path(argv[4]), Path(argv[5]), argv[6], argv[7],
                              (argv[8], argv[9]))
        if row:
            print("|".join([row["sha_проекта"], row["sha_пакета"], str(row["ts"]), str(row.get("выбрано") or 0),
                            ";".join(str(n) for n in row.get("в_карантине") or [])]))
        return 0
    if cmd == "bridge-shadow-row" and len(argv) == 11:
        found = shadow_row(Path(argv[2]), Path(argv[3]), Path(argv[4]), Path(argv[5]), argv[6], argv[7],
                           argv[8], argv[9], argv[10])
        if found:
            print("|".join(found))
        return 0
    if cmd == "bridge-shadow" and len(argv) == 3:
        print("тень моста: совпал %d, разошёлся %d, неприменим %d" % bridge_shadow_count(Path(argv[2])))
        return 0
    if cmd == "typical-due" and len(argv) == 4:
        return 0 if typical_due(Path(argv[2]), argv[3]) else 1
    if cmd == "typical-row" and len(argv) == 7:
        return 0 if typical_row(Path(argv[2]), argv[3], int(argv[4]), argv[5], argv[6]) else 1
    if cmd == "typical-judged" and len(argv) == 5:
        return 0 if typical_judged(Path(argv[2]), argv[3], argv[4]) else 1
    if cmd == "add-cpu" and len(argv) in (5, 6):
        return 0 if add_cpu(Path(argv[2]), argv[3], float(argv[4]), *argv[5:]) else 1
    if cmd == "typical-take" and len(argv) == 7:
        row = take_typical(Path(argv[2]), Path(argv[3]), argv[4], argv[5], argv[6])
        if row is None:
            return 1
        print(f"{row['sha_проекта']}|{row['ts']}")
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
    if cmd == "cut" and len(argv) in (5, 6):
        given = argv[5] if len(argv) == 6 else ""
        cut = cut_slice(Path(argv[2]), argv[3], argv[4], given)
        if cut is None:
            print(f"ОТКАЗ: среза пакета «{given or 'HEAD'}» нет в истории пакета {argv[4]} "
                  f"или master проекта {argv[3]} не прочитан")
            return 1
        print(f"{cut['срез_проекта']}|{cut['срез_пакета']}")
        return 0
    if cmd == "queue-pair" and len(argv) == 4:
        pair = queue_pair(argv[2], argv[3])
        if pair is None:
            return 1
        print(*pair)
        return 0
    if cmd == "pair" and len(argv) == 4:
        pair = journal_pair(Path(argv[2]), argv[3])
        print(pair)
        return 0 if pair else 1
    if len(argv) in (8, 10) and argv[1] == "reuse":
        found = reuse(Path(argv[2]), Path(argv[3]), argv[4], argv[5], float(argv[6]),
                      [n for n in argv[7].split("|") if n], tuple(argv[8:]) or None)
        if found:
            print(found[0], "|".join(found[1]))
        return 0
    if cmd == "known-reds" and len(argv) == 6:
        print("|".join(known_reds(Path(argv[2]), argv[3], float(argv[4]), [n for n in argv[5].split("|") if n])))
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
