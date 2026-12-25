#!/usr/bin/env python3
"""Пробы одного источника среза поезда и прошлого выпуска (П9 шаги 2 и 4,
docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П9) — до кода.

Срез поезда выбирают два места: journal_cut в release-train.py (любая строка журнала с этим
срезом пакета, в том числе train.day и train.cut «без_метки», прочитанные без замка очереди)
и train_cut_slice с train_journal_find в publish.sh (только train.cut/train.step и не
«без_метки»; журнал — только при доводе sha, иначе master). Прошлый выпуск — три: describe
--tags в lib/train_journal.py (ближайший тег любого имени), прошлый_тег в version.py (наибольший
vX.Y.Z удалённого, хоть и не на публичной ветке), замок 6г в publish.sh (вершина публичной ветки,
тега нет вовсе); status-report.py читает теги своим for-each-ref.

Договор (что проба ждёт от кода):
  * scripts/lib/release_tags.py — единственное место, где код читает теги выпусков:
      last_release(build, remote, branch) -> {"тег", "коммит", "пакет"} | None.
      Выпуск — тег vX.Y.Z, который (а) есть у удалённого (удалённый молчит — локальные теги),
      (б) стоит на коммите-предке remote/branch, (в) на коммите, чей VERSION равен номеру тега.
      Из годных — наибольший по номеру (v0.10.0 старше v0.9.0). «пакет» — sha из заголовка
      коммита выпуска (patterns.ЗАГОЛОВОК_РЕЛИЗА).
    CLI: `release_tags.py last <сборка> <удалённый> <ветка>` — «тег|коммит|пакет», код 0;
      выпуска нет — пустой вывод, код 1.
    Потребители зовут его: train_journal.previous_release (тег и срез_пакета без записи
    журнала), version.прошлый_тег(сборка, удалённый, ветка), замок 6г publish.sh (старое
    дерево — коммит выпуска), status-report.py. Тегов вне модуля код не читает.
  * scripts/lib/train_journal.py — единственное определение cut_slice:
      cut_slice(journal, project, package, package_sha="") -> {"срез_проекта", "срез_пакета"} | None.
      Пакет — sha довода (или HEAD); не предок HEAD пакета — None. Проект — срез_проекта последней
      строки train.cut/train.step с этим срезом пакета, не «без_метки»; такой нет — master.
    CLI: `train_journal.py cut <журнал> <проект> <пакет> [<sha>]` — «проект|пакет», код 0;
      отказ — «ОТКАЗ: …», код 1.
    Потребители: journal_cut и carried в release-train.py, train_cut_slice и checklist_live в
    publish.sh. Своего чтения среза (rev-parse master/HEAD или строк журнала в срез) у них нет.

Имена потребителей — тоже договор (их зовёт поведенческий перекрёст): journal_cut в
release-train.py; train_cut_slice, train_previous_release, lock_typical_copy в publish.sh;
previous_release в lib/train_journal.py; прошлый_тег и хэш_пакета_релиза в version.py.
Функции publish.sh берутся из исходника ПО ИМЕНИ (с помощниками, которых они зовут), а не по
номерам строк: publish.sh правят и другие ветки очереди.

Какая поломка оставит каждую проверку зелёной:
  * «теги читает только release_tags»: чтение тега формой, которой нет в TAG_READS (rev-parse
    по имени тега, name-rev, GitPython) — ловит перекрёст, но только у названных потребителей.
  * «вершину ветки 6г не архивирует»: архив по переменной с другим именем (не PUBLIC_BRANCH).
  * «срез читает только cut_slice»: чтение sha в переменную на одной строке и укладка в срез на
    другой — ловит перекрёст, но только у названных потребителей.
  * перекрёст прошлого выпуска: ловушки не разводят правило (а) отдельно — локальный тег стоит на
    коммите, который отсекают и (а), и (в); забытое (а) при живом (в) пройдёт.
  * перекрёст среза: публикация с правилом «последняя строка любого события, кроме train.day»
    — ловушка train.skip без пары не стоит.
  * пятый потребитель, не названный здесь, судится только разбором.

План мутаций (ставятся вместе с кодом, harness/config/probe-mutations.yaml): в release_tags.py
снять проверку удалённого, предка ветки, VERSION, сортировку по номеру; в train_journal.cut_slice
— фильтр событий, фильтр «без_метки», проверку предка HEAD.

Корень — каталог над scripts/ этой пробы или HARNESS_TRAIN_SOURCE_ROOT (дверь мутаций копии).
Прогон: python3 scripts/test_train_single_source.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("HARNESS_TRAIN_SOURCE_ROOT") or Path(__file__).resolve().parents[1])
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402
from stand import git_with  # noqa: E402

TAGS_LIB = SCRIPTS / "lib" / "release_tags.py"
JOURNAL_LIB = SCRIPTS / "lib" / "train_journal.py"
PUBLISH = SCRIPTS / "publish.sh"
TRAIN = SCRIPTS / "release-train.py"
VERSION = SCRIPTS / "version.py"
JOURNAL_NAME = "release-train.jsonl"
REMOTE, BRANCH = "jig", "master"

# Чтение тегов выпусков: describe, перечень, удалённый, for-each-ref. deploy-* — теги выката
# продукта (door_stages.sh), другое понятие; for-each-ref вместе с refs/heads — снимок всех ссылок
# для сверки аренды (ssylki_kopii в publish.sh), не выбор выпуска.
TAG_READS = re.compile(r'describe["\s,]+(-\S+["\s,]+)*--tags|ls-remote["\s,]+(-\S+["\s,]+)*--tags'
                       r'|\btag["\s,]+(--list|-l)\b|for-each-ref(?!.*refs/heads).*refs/tags')
BRANCH_TIP_TREE = re.compile(r"\barchive\b.*PUBLIC_BRANCH")
# Чтение среза: имя среза и источник (git rev-parse, поиск по журналу, строки журнала) в строке.
SLICE_NAMES = re.compile(r'TRAIN_SLICE_(PROJECT|PACKAGE)=|["\']срез_(проекта|пакета)["\']|train_journal_find\b.*срез_пакета')
SLICE_SOURCES = re.compile(r'rev-parse|train_journal_find|\brows\(')
CALLS_TAGS = re.compile(r"\brelease_tags\b")
CALLS_CUT = re.compile(r'\bcut_slice\b|train_journal\.py"?\s+cut\b')
SELFTEST_START = re.compile(r'^if \[ "\$\{1:-\}" = "--selftest" \]; then')
# Определения-потребители: файл, где есть одно из них, обязан звать общий модуль.
TAG_CONSUMERS = re.compile(r'^\s*(def (previous_release|прошлый_тег|release_steps)\(|(train_previous_release|lock_typical_copy)\(\) \{)')
CUT_CONSUMERS = re.compile(r'^\s*(def (journal_cut|carried)\(|(train_cut_slice|checklist_live)\(\) \{)')

checked = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global checked, failed
    checked += 1
    if not ok:
        failed += 1
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": {detail}"))


# ───────────────────────────── разбор исходников ─────────────────────────────

def product_sources() -> list[Path]:
    """Код харнеса; пробы (test_*) — свои подставные теги и срезы."""
    found = [*SCRIPTS.glob("*.py"), *SCRIPTS.glob("*.sh"), *(SCRIPTS / "lib").glob("*.py"),
             *(SCRIPTS / "lib").glob("*.sh"), *(ROOT / "harness" / "demons").glob("*.sh")]
    return sorted(p for p in found if not p.name.startswith("test_"))


def code_lines(path: Path) -> list[tuple[int, str]]:
    """Строки кода без комментариев; у publish.sh — без блока --selftest (до его «fi»)."""
    lines, in_selftest = [], False
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if SELFTEST_START.match(line):
            in_selftest = True
        if in_selftest:
            in_selftest = line != "fi"
            continue
        if line.lstrip().startswith("#"):
            continue
        lines.append((number, line))
    return lines


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def sites(pattern: re.Pattern, skip=lambda line: False) -> dict[Path, list[int]]:
    found = {}
    for path in product_sources():
        hits = [n for n, line in code_lines(path) if pattern.search(line) and not skip(line)]
        if hits:
            found[path] = hits
    return found


def slice_reads() -> dict[Path, list[int]]:
    found = {}
    for path in product_sources():
        hits = [n for n, line in code_lines(path) if SLICE_NAMES.search(line) and SLICE_SOURCES.search(line)]
        if hits:
            found[path] = hits
    return found


def listing(found: dict[Path, list[int]], allowed: Path) -> list[str]:
    return [f"{rel(p)}:{','.join(map(str, lines))}" for p, lines in found.items() if p != allowed]


def consumers_without(pattern: re.Pattern, calls: re.Pattern) -> tuple[list[str], list[str]]:
    """(файлы-потребители, из них не зовущие общий модуль); разрезанный файл — один потребитель с частями."""
    texts: dict[str, list[str]] = {}
    for path in product_sources():
        texts.setdefault(demon_parts.whole_of(rel(path)), []).extend(line for _, line in code_lines(path))
    users = [name for name, lines in texts.items() if any(map(pattern.search, lines))]
    return users, [name for name in users if not any(map(calls.search, texts[name]))]


def defined(name: str) -> list[str]:
    head = re.compile(rf"^\s*def {name}\(")
    return [f"{rel(p)}:{n}" for p in product_sources() for n, line in code_lines(p) if head.match(line)]


def parse_cases() -> None:
    tags = sites(TAG_READS, skip=lambda line: "deploy-" in line)
    check("разбор: чтения тегов найдены (пустой список — разбор ослеп)", bool(tags),
          f"в {ROOT} ни одной строки по TAG_READS")
    outside = listing(tags, TAGS_LIB)
    check("теги выпусков читает только scripts/lib/release_tags.py", not outside,
          f"своё чтение тегов у {len(outside)}: {', '.join(outside)}")
    tip = listing(sites(BRANCH_TIP_TREE), TAGS_LIB)
    check("старое дерево 6г — коммит выпуска, а не архив вершины публичной ветки", not tip,
          f"архив вершины ветки: {', '.join(tip)}")
    users, silent = consumers_without(TAG_CONSUMERS, CALLS_TAGS)
    check("разбор: потребители прошлого выпуска найдены", bool(users), "ни одного определения из TAG_CONSUMERS")
    check("каждый потребитель прошлого выпуска зовёт release_tags", not silent,
          f"без release_tags: {', '.join(silent)}")
    lib_def = defined("last_release")
    check("last_release определена ровно раз — в release_tags.py",
          len(lib_def) == 1 and lib_def[0].startswith(rel(TAGS_LIB) + ":"),
          f"определения: {lib_def or 'нет'}")

    reads = slice_reads()
    check("разбор: чтения среза найдены (пустой список — разбор ослеп)", bool(reads),
          f"в {ROOT} ни одной строки по SLICE_NAMES+SLICE_SOURCES")
    outside = listing(reads, JOURNAL_LIB)
    check("срез поезда читает только train_journal.cut_slice", not outside,
          f"своё чтение среза у {len(outside)}: {', '.join(outside)}")
    users, silent = consumers_without(CUT_CONSUMERS, CALLS_CUT)
    check("разбор: потребители среза найдены", bool(users), "ни одного определения из CUT_CONSUMERS")
    check("каждый потребитель среза зовёт cut_slice", not silent, f"без cut_slice: {', '.join(silent)}")
    cut_def = defined("cut_slice")
    check("cut_slice определена ровно раз — в lib/train_journal.py",
          len(cut_def) == 1 and cut_def[0].startswith(rel(JOURNAL_LIB) + ":"), f"определения: {cut_def or 'нет'}")


# ───────────────────────────── стенд ─────────────────────────────

git = git_with(env={"GIT_AUTHOR_NAME": "проба", "GIT_AUTHOR_EMAIL": "p@p", "GIT_COMMITTER_NAME": "проба",
                    "GIT_COMMITTER_EMAIL": "p@p", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"})


def commit(repo: Path, files: dict[str, str], subject: str, date: str, body: str = "") -> str:
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", subject, *(["-m", body] if body else []), date=date)
    return git(repo, "rev-parse", "HEAD")


def tag(repo: Path, name: str, ref: str, date: str) -> None:
    git(repo, "tag", "-a", name, "-m", f"релиз {name}", ref, date=date)


def release_stand(tmp: Path) -> dict:
    """Сборка с удалённым и ловушками; правильный прошлый выпуск — v0.10.0 на R2.

    master: R1 (v0.9.0) → H1 (ручной коммит: v0.11.0 — VERSION 0.9.0; v0.12.0 — только
    локальный) → R2 (v0.10.0 и позже чужой аннотированный backup-x) = вершина.
    side: S от R1 — заголовок выпуска и VERSION 9.9.9, тег v9.9.9 отправлен, ветки нет на master.
    Проект — один коммит раньше всех тегов (связь по времени у train_journal)."""
    remote, build, project = tmp / "удалённый.git", tmp / "сборка", tmp / "проект"
    subprocess.run(["git", "init", "-q", "--bare", "-b", BRANCH, str(remote)], check=True)
    for repo in (build, project):
        repo.mkdir()
        git(repo, "init", "-q", "-b", BRANCH)
    project_sha = commit(project, {"p": "проект"}, "проект", "2026-11-01T10:00:00+00:00")
    git(build, "remote", "add", REMOTE, str(remote))
    pkg1, pkg2, pkg9 = "a1a1a1a1a1a1", "b2b2b2b2b2b2", "c9c9c9c9c9c9"
    r1 = commit(build, {"VERSION": "0.9.0\n", "ВЫПУСК": "R1\n"}, f"версия от 2026-12-01, пакет {pkg1}",
                "2026-12-01T10:00:00+00:00", "версия v0.9.0")
    tag(build, "v0.9.0", r1, "2026-12-01T10:01:00+00:00")
    h1 = commit(build, {"ВЫПУСК": "H1\n"}, "правка руками", "2026-12-02T10:00:00+00:00")
    tag(build, "v0.11.0", h1, "2026-12-02T10:01:00+00:00")
    r2 = commit(build, {"VERSION": "0.10.0\n", "ВЫПУСК": "R2\n"}, f"версия от 2026-12-03, пакет {pkg2}",
                "2026-12-03T10:00:00+00:00", "версия v0.10.0")
    tag(build, "v0.10.0", r2, "2026-12-03T10:01:00+00:00")
    tag(build, "backup-x", r2, "2026-12-03T11:00:00+00:00")
    git(build, "switch", "-q", "-c", "side", r1)
    side = commit(build, {"VERSION": "9.9.9\n", "ВЫПУСК": "S\n"}, f"версия от 2026-12-04, пакет {pkg9}",
                  "2026-12-04T10:00:00+00:00", "версия v9.9.9")
    tag(build, "v9.9.9", side, "2026-12-04T10:01:00+00:00")
    git(build, "switch", "-q", BRANCH)
    git(build, "push", "-q", REMOTE, f"{BRANCH}:{BRANCH}", "v0.9.0", "v0.11.0", "v0.10.0", "backup-x", "v9.9.9")
    git(build, "tag", "-a", "v0.12.0", "-m", "не отправлен", h1, date="2026-12-03T12:00:00+00:00")
    git(build, "fetch", "-q", REMOTE)
    log = tmp / "журналы"
    log.mkdir()
    (log / JOURNAL_NAME).write_text("", encoding="utf-8")
    return {"build": build, "project": project, "log": log, "project_sha": project_sha,
            "want": {"тег": "v0.10.0", "коммит": r2, "пакет": pkg2, "дерево": "R2"}}


def slice_stand(tmp: Path) -> dict:
    """Пакет и проект с журналом поезда; правильный срез проекта у X — P1, у HEAD — PH.

    Журнал по X: train.step P1 (годная пара), затем train.cut «без_метки» P2, train.day P3 и
    train.skip P3 — пары, прочитанные без замка очереди. По HEAD: train.cut PH, по Y — строк нет."""
    package, project, log = tmp / "пакет", tmp / "проект-среза", tmp / "журналы-среза"
    for repo in (package, project):
        repo.mkdir()
        git(repo, "init", "-q", "-b", BRANCH)
    log.mkdir()
    p = [commit(project, {"p": str(n)}, f"проект {n}", f"2026-12-0{n}T10:00:00+00:00") for n in range(1, 6)]
    x = commit(package, {"f": "x"}, "пакет X", "2026-12-01T10:00:00+00:00")
    y = commit(package, {"f": "y"}, "пакет Y", "2026-12-02T10:00:00+00:00")
    head = commit(package, {"f": "h"}, "пакет H", "2026-12-03T10:00:00+00:00")
    git(package, "switch", "-q", "-c", "side", x)
    stray = commit(package, {"f": "s"}, "пакет мимо истории", "2026-12-04T10:00:00+00:00")
    git(package, "switch", "-q", BRANCH)

    def row(event: str, project_sha: str, package_sha: str, **extra) -> str:
        return json.dumps({"ts": "2026-12-05T10:00:00+05:00", "event": event, "src": "scripts/release-train.py",
                           "data": {"срез_проекта": project_sha, "срез_пакета": package_sha, **extra}},
                          ensure_ascii=False)
    rows = [row("train.step", p[0], x, состояние="ворота зелёные"),
            "не json",
            row("train.cut", p[1], x, без_метки=True, прицепов=1),
            row("train.day", p[2], x, состояние=None, решение="не поехал", причина="замок"),
            row("train.skip", p[2], x, причина="пропуск: срез не изменился"),
            row("train.cut", p[3], head, без_метки=False, прицепов=1)]
    (log / JOURNAL_NAME).write_text("\n".join(rows) + "\n", encoding="utf-8")
    return {"package": package, "project": project, "log": log, "master": p[4],
            "x": x, "y": y, "head": head, "stray": stray, "p1": p[0], "ph": p[3]}


# ───────────────────────────── потребители ─────────────────────────────

def py(code: str, *args: str) -> tuple[int, str]:
    """Потребитель в своём процессе: модули грузятся из ROOT, чужие sys.modules не мешают."""
    done = subprocess.run([sys.executable, "-I", "-c", code, str(SCRIPTS), *args],
                          capture_output=True, text=True, timeout=120)
    out = done.stdout.strip().splitlines()
    return done.returncode, (out[-1] if out else f"rc={done.returncode} {done.stderr.strip()[-300:]}")


LOAD = """
import importlib.util, json, sys, types
from pathlib import Path
scripts = Path(sys.argv[1]); sys.path[:0] = [str(scripts / "lib"), str(scripts)]
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path); module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module); return module
"""


def bash_functions(path: Path, wanted: list[str]) -> str:
    """Определения функций publish.sh по имени и, следом, всех его функций, которые они зовут."""
    blocks, order = {}, []
    lines = demon_parts.text_at(path).splitlines()
    head = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(\) \{")
    i = 0
    while i < len(lines):
        found = head.match(lines[i])
        if not found:
            i += 1
            continue
        body, heredoc = [lines[i]], None
        single = lines[i].rstrip().endswith("}") and lines[i].count("{") == lines[i].count("}")
        i += 1
        while not single and i < len(lines):
            line = lines[i]
            body.append(line)
            i += 1
            if heredoc:
                heredoc = None if line.strip() == heredoc else heredoc
                continue
            opened = re.search(r"<<-?\s*'?([A-Za-z_]+)'?", line)
            if opened:
                heredoc = opened.group(1)
            elif line == "}":
                break
        blocks.setdefault(found.group(1), "\n".join(body))
    need, queue = [], list(wanted)
    while queue:
        name = queue.pop(0)
        if name in need or name not in blocks:
            continue
        need.append(name)
        queue += [other for other in blocks if other not in need and re.search(rf"\b{other}\b", blocks[name])]
    return "\n".join(blocks[name] for name in need)


def publish_call(env: dict, call: str, wanted: list[str]) -> tuple[int, str]:
    """Функции publish.sh по имени, с заглушками «говорить» и «судить типовую»; ответ — строка «=>»."""
    missing = [name for name in wanted if not re.search(rf"^{name}\(\) \{{", demon_parts.text_at(PUBLISH), re.M)]
    if missing:
        return 127, f"в publish.sh нет функций: {', '.join(missing)}"
    script = "\n".join(["set -uo pipefail", bash_functions(PUBLISH, wanted),
                        "say() { printf '%s\\n' \"$*\"; }",
                        "proverit_zapis_propuska() { return 1; }",
                        "typical_verdict() { cat \"$1/ВЫПУСК\"; }",
                        call])
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "SCRIPTS_REAL": str(SCRIPTS), "TRAIN_JOURNAL": JOURNAL_NAME,
                               "PUBLIC_REMOTE": REMOTE, "PUBLIC_BRANCH": BRANCH, **env})
    said = [line[2:].strip() for line in done.stdout.splitlines() if line.startswith("=>")]
    return done.returncode, (said[-1] if said else f"rc={done.returncode} {(done.stdout + done.stderr).strip()[-300:]}")


def release_answers(stand: dict) -> dict[str, str]:
    """Каждый потребитель «прошлого выпуска» → «тег|коммит или пакет»; ошибка — её текст."""
    build, project, log = str(stand["build"]), str(stand["project"]), str(stand["log"])
    answers = {}
    if TAGS_LIB.is_file():
        done = subprocess.run([sys.executable, "-I", str(TAGS_LIB), "last", build, REMOTE, BRANCH],
                              capture_output=True, text=True, timeout=60)
        answers["release_tags.py last"] = done.stdout.strip() or f"rc={done.returncode} {done.stderr.strip()[-200:]}"
    else:
        answers["release_tags.py last"] = f"модуля нет: {rel(TAGS_LIB)}"
    _, answers["train_journal.previous_release"] = py(LOAD + """
tj = load("train_journal", scripts / "lib" / "train_journal.py")
found = tj.previous_release(Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6])
print("нет" if found is None else f"{found['тег']}|пакет {found['срез_пакета']}")
""", str(stand["log"] / JOURNAL_NAME), project, build, REMOTE, BRANCH)
    _, answers["version.прошлый_тег"] = py(LOAD + """
version = load("version", scripts / "version.py")
try:
    found = version.прошлый_тег(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
except TypeError as error:
    print(f"не принимает ветку: {error}"); sys.exit(0)
print(f"{found}|пакет {version.хэш_пакета_релиза(Path(sys.argv[2]), found)}")
""", build, REMOTE, BRANCH)
    _, answers["publish.sh train_previous_release"] = publish_call(
        {"PUBLIC_BUILD_DIR": build, "PROJECT_DIR": project},
        f'train_previous_release "{log}" && echo "=> $TRAIN_PREV_TAG" || echo "=> нет"', ["train_previous_release"])
    _, answers["publish.sh lock_typical_copy (6г)"] = publish_call(
        {"LOG_DIR": log}, f'out=$(lock_typical_copy "{build}"); echo "=> ${{out##*· }}"', ["lock_typical_copy"])
    return answers


def release_cases(tmp: Path) -> None:
    stand = release_stand(tmp)
    want = stand["want"]
    answers = release_answers(stand)
    expected = {"release_tags.py last": f"{want['тег']}|{want['коммит']}|{want['пакет']}",
                "train_journal.previous_release": f"{want['тег']}|пакет {want['пакет']}",
                "version.прошлый_тег": f"{want['тег']}|пакет {want['пакет']}",
                "publish.sh train_previous_release": want["тег"],
                "publish.sh lock_typical_copy (6г)": want["дерево"]}
    for name, answer in answers.items():
        check(f"прошлый выпуск: {name} — {want['тег']} (не backup-x, не v0.11.0 без VERSION, "
              f"не v0.12.0 без удалённого, не v9.9.9 мимо ветки)", answer == expected[name],
              f"ответ «{answer}», ждали «{expected[name]}»")
    tags = {name: answer.split("|")[0] for name, answer in answers.items() if name != "publish.sh lock_typical_copy (6г)"}
    check("прошлый выпуск: все потребители называют один тег", len(set(tags.values())) == 1,
          "; ".join(f"{n} → {t}" for n, t in tags.items()))


def slice_answers(stand: dict, package_sha: str) -> dict[str, str]:
    """Каждый потребитель среза → «проект|пакет» или «ОТКАЗ»."""
    journal = stand["log"] / JOURNAL_NAME
    args = [str(journal), str(stand["project"]), str(stand["package"])]
    answers = {}
    if JOURNAL_LIB.is_file():
        done = subprocess.run([sys.executable, "-I", str(JOURNAL_LIB), "cut", *args,
                               *([package_sha] if package_sha else [])], capture_output=True, text=True, timeout=60)
        # Отказ — только словом «ОТКАЗ» и кодом 1: справка без команды cut (код 2) — не отказ.
        answers["train_journal.py cut"] = (
            done.stdout.strip() if done.returncode == 0
            else "ОТКАЗ" if done.returncode == 1 and "ОТКАЗ" in done.stdout + done.stderr
            else f"нет команды cut (rc={done.returncode})")
    now = {"срез_проекта": stand["master"], "срез_пакета": package_sha or stand["head"]}
    if package_sha != stand["stray"]:
        _, answers["release-train.journal_cut"] = py(LOAD + """
train = load("release_train", scripts / "release-train.py")
ctx = types.SimpleNamespace(journal=Path(sys.argv[2]), project=Path(sys.argv[3]), package=Path(sys.argv[4]),
                            log=Path(sys.argv[2]).parent)
cut = train.journal_cut(ctx, json.loads(sys.argv[5]))
print("ОТКАЗ" if cut is None else f"{cut['срез_проекта']}|{cut['срез_пакета']}")
""", *args, json.dumps(now))
    _, answers["publish.sh train_cut_slice"] = publish_call(
        {"PACKAGE_DIR": str(stand["package"]), "PROJECT_DIR": str(stand["project"])},
        f'TRAIN_SLICE_PROJECT="" TRAIN_SLICE_PACKAGE=""; if train_cut_slice "{stand["log"]}" "{package_sha}" > /dev/null; '
        'then echo "=> $TRAIN_SLICE_PROJECT|$TRAIN_SLICE_PACKAGE"; else echo "=> ОТКАЗ"; fi', ["train_cut_slice"])
    return answers


def unpushed_cases(tmp: Path) -> None:
    """След оборванной отправки: publish.sh снимает только местный тег вне опубликованной ветки
    без пары у удалённого; удалённый молчит — не снимается ничего."""
    build = release_stand(tmp)["build"]
    ahead = commit(build, {"ВЫПУСК": "R3\n"}, "не отправлен", "2026-12-05T10:00:00+00:00")
    tag(build, "v0.13.0", ahead, "2026-12-05T10:01:00+00:00")
    published = git(build, "rev-parse", f"{REMOTE}/{BRANCH}")
    before = set(git(build, "tag", "--list").split())

    def drop(remote: str) -> tuple[int, set]:
        rc, _ = publish_call({"PUBLIC_REMOTE": remote, "PUBLIC_BRANCH": BRANCH},
                             f'drop_unpushed_tags "{build}" "{published}"; echo "=> $?"', ["drop_unpushed_tags"])
        return rc, before - set(git(build, "tag", "--list").split())
    rc, gone = drop("нет-такого")
    check("неотправленный тег: удалённый молчит — не снято ничего", (rc, gone) == (0, set()), f"код {rc}, снято {gone}")
    rc, gone = drop(REMOTE)
    check("неотправленный тег: снят только v0.13.0 — v9.9.9 есть у удалённого, v0.12.0 на опубликованной ветке",
          (rc, gone) == (0, {"v0.13.0"}), f"код {rc}, снято {gone}")


def slice_cases(tmp: Path) -> None:
    stand = slice_stand(tmp)
    cases = [("довод X: пара из train.step, а не из train.cut «без_метки», train.day и train.skip",
              stand["x"], f"{stand['p1']}|{stand['x']}"),
             ("без довода (HEAD): пара из train.cut этого HEAD, а не master", "", f"{stand['ph']}|{stand['head']}"),
             ("довод Y без строк журнала: master", stand["y"], f"{stand['master']}|{stand['y']}"),
             ("довод мимо истории пакета: отказ", stand["stray"], "ОТКАЗ")]
    for name, package_sha, want in cases:
        answers = slice_answers(stand, package_sha)
        wrong = [f"{who} → «{said}»" for who, said in answers.items() if said != want]
        check(f"срез: {name}", not wrong and len(answers) >= 2, f"ждали «{want}»; " + "; ".join(wrong))


def main() -> int:
    print(f"пробы одного источника среза и прошлого выпуска: {ROOT}")
    parse_cases()
    with tempfile.TemporaryDirectory(prefix="train-source-probe-") as tmp:
        (Path(tmp) / "выпуск").mkdir()
        (Path(tmp) / "срез").mkdir()
        (Path(tmp) / "след").mkdir()
        release_cases(Path(tmp) / "выпуск")
        slice_cases(Path(tmp) / "срез")
        unpushed_cases(Path(tmp) / "след")
    print(f"итог: {checked - failed} из {checked} зелёные, красных {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
