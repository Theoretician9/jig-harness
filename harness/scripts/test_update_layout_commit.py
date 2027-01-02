#!/usr/bin/env python3
"""Коммит укладки и отката: после постановки дерево копии чисто по путям харнеса.

Откуда. Постановки на копии sample-28 24.11 и 26.11.2026: раскладка писала файлы
харнеса в проект копии и ничего не коммитила, 117 файлов прошлой укладки лежали
незакоммиченными, и три проверки (в том числе главная «ворота выката») краснели сами
по себе. Спека задачи «обновление быстрее и проще» §5, ревью Н1, Н5; договор —
контракт Ф1 той же задачи (у копии карточки нет, связь — трейлер коммита).

Договор, под который пишется код (контракт Ф1):
  * `update.commit_layout(project, manifest, archive, message)` →
    `(ok, paths, edited, failure)`: `paths` — пути, отобранные правилом (при ok — закоммичены,
    при отказе — остались незакоммиченными), `edited` — пути описи, правленные копией;
  * отбор: пути описи (тело и «оставлено»), грязные в `git status`, у которых blob на диске
    равен blob тела описи, плюс `снят` журнала архива — удалением; чужое вне описи
    и сама опись не коммитятся; правленное копией — в `edited`, не в коммите;
  * коммит — только дверью `<project>/scripts/git-commit-locked.sh -F … -- <пути>`,
    хуки не обходятся;
  * в постановке: коммит укладки — после раскладки и ДО ворот после; после раскладки
    отката — коммит отката, история не переписывается; отказ коммита постановку не
    откатывает, итог называет причину и число, находка уходит в сеть с текстом отказа.

Стенд — свой каталог (mktemp): проект копии — свой git с хуком pre-commit, пакет —
свой git с двумя коммитами, паспорт и конфиг стенда, дверь находки — заглушка.
Раскладчик подменён: пишет файлы, опись и journal.tsv так, как их пишет дверь укладки.
Обновлятор и обёртка коммита берутся РЯДОМ с пробой: из копии дерева проба судит мутанта.

    python3 scripts/test_update_layout_commit.py      # 0 — падений 0, 1 — красная
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402
from stand import git_run_with  # noqa: E402
import test_update_layout_settings  # noqa: E402

# Проба идёт и из хука коммита: унаследованный индекс увёл бы git стенда в чужое дерево.
for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR",
            "HARNESS_COMMIT_LOCK_HELD", "PROJECT_DIR", "STATE_DIR", "TG_CHAT_ID", "TG_OWNER_ID",
            "HARNESS_STARTER"):
    os.environ.pop(key, None)

STAND = Path(tempfile.mkdtemp(prefix="proba-update-layout-commit-"))
LOGS = STAND / "журналы"
(LOGS / "locks").mkdir(parents=True)
PASSPORT = STAND / "install.conf"
# Имя продукта стенда: судья чистоты правок копии ищет его в правках пакета.
PRODUCT = "mojprodukt"
# Метка поддельного раскладчика: по ней проба находит его вывод в итоге и отчёте установки.
LAYOUT_MARK = "метка-раскладчика-упал-7f3"
# Свой словарь имён копии (ключ NAME_WORDS_LOCAL): каталога нет — обновлятор заводит его сам.
WORDS_LOCAL = STAND / "слой-копии" / "name-words.local.txt"
(STAND / "harness.conf").write_text(f'BACKUP_DIR="{STAND / "копии"}"\nPRODUCT_ALIASES="{PRODUCT}"\n'
                                    f'NAME_WORDS_LOCAL="{WORDS_LOCAL}"\n', encoding="utf-8")
FINDINGS = STAND / "находки.log"
FINDING_DOOR = STAND / "дверь-находки"
FINDING_DOOR.write_text(
    "#!/bin/bash\n"
    f'log="{FINDINGS}"\n'
    'printf "%s\\n" "$*" >> "$log"\n'
    # Протокол двери evolution-net.py: --находка <файл> печатает sha, --отправить <sha> шлёт.
    '[ "$1" = --находка ] && cat "$2" >> "$log"\n'
    'echo --- >> "$log"\n'
    'echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n', encoding="utf-8")
FINDING_DOOR.chmod(0o755)
os.environ.update(HARNESS_HOME=str(STAND), HARNESS_INSTALL_CONF=str(PASSPORT),
                  HARNESS_CONF=str(STAND / "harness.conf"), LOG_DIR=str(LOGS),
                  HARNESS_SELFTEST="1", HARNESS_TG_SEND="",
                  HARNESS_EVOLUTION_FINDING=str(FINDING_DOOR), HARNESS_COMMIT_LOCK_WAIT="30")

spec = importlib.util.spec_from_file_location("update_under_probe", HERE / "update.py")
update = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update)

WRAPPER = HERE / "git-commit-locked.sh"
HOOK_REFUSAL = "гейт библиотека_процессов: дрейф crontab копии"
FOREIGN = "dev-map.yaml"
# Свой файл копии внутри корня укладки, не из описи: отбор «по корням» вместо описи взял бы его.
OWN = "harness/own-copy.txt"
EDITED_BODY = "harness/edited-body.txt"
EDITED_KEPT = "harness/edited-kept.txt"
# Что правило обязано взять из сценария прямой раскладки: перекрытое, новое, снятое
# (удалением) и два догона прошлой укладки, которых этот прогон не касался.
SELECTED = sorted(["harness/a.txt", "harness/new.txt", "harness/old.txt",
                   "harness/lag.txt", "harness/lag2.txt"])
EDITED = sorted([EDITED_BODY, EDITED_KEPT])
ROLLBACK_PATHS = ["harness/a.txt", "harness/new.txt", "harness/old.txt"]
# Правки копии в пакете, которые валят гейты чистоты коммита укладки (письмо копии 09.12.2026:
# литерал продукта и id карточки своей карты в шапке пробы — откат после 92 мин ворот).
DOOR = "harness/scripts/door.sh"
NEW_DOOR = "harness/scripts/new-door.sh"
CARD = "cf.door-move"
# Свой файл из коммита пакета копии: в описи прежней версии, в проекте не закоммичен (CF 10.12.2026 —
# её scripts/test_mutprobe_run_tmp.sh; коммит отката взял его и встал на гейте имён).
OWN_PACKAGE = "harness/own-package-probe.sh"
# Словарь имён пакета: копия sample-29 дописала в него свои слова, и обновление стояло с 12.12.
ALLOWLIST = "harness/config/name-words-allowlist.txt"
BEFORE_EXTRA: dict = {}

cases = Cases()
check = cases.check


git = git_run_with(check=False, timeout=120, config=("core.quotepath=false",))


def blob(text: str) -> str:
    data = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def write(project: Path, rel: str, text: str) -> None:
    path = project / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# Версии файлов: «было» — закоммичено в проекте, «стало» — пакет новой версии.
COMMITTED = {"harness/a.txt": "a v1\n", "harness/old.txt": "old v1\n",
             "harness/lag2.txt": "lag2 v0\n", EDITED_BODY: "eb v1\n", EDITED_KEPT: "ek v1\n",
             FOREIGN: "задачи: []\n"}
LEFT_BY_PREVIOUS = {"harness/lag.txt": "lag v1\n", "harness/lag2.txt": "lag2 v1\n"}
LOCAL_EDIT = {EDITED_KEPT: "ek правка копии\n", FOREIGN: "задачи: [живая смена]\n", OWN: "своё\n"}


def passing_hook(marker: Path) -> str:
    return f'#!/bin/bash\necho прошёл >> "{marker}"\nexit 0\n'


# Хвост отказа хука: владельцу — только первая строка, хвост — в находку и итог (ревью Ф1 MINOR-3).
HOOK_TAIL = "деталь хука: последняя строка отказа"


def env_hook(marker: Path) -> str:
    """Хук пишет, каким коммит назван дверью: коммит отката несёт свой архив."""
    return f'#!/bin/bash\necho "откат=${{HARNESS_LAYOUT_ROLLBACK:-}}" >> "{marker}"\nexit 0\n'


def refusing_hook() -> str:
    return (f'#!/bin/bash\necho "{HOOK_REFUSAL}" >&2\necho "деталь хука: вторая строка" >&2\n'
            f'echo "{HOOK_TAIL}" >&2\nexit 1\n')


def manifest_text(body: dict, kept: dict) -> str:
    lines = ["# layout-manifest 2", "# пакет " + "c" * 40]
    lines += [f"{blob(text)}\tharness\t{rel}" for rel, text in sorted(body.items())]
    lines.append("# оставлено")
    lines += [f"{blob(text)}\tправлен здесь\t{rel}" for rel, text in sorted(kept.items())]
    return "\n".join(lines) + "\n"


def manifest_before() -> str:
    body = {"harness/a.txt": "a v1\n", "harness/old.txt": "old v1\n", **LEFT_BY_PREVIOUS,
            EDITED_BODY: "eb v1\n", **BEFORE_EXTRA}
    return manifest_text(body, {EDITED_KEPT: LOCAL_EDIT[EDITED_KEPT]})


def manifest_after() -> str:
    body = {"harness/a.txt": "a v2\n", "harness/new.txt": "new v2\n", **LEFT_BY_PREVIOUS,
            EDITED_BODY: "eb v1\n"}
    return manifest_text(body, {EDITED_KEPT: LOCAL_EDIT[EDITED_KEPT]})


def make_project(root: Path, hook: str) -> str:
    """Проект копии до постановки → sha первого коммита.

    Лежат незакоммиченными: два файла прошлой укладки, правка копии в файле «оставлено»
    и правка живой смены вне описи — ровно картина sample-28 24.11."""
    root.mkdir(parents=True)
    git(root, "init", "-q", ".")
    git(root, "config", "user.email", "проба@харнес")
    git(root, "config", "user.name", "проба")
    (root / "scripts").mkdir()
    shutil.copy2(WRAPPER, root / "scripts" / "git-commit-locked.sh")
    for rel, text in COMMITTED.items():
        write(root, rel, text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "начало")
    with open(root / ".git" / "info" / "exclude", "a", encoding="utf-8") as exclude:
        exclude.write("/.layout-manifest\n")
    hook_path = root / ".git" / "hooks" / "pre-commit"
    hook_path.write_text(hook, encoding="utf-8")
    hook_path.chmod(0o755)
    for rel, text in {**LEFT_BY_PREVIOUS, **LOCAL_EDIT}.items():
        write(root, rel, text)
    write(root, ".layout-manifest", manifest_before())
    return git(root, "rev-parse", "HEAD").stdout.strip()


def journal_line(*fields: str) -> str:
    return "\t".join(fields) + "\n"


def lay_forward(project: Path, archive: Path) -> None:
    """То, что пишет дверь укладки при обновлении: файлы, опись, journal.tsv."""
    archive.mkdir(parents=True, exist_ok=True)
    write(project, "harness/a.txt", "a v2\n")
    write(project, "harness/new.txt", "new v2\n")
    (project / "harness" / "old.txt").unlink(missing_ok=True)   # вторая укладка подряд
    # Правка копии уже после описи: на диске не то, что опись записала.
    write(project, EDITED_BODY, "eb правка после описи\n")
    write(project, ".layout-manifest", manifest_after())
    (archive / "journal.tsv").write_text(
        "# прогон 101 обновление план=6 перекрыть=1\n"
        + journal_line("перекрыт", blob("a v1\n"), blob("a v2\n"), "harness/a.txt")
        + journal_line("готово", "-", "-", "harness/a.txt")
        + journal_line("положен-новый", "-", blob("new v2\n"), "harness/new.txt")
        + journal_line("готово", "-", "-", "harness/new.txt")
        + journal_line("снят", blob("old v1\n"), "-", "harness/old.txt")
        + journal_line("готово", "-", "-", "harness/old.txt")
        + journal_line("итог", "-", "-", "3"), encoding="utf-8")


def lay_rollback(project: Path, archive: Path, forward: Path) -> None:
    """Раскладка отката: возвращает прежние файлы, снимает новый, опись — прежняя."""
    archive.mkdir(parents=True, exist_ok=True)
    write(project, "harness/a.txt", "a v1\n")
    write(project, "harness/old.txt", "old v1\n")
    (project / "harness" / "new.txt").unlink(missing_ok=True)   # повтор оборванного отката
    write(project, ".layout-manifest", manifest_before())
    (archive / "journal.tsv").write_text(
        f"# прогон 102 откат план=3 перекрыть=0 по={forward}\n"
        + journal_line("возвращён", blob("a v2\n"), blob("a v1\n"), "harness/a.txt")
        + journal_line("готово", "-", "-", "harness/a.txt")
        + journal_line("снят", blob("new v2\n"), "-", "harness/new.txt")
        + journal_line("готово", "-", "-", "harness/new.txt")
        + journal_line("возвращён", "-", blob("old v1\n"), "harness/old.txt")
        + journal_line("готово", "-", "-", "harness/old.txt")
        + journal_line("итог", "-", "-", "3"), encoding="utf-8")


def commit_layout(*args):
    """Зов функции договора; её нет или она упала — ответ, который не совпадёт ни с чем."""
    function = getattr(update, "commit_layout", None)
    if function is None:
        return ("нет функции update.commit_layout",) * 4
    try:
        ok, paths, edited, failure = function(*args)[:4]
        return ok, sorted(paths), sorted(edited), failure
    except Exception as trouble:  # noqa: BLE001 — любой сбой и есть находка
        return (f"исключение {type(trouble).__name__}: {trouble}",) * 4


def dirty(project: Path, paths: list) -> list:
    out = git(project, "status", "--porcelain", "--untracked-files=all", "--", *paths).stdout
    return [line[3:] for line in out.splitlines()]


def head_paths(project: Path) -> list:
    return sorted(git(project, "show", "--name-only", "--format=", "HEAD").stdout.split())


def head_subject(project: Path) -> str:
    return git(project, "log", "-1", "--format=%s").stdout.strip()


def is_ancestor(project: Path, sha: str) -> bool:
    return git(project, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0


def function_cases() -> None:
    print("— Ф1-а..г. коммит укладки: отбор путей правилом описи")
    project = STAND / "проект-функция"
    marker = STAND / "хук-прошёл"
    start = make_project(project, passing_hook(marker))
    archive = STAND / "архив-функция"
    lay_forward(project, archive)
    message = "Укладка харнеса aaaaaaa → bbbbbbb"
    ok, paths, edited, failure = commit_layout(project, project / ".layout-manifest", archive, message)
    check("а) коммит удался, отказа нет", (True, ""), (ok, failure))
    check("а) в коммите ровно отобранные пути", SELECTED, head_paths(project))
    check("а) функция назвала отобранные пути", SELECTED, paths)
    check("а) сообщение коммита — заданное", message,
          git(project, "log", "-1", "--format=%B").stdout.strip())
    check("а) после коммита по отобранным путям git status пуст", [], dirty(project, SELECTED))
    check("а) хук pre-commit прошёл (не --no-verify)", True, marker.is_file())
    check("а) коммит шёл дверью git-commit-locked.sh (её след в git-dir)", True,
          (project / ".git" / "harness-commit.lock.who").is_file())
    check("а) опись в коммит не идёт (граница §0 двери: info/exclude)", False,
          ".layout-manifest" in head_paths(project))
    check("б) догон: файлы прошлой укладки вне журнала закоммичены", True,
          {"harness/lag.txt", "harness/lag2.txt"} <= set(head_paths(project)))
    check("в) чужая правка и свой файл копии вне описи не в коммите", set(),
          {FOREIGN, OWN} & set(head_paths(project)))
    check("в) чужая правка и свой файл копии остались грязными", sorted([FOREIGN, OWN]),
          sorted(dirty(project, [FOREIGN, OWN])))
    check("г) правленные копией пути описи названы", EDITED, edited)
    check("г) правленные копией пути не в коммите и грязны", (False, EDITED),
          (bool(set(EDITED) & set(head_paths(project))), sorted(dirty(project, EDITED))))
    forward = git(project, "rev-parse", "HEAD").stdout.strip()

    print("— Ф1-д. коммит отката: новым коммитом, история цела")
    rollback = STAND / "архив-функция-откат"
    lay_rollback(project, rollback, archive)
    message = "Откат укладки bbbbbbb → aaaaaaa"
    ok, paths, _, failure = commit_layout(project, project / ".layout-manifest", rollback, message)
    check("д) коммит отката удался", (True, ""), (ok, failure))
    check("д) тема коммита отката", message, head_subject(project))
    check("д) коммит укладки — родитель отката (без переписи)", forward,
          git(project, "rev-parse", "HEAD^").stdout.strip())
    check("д) первый коммит проекта на месте", True, is_ancestor(project, start))
    check("д) пути отката чисты в git status", [], dirty(project, ROLLBACK_PATHS))
    check("д) в коммите отката — возвращённые и снятый", sorted(ROLLBACK_PATHS), head_paths(project))

    print("— Ф1-е. хук отказал: коммита нет, причина и число названы; догон следующей постановкой")
    project = STAND / "проект-отказ"
    start = make_project(project, refusing_hook())
    archive = STAND / "архив-отказ"
    lay_forward(project, archive)
    ok, paths, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                          "Укладка харнеса aaaaaaa → bbbbbbb")
    check("е) отказ хука — ok False", False, ok)
    check("е) отказ несёт текст хука", True, isinstance(failure, str) and HOOK_REFUSAL in failure)
    check("е) отобранные пути названы (их число — в итоге)", SELECTED, paths)
    check("е) коммита нет: HEAD прежний", start, git(project, "rev-parse", "HEAD").stdout.strip())
    check("е) чужая правка не застряла в индексе", [], git(project, "diff", "--cached", "--name-only",
                                                           "--", FOREIGN).stdout.split())
    # Следующая постановка: хук починен, её журнал этих путей не касается — догон по описи.
    (project / ".git" / "hooks" / "pre-commit").write_text(passing_hook(STAND / "хук-2"), encoding="utf-8")
    nothing = STAND / "архив-следующий"
    nothing.mkdir()
    (nothing / "journal.tsv").write_text("# прогон 103 обновление план=6 перекрыть=0\n"
                                         + journal_line("итог", "-", "-", "0"), encoding="utf-8")
    ok, paths, _, _ = commit_layout(project, project / ".layout-manifest", nothing,
                                    "Укладка харнеса bbbbbbb → ccccccc")
    # Архивы стенда не в форме имён двери: журналы прошлых прогонов не ищутся, снятие
    # прошлого догоняет случай Ф1-к на архивах с именами двери.
    listed = [rel for rel in SELECTED if rel != "harness/old.txt"]
    check("е) догон после отказа: следующая постановка закоммитила пути описи", (True, []),
          (ok, dirty(project, listed)))


def refusal_cases() -> None:
    """Ревью Ф1 MAJOR-1 и MAJOR-2: сбой чтения вывода git и отказ git — в failure, не исключением
    и не «коммитить нечего»."""
    print("— Ф1-ж. имя не в UTF-8 вне описи: коммит идёт, исключения нет")
    project = STAND / "проект-байты"
    make_project(project, passing_hook(STAND / "хук-байты"))
    # git status с core.quotepath=false отдаёт имя сырыми байтами — их и кладём.
    with open(os.path.join(os.fsencode(project), b"own-\xff.txt"), "wb") as handle:
        handle.write(b"own\n")
    archive = STAND / "архив-байты"
    lay_forward(project, archive)
    ok, paths, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                          "Укладка харнеса aaaaaaa → bbbbbbb")
    check("ж) имя не в UTF-8 вне описи: коммит удался", (True, ""), (ok, failure))
    check("ж) в коммите ровно отобранные пути", SELECTED, head_paths(project))

    print("— Ф1-з. хук печатает байты не в UTF-8 и отказывает: отказ словами, не исключение")
    project = STAND / "проект-хук-байты"
    make_project(project, f'#!/bin/bash\nprintf "\\xff {HOOK_REFUSAL}\\n" >&2\nexit 1\n')
    archive = STAND / "архив-хук-байты"
    lay_forward(project, archive)
    ok, paths, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                          "Укладка харнеса aaaaaaa → bbbbbbb")
    check("з) отказ хука с байтами — ok False", False, ok)
    check("з) отказ несёт текст хука", True, isinstance(failure, str) and HOOK_REFUSAL in failure)

    print("— Ф1-и. проект не git: отказ git status словами, не «коммитить нечего»")
    project = STAND / "проект-не-git"
    project.mkdir()
    write(project, ".layout-manifest", manifest_after())
    archive = STAND / "архив-не-git"
    archive.mkdir()
    ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                      "Укладка харнеса aaaaaaa → bbbbbbb")
    check("и) проект не git — ok False", False, ok)
    check("и) причина начинается с «git status»", True,
          isinstance(failure, str) and failure.startswith("git status"))


def commit_quietly(project: Path, files: dict) -> None:
    """Свой коммит стенда мимо хука проекта: хук здесь — предмет пробы, а не страж стенда."""
    for rel, text in files.items():
        write(project, rel, text)
    git(project, "add", "--", *files)
    git(project, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "своё копии")


def journal_file(archive: Path, *lines: str) -> None:
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "journal.tsv").write_text("# прогон 200 обновление план=1 перекрыть=0\n"
                                         + "".join(lines) + journal_line("итог", "-", "-", "0"),
                                         encoding="utf-8")


def review_minor_cases() -> None:
    """Ревью Ф1 MINOR-2, MINOR-4, MINOR-5: предел снимает всю группу, окружение git чистится,
    снятие прошлой укладки после отказа догоняется."""
    print("— Ф1-к. догон снятия прошлой укладки: по журналам архивов проекта, своё копии не берётся")
    root = STAND / "раскладка-догон"
    project = STAND / "проект-догон"
    make_project(project, refusing_hook())
    # Своё копии под путями, которые прошлые прогоны снимали: back.txt откат вернул,
    # own-tracked.txt копия завела заново своим содержимым. Обе копия удалила сама.
    commit_quietly(project, {"harness/back.txt": "back v1\n", "harness/own-tracked.txt": "своё v1\n"})
    journal_file(root / "стенд-20261129-000000-1",
                 journal_line("снят", blob("back v1\n"), "-", "harness/back.txt"),
                 journal_line("готово", "-", "-", "harness/back.txt"),
                 journal_line("снят", blob("харнес v0\n"), "-", "harness/own-tracked.txt"),
                 journal_line("готово", "-", "-", "harness/own-tracked.txt"))
    journal_file(root / "стенд-20261129-000000-1-откат",
                 journal_line("возвращён", "-", blob("back v1\n"), "harness/back.txt"),
                 journal_line("готово", "-", "-", "harness/back.txt"))
    # Чужой проект в том же каталоге архивов: его снятия к этому проекту не относятся.
    # «стенд-9-» по порядку имён ПОСЛЕ архивов «стенд-2026…»: иначе их «снят» перекрыл бы его.
    journal_file(root / "стенд-9-20261130-000001-1",
                 journal_line("снят", blob("своё v1\n"), "-", "harness/own-tracked.txt"),
                 journal_line("готово", "-", "-", "harness/own-tracked.txt"))
    (project / "harness" / "back.txt").unlink()
    (project / "harness" / "own-tracked.txt").unlink()
    failed_run = root / "стенд-20261130-000001-1"
    lay_forward(project, failed_run)
    ok, _, _, _ = commit_layout(project, project / ".layout-manifest", failed_run,
                                "Укладка харнеса aaaaaaa → bbbbbbb")
    check("к) стенд: прогон с отказом хука не закоммитил", False, ok)
    (project / ".git" / "hooks" / "pre-commit").write_text(passing_hook(STAND / "хук-догон"),
                                                           encoding="utf-8")
    next_run = root / "стенд-20261130-000002-1"
    journal_file(next_run)
    ok, paths, _, failure = commit_layout(project, project / ".layout-manifest", next_run,
                                          "Укладка харнеса bbbbbbb → ccccccc")
    check("к) следующая постановка: коммит удался", (True, ""), (ok, failure))
    check("к) снятое прогоном с отказом закоммичено удалением", (True, []),
          ("harness/old.txt" in head_paths(project), dirty(project, ["harness/old.txt"])))
    check("к) в коммите ровно отобранные пути (своё копии не взято)", SELECTED, head_paths(project))
    check("к) снятое и возвращённое откатом, удалённое копией, — грязно, не в коммите",
          ["harness/back.txt"], dirty(project, ["harness/back.txt"]))
    check("к) снятое прошлым прогоном, заведённое копией своим, — грязно, не в коммите",
          ["harness/own-tracked.txt"], dirty(project, ["harness/own-tracked.txt"]))

    print("— Ф1-л. зов с чужим GIT_INDEX_FILE: коммит в индекс проекта, чужой индекс не тронут")
    project = STAND / "проект-окружение"
    make_project(project, passing_hook(STAND / "хук-окружение"))
    archive = STAND / "архив-окружение"
    lay_forward(project, archive)
    foreign = STAND / "чужой-индекс"
    os.environ["GIT_INDEX_FILE"] = str(foreign)
    try:
        ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                          "Укладка харнеса aaaaaaa → bbbbbbb")
    finally:
        os.environ.pop("GIT_INDEX_FILE", None)
    check("л) коммит с чужим GIT_INDEX_FILE в окружении удался", (True, ""), (ok, failure))
    check("л) в коммите проекта ровно отобранные пути", SELECTED, head_paths(project))
    check("л) чужой индекс не создан", False, foreign.exists())

    print("— Ф1-м. предел времени: снята вся группа обёртки, коммит не лёг после слов об отказе")
    project = STAND / "проект-предел"
    pid_file = STAND / "хук-предел.pid"
    start = make_project(project, f'#!/bin/bash\necho $$ > "{pid_file}"\nsleep 20\nexit 0\n')
    archive = STAND / "архив-предел"
    lay_forward(project, archive)
    limit = update.LAYOUT_COMMIT_TIMEOUT_SEC
    update.LAYOUT_COMMIT_TIMEOUT_SEC = 2
    began = time.monotonic()
    try:
        ok, paths, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                              "Укладка харнеса aaaaaaa → bbbbbbb")
    finally:
        update.LAYOUT_COMMIT_TIMEOUT_SEC = limit
    spent = time.monotonic() - began
    check("м) предел: ответ не ждёт хука (меньше 15 с)", True, spent < 15 or round(spent))
    check("м) предел — ok False, причина словами, пути названы", (False, True, SELECTED),
          (ok, isinstance(failure, str) and "предел 2 с" in failure, paths))
    hook_pid = int(pid_file.read_text().strip()) if pid_file.is_file() else 0
    alive = hook_pid > 0
    for _ in range(50):
        try:
            os.kill(hook_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.1)
    check("м) хук копии снят вместе с обёрткой", False, alive)
    check("м) index.lock не остался", False, (project / ".git" / "index.lock").exists())
    check("м) коммит не лёг в историю после отказа", start,
          git(project, "rev-parse", "HEAD").stdout.strip())


# ── постановка целиком: где стоит коммит и что видит владелец ───────────────

def busy_index_git(fails: int) -> dict:
    """Окружение с git, у которого первые `fails` зовов `add` видят занятый index.lock:
    сессия копии (git status строки состояния) держит общий индекс миг. Снимок sample-35 09.12:
    отказ `add -N` молчал, и коммит говорил «pathspec … did not match» о новом файле выпуска."""
    door = Path(tempfile.mkdtemp(prefix="git-", dir=STAND))
    real = shutil.which("git")
    (door / "git").write_text(
        "#!/bin/bash\n"
        f'n=$(cat "{door}/n" 2>/dev/null || echo 0)\n'
        f'if [ "$1" = add ] && [ "$n" -lt {fails} ]; then echo $((n+1)) > "{door}/n"\n'
        "  echo \"fatal: Unable to create '.git/index.lock': File exists.\" >&2; exit 128; fi\n"
        f'exec "{real}" "$@"\n', encoding="utf-8")
    (door / "git").chmod(0o755)
    return {**os.environ, "PATH": f"{door}:{os.environ['PATH']}"}


def returned_edit_cases() -> None:
    """Правка копии, поверх которой укладка закоммитила файл выпуска: откат возвращает её на диск, а в
    историю — только ту, что лежала там до укладки."""
    print("— Ф1-у. откат: возвращённая правка копии коммитится, если до укладки была в истории")
    rel, edit, release = EDITED_KEPT, LOCAL_EDIT[EDITED_KEPT], "ek выпуск\n"
    for name, committed in (("закоммичена", True), ("не закоммичена", False)):
        project = STAND / f"проект-возврат-{committed}"
        make_project(project, passing_hook(STAND / f"хук-возврат-{committed}"))
        if committed:
            git(project, "commit", "-q", "-m", "правка копии", "--", rel)
        write(project, rel, release)
        git(project, "commit", "-q", "-m", "Укладка", "--", rel)
        write(project, rel, edit)
        back = STAND / f"архив-возврат-{committed}"
        back.mkdir()
        (back / "journal.tsv").write_text(
            "# прогон 103 откат план=1 перекрыть=0 по=/x\n"
            + journal_line("возвращён", blob(release), blob(edit), rel) + journal_line("готово", "-", "-", rel)
            + journal_line("итог", "-", "-", "1"), encoding="utf-8")
        done = update.commit_layout(project, project / ".layout-manifest", back, "Откат", rollback=True,
                                    only=lambda path: path == rel)
        check(f"у) правка до укладки {name}: в коммите отката {'есть' if committed else 'нет'}",
              (True, [rel] if committed else [], [] if committed else [rel]),
              (done.ok, done.paths, dirty(project, [rel])))
        check(f"у) правка до укладки {name}: на диске она", edit, (project / rel).read_text(encoding="utf-8"))


def settings_cases() -> None:
    test_update_layout_settings.run(sys.modules[__name__])


# Из чего self-prompt.py собирает карточки.
CARD_SOURCES = ("scripts/self-prompt.py", "scripts/lib", "harness/self", "harness/config/launch-policy.yaml")
# Прочие карточки политики собраны тем же зовом, в счёт случая не идут.
CARDS_BESIDE = {".claude/agents/harness-lead.md"}


def cards_and_lock_cases() -> None:
    """Письма копий 22.12: карточки помощников оставались грязными, index.lock соседа ронял коммит."""
    print("— Ф1-п. карточки помощников, пересобранные после раскладки, — в коммите укладки")
    project = STAND / "проект-карточки"
    make_project(project, passing_hook(STAND / "хук-карточки"))
    card, edited_card, own_card = (f".claude/agents/{name}.md" for name in
                                   ("harness-worker", "harness-explorer", "own-agent"))
    # Сборщик карточек и его источники — настоящие; строк о карточках раскладчик в опись не пишет.
    for rel in CARD_SOURCES:
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        source = HERE.parent / rel
        if source.is_dir():
            shutil.copytree(source, project / rel, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, project / rel)
    for rel in (card, edited_card, own_card):
        write(project, rel, "прежняя\n")
    git(project, "add", "-A", ".claude", *CARD_SOURCES)
    git(project, "commit", "-q", "-m", "карточки")
    archive = STAND / "архив-карточки"
    lay_forward(project, archive)
    built = subprocess.run([sys.executable, str(project / "scripts" / "self-prompt.py"), "--карточки",
                            "--в", str(project / ".claude" / "agents")], capture_output=True, text=True)
    check("п) условие: карточки стенда собраны", True, built.returncode in (0, 3) or built.stderr)
    edits = {edited_card: "правка копии поверх сборки\n", own_card: "своя карточка копии\n"}
    for rel, text in edits.items():
        write(project, rel, text)
    ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive, "Укладка с карточками")
    check("п) карточка харнеса в коммите; правленная копией и своя карточка копии — нет",
          (True, "", sorted([*SELECTED, card])),
          (ok, failure, [rel for rel in head_paths(project) if rel not in CARDS_BESIDE]))
    check("п) правки копии в карточках целы", edits,
          {rel: (project / rel).read_text(encoding="utf-8") for rel in edits})

    print("— Ф1-п2. дверь коммита укладки признаёт собранную карточку, правленную — нет")
    door_archive = STAND / "копии" / "раскладка" / "стенд-20261229-010203-7"
    shutil.copytree(archive, door_archive)
    git(project, "reset", "-q", "HEAD^")
    for rel, want in ((card, 0), (edited_card, 1)):
        git(project, "add", rel)
        judged = subprocess.run([sys.executable, str(HERE / "lib" / "layout_journal.py"), "--коммит-укладки",
                                 str(door_archive)], cwd=project, capture_output=True, text=True)
        check(f"п2) {rel}: код двери", (want, ""), (judged.returncode, judged.stderr))
        git(project, "reset", "-q")

    print("— Ф1-п3. откат: собранные прежней версией карточки — своим коммитом поверх коммита отката")
    commit_layout(project, project / ".layout-manifest", archive, "Укладка с карточками")
    laid = head_paths(project)
    # До сборки: карточка несёт значения паспорта, и сборка при коммите обязана дать те же байты.
    PASSPORT.write_text(f'PROJECT_NAME="стенд"\nPROJECT_DIR="{project}"\nLOG_DIR="{LOGS}"\n', encoding="utf-8")
    with open(project / "harness" / "self" / "roles" / "worker.md", "a", encoding="utf-8") as role:
        role.write("строка прежней версии\n")
    subprocess.run([sys.executable, str(project / "scripts" / "self-prompt.py"), "--карточки",
                    "--в", str(project / ".claude" / "agents")], capture_output=True, text=True)
    check("п3) условие: карточка разошлась с коммитом укладки", [card], dirty(project, [card]))
    back = STAND / "архив-карточки-откат"
    lay_rollback(project, back, archive)
    update._commit_rollback("b" * 40, "a" * 40, back, laid=laid)
    check("п3) два коммита: откат без карточек, карточки следом",
          ["Откат укладки bbbbbbb → aaaaaaa: карточки и документы", "Откат укладки bbbbbbb → aaaaaaa", "Укладка с карточками"],
          git(project, "log", "-3", "--format=%s").stdout.splitlines())
    check("п3) карточка чиста", [], dirty(project, [card]))

    print("— Ф1-р. index.lock соседа: коммит укладки повторяется, а не отказывает")
    project = STAND / "проект-замок"
    make_project(project, passing_hook(STAND / "хук-замок"))
    archive = STAND / "архив-замок"
    lay_forward(project, archive)
    # Обёртка стенда отказывает словами git, пока сосед «держит» индекс: два раза.
    wrapper = project / "scripts" / "git-commit-locked.sh"
    real = project / ".git" / "real-wrapper.sh"
    shutil.copy2(wrapper, real)
    git(project, "update-index", "--assume-unchanged", "scripts/git-commit-locked.sh")
    wrapper.write_text(f'n=$(cat "{STAND}/замок-счёт" 2>/dev/null || echo 0)\n'
                       f'if [ "$n" -lt 2 ]; then echo $((n+1)) > "{STAND}/замок-счёт"; '
                       "echo \"fatal: Unable to create '.git/index.lock': File exists.\" >&2; exit 128; fi\n"
                       f'exec bash "{real}" "$@"\n', encoding="utf-8")
    ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive, "Укладка под замком")
    check("р) замок отпущен — коммит лёг", (True, ""), (ok, failure))

    print("— Ф1-с. настоящий index.lock соседа держится 8 с: add -N ждёт, чужой замок цел до соседа")
    project = STAND / "проект-замок-долгий"
    make_project(project, passing_hook(STAND / "хук-замок-долгий"))
    archive = STAND / "архив-замок-долгий"
    lay_forward(project, archive)
    lock = project / ".git" / "index.lock"
    lock.touch()
    started, freed = time.monotonic(), []

    def release() -> None:
        freed.append(lock.exists())
        lock.unlink(missing_ok=True)

    neighbour = threading.Timer(8, release)
    neighbour.start()
    ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive, "Укладка под долгим замком")
    waited = time.monotonic() - started
    neighbour.join()
    check("с) коммит лёг после соседа", (True, ""), (ok, failure))
    check("с) чужой замок не снят: дожил до своего хозяина", ([True], True), (freed, waited >= 8))
    check("с) новый файл выпуска в коммите", True, "harness/new.txt" in head_paths(project))


    for tag, freed_after in (("отпущен после срока", 14), ("не отпущен", None)):
        print(f"— Ф1-т. index.lock встал после add -N и пережил срок коммита: {tag}")
        project = STAND / f"проект-замок-после-{freed_after}"
        start = make_project(project, passing_hook(STAND / f"хук-замок-после-{freed_after}"))
        archive = STAND / f"архив-замок-после-{freed_after}"
        lay_forward(project, archive)
        wrapper = project / "scripts" / "git-commit-locked.sh"
        git(project, "update-index", "--assume-unchanged", "scripts/git-commit-locked.sh")
        lock = project / ".git" / "index.lock"
        wrapper.write_text(f'touch "{lock}"\n'
                           "echo \"fatal: Unable to create '.git/index.lock': File exists.\" >&2; exit 128\n",
                           encoding="utf-8")
        limit, update.INDEX_LOCK_WAIT_SEC = update.INDEX_LOCK_WAIT_SEC, 10 if freed_after else 2
        neighbour = threading.Timer(freed_after or 0, lambda: lock.unlink(missing_ok=True))
        if freed_after:
            neighbour.start()
        try:
            ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive, "Укладка под замком")
        finally:
            update.INDEX_LOCK_WAIT_SEC = limit
            neighbour.cancel()
        check(f"т) {tag}: отказ, HEAD прежний, файл цел", (False, start, "new v2\n"),
              (ok, git(project, "rev-parse", "HEAD").stdout.strip(),
               (project / "harness/new.txt").read_text(encoding="utf-8")))
        staged = git(project, "ls-files", "--stage", "--", "harness/new.txt").stdout.strip()
        if freed_after:
            check("т) отпущен: пустой заготовки в индексе нет", "", staged)
        else:
            check("т) не отпущен: чужой замок цел, отказ называет оставшуюся заготовку", (True, True, True),
                  (lock.exists(), bool(staged), "заготовк" in failure and "harness/new.txt" in failure))


def busy_index_cases() -> None:
    print("— Ф1-н. общий индекс занят мигом: новый файл выпуска всё равно в коммите")
    project = STAND / "проект-индекс-занят"
    make_project(project, passing_hook(STAND / "хук-занят"))
    archive = STAND / "архив-занят"
    lay_forward(project, archive)
    saved = dict(os.environ)
    os.environ.update(busy_index_git(1))
    try:
        ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                          "Укладка харнеса aaaaaaa → bbbbbbb")
    finally:
        os.environ.clear()
        os.environ.update(saved)
    check("н) миг занятого индекса — коммит удался", (True, ""), (ok, failure))
    check("н) новый файл выпуска в коммите", True, "harness/new.txt" in head_paths(project))

    print("— Ф1-о. индекс занят всё время: отказ называет git add, не ложный pathspec")
    project = STAND / "проект-индекс-занят-всегда"
    start = make_project(project, passing_hook(STAND / "хук-занят-всегда"))
    archive = STAND / "архив-занят-всегда"
    lay_forward(project, archive)
    os.environ.update(busy_index_git(99))
    limit = getattr(update, "INDEX_LOCK_WAIT_SEC", 0)
    update.INDEX_LOCK_WAIT_SEC = 3
    try:
        ok, _, _, failure = commit_layout(project, project / ".layout-manifest", archive,
                                          "Укладка харнеса aaaaaaa → bbbbbbb")
    finally:
        update.INDEX_LOCK_WAIT_SEC = limit
        os.environ.clear()
        os.environ.update(saved)
    check("о) отказ — ok False, HEAD прежний", (False, start),
          (ok, git(project, "rev-parse", "HEAD").stdout.strip()))
    check("о) причина — git add и index.lock, не pathspec", (True, False),
          (isinstance(failure, str) and "git add" in failure and "index.lock" in failure,
           isinstance(failure, str) and "pathspec" in failure))


def make_package(root: Path) -> tuple:
    """Пакет: master на прежнем, ветка «новая» на новом → (прежний, новый)."""
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "master", ".")
    git(root, "config", "user.email", "проба@харнес")
    git(root, "config", "user.name", "проба")
    write(root, "harness/правило.txt", "первая\n")
    write(root, ALLOWLIST, "# словарь пакета\nnginx\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "первый")
    old = git(root, "rev-parse", "HEAD").stdout.strip()
    git(root, "checkout", "-q", "-b", "новая")
    write(root, "harness/правило.txt", "вторая\n")
    git(root, "commit", "-q", "-am", "второй")
    new = git(root, "rev-parse", "HEAD").stdout.strip()
    git(root, "checkout", "-q", "master")
    return old, new


def stub_outer(new: str, archive: Path) -> None:
    """Всё вокруг раскладки отвечает «можно» и ничего живого не трогает."""
    update.спросить_обновления = lambda: {"есть новое": True, "коммит": new, "дата": "сегодня"}
    update._занят_выкат = lambda: False
    update.замок_раскладки = lambda: ""
    update._count_own_commits = lambda *_: 0
    update.разбор = lambda *_: {"не трогать": [], "расхождения": []}
    update._снять_копию = lambda каталог: STAND / "копия-пакета"
    update._вернуть_из_копии = lambda *_: None
    update._layout_archives = lambda: (archive, archive.with_name(archive.name + "-откат"))
    update.cold_paths_check = lambda *_: ""
    update.clear_rotation_request = lambda: None
    update._orphan_report = lambda *_: ("", [])
    update._ask_about_seed = lambda *_: None
    update.записать_версию = lambda *_: None


def install(name: str, hook: str, after: Counter, prepare=None, forward_ok: bool = True,
            forward=None) -> dict:
    """Одна постановка на свежем стенде → итог, сказанное, темы HEAD проекта при зовах ворот.

    `forward(archive)` — свой прямой прогон раскладки вместо подменного (итог раскладчика как есть)."""
    project, package = STAND / f"постановка-{name}" / "проект", STAND / f"постановка-{name}" / "пакет"
    start = make_project(project, hook)
    old, new = make_package(package)
    archive = STAND / "копии" / "раскладка" / f"стенд-{name}"
    PASSPORT.write_text(f'PROJECT_NAME="стенд"\nPROJECT_DIR="{project}"\nLOG_DIR="{LOGS}"\n',
                        encoding="utf-8")
    os.environ["HARNESS_STARTER"] = str(package)
    stub_outer(new, archive)
    if prepare is not None:
        prepare(project, package)
    FINDINGS.unlink(missing_ok=True)
    seen, told, restarts, lays = [], [], [], []

    def lay(archive=None, rollback_of=None):
        lays.append(archive)
        if forward is not None and rollback_of is None:   # раскладка легла и упала на середине
            lay_forward(project, archive)
            return forward(archive), []
        (lay_forward(project, archive) if rollback_of is None
         else lay_rollback(project, archive, rollback_of))
        return forward_ok or rollback_of is not None, []

    def gates(только=None):
        seen.append(head_subject(project))
        return Counter() if len(seen) == 1 else after
    try:
        result = update.поставить(разложить=lay, перезапустить=lambda: restarts.append(head_subject(project)),
                                  проверить=gates,
                                  сказать=told.append, спросить=lambda *_a, **_k: 1,
                                  сверить_корень=lambda: [])
    except Exception as trouble:  # noqa: BLE001 — падение постановки и есть находка
        result = {"исключение": f"{type(trouble).__name__}: {trouble}"}
    return {"итог": result, "сказано": " ".join(told), "зовы": seen, "проект": project, "разложить": lay,
            "перезапуски": restarts, "раскладки": lays, "архив": archive,
            "пакет": package, "старт": start, "прежний": old, "новый": new,
            "находки": FINDINGS.read_text(encoding="utf-8") if FINDINGS.exists() else ""}


def install_cases() -> None:
    print("— П-а. постановка: коммит укладки до ворот после, дерево чисто")
    r = install("успех", passing_hook(STAND / "хук-успех"), Counter())
    forward_subject = f"Укладка харнеса {r['прежний'][:7]} → {r['новый'][:7]}"
    check("П-а) поставлено", True, r["итог"].get("поставлено"))
    check("П-а) ворота после видят уже закоммиченную укладку", forward_subject,
          r["зовы"][1] if len(r["зовы"]) > 1 else r["зовы"])
    check("П-а) по отобранным путям git status пуст", [], dirty(r["проект"], SELECTED))
    check("П-а) чужая правка вне описи осталась грязной", [FOREIGN], dirty(r["проект"], [FOREIGN]))
    check("П-г) правленный копией путь назван владельцу", True, EDITED_BODY in r["сказано"])

    print("— П-ж. откат по слову владельца: тот же коммит отката")
    forward = git(r["проект"], "rev-parse", "HEAD").stdout.strip()
    try:
        rolled = update.откатить_последнюю(разложить=r["разложить"], перезапустить=lambda: True,
                                           сказать=lambda *_: None)
    except Exception as trouble:  # noqa: BLE001 — падение отката и есть находка
        rolled = {"исключение": f"{type(trouble).__name__}: {trouble}"}
    check("П-ж) откат по слову удался", True, rolled.get("откат удался"))
    check("П-ж) тема коммита отката по слову",
          f"Откат укладки {r['новый'][:7]} → {r['прежний'][:7]}", head_subject(r["проект"]))
    check("П-ж) коммит укладки — родитель отката по слову", forward,
          git(r["проект"], "rev-parse", "HEAD^").stdout.strip())

    print("— П-д. откат: коммит отката поверх коммита укладки")
    marker = STAND / "хук-откат"
    r = install("откат", env_hook(marker), Counter({"сторож на деле": 1}))
    old7, new7 = r["прежний"][:7], r["новый"][:7]
    check("П-д) не поставлено (новая красная главной)", False, r["итог"].get("поставлено"))
    check("П-д) две последние темы: откат над укладкой",
          [f"Откат укладки {new7} → {old7}", f"Укладка харнеса {old7} → {new7}"],
          git(r["проект"], "log", "-2", "--format=%s").stdout.splitlines())
    check("П-д) история без переписи: первый коммит — предок HEAD", True,
          is_ancestor(r["проект"], r["старт"]))
    check("П-д) пути отката чисты", [], dirty(r["проект"], ROLLBACK_PATHS))
    check("П-д) перезапуск отката — до коммита отката (службы не ждут хуков на отвергнутом коде)",
          f"Укладка харнеса {old7} → {new7}", (r["перезапуски"] or ["перезапуска нет"])[-1])
    rollback_archive = r["архив"].with_name(r["архив"].name + "-откат")
    check("П-д) хук видит коммит отката по его архиву, коммит укладки — без него",
          ["откат=", f"откат={rollback_archive}"],
          marker.read_text(encoding="utf-8").splitlines() if marker.exists() else "хук не звался")

    print("— П-з. правки копии в пакете нечисты: отказ ДО ворот, с файлом и строкой")

    def dirty_package(project: Path, package: Path) -> None:
        write(package, DOOR, f"#!/bin/bash\necho {PRODUCT}\n")
        git(package, "add", DOOR)
        git(package, "commit", "-q", "-m", "свой коммит копии")
        write(package, DOOR, f"#!/bin/bash\necho {PRODUCT}\n# проба наборов, {CARD}\n")
        write(package, NEW_DOOR, f"# {PRODUCT.upper()} — новый файл копии\n")
        write(project, FOREIGN, f"задачи:\n- id: {CARD}\n")
    r = install("грязь", passing_hook(STAND / "хук-грязь"), Counter(), prepare=dirty_package)
    trouble = str(r["итог"].get("беда"))
    check("П-з) не поставлено", False, r["итог"].get("поставлено"))
    check("П-з) ворота не запускались", [], r["зовы"])
    check("П-з) раскладка не запускалась", [], r["раскладки"])
    check("П-з) литерал продукта своего коммита назван файлом и строкой", True,
          f"{DOOR}:2" in trouble and PRODUCT in trouble)
    check("П-з) id карточки незакоммиченной правки назван файлом и строкой", True,
          f"{DOOR}:3" in trouble and CARD in trouble)
    check("П-з) новый файл копии вне git тоже судится", True, f"{NEW_DOOR}:1" in trouble)
    check("П-з) владельцу сказано то же", True, f"{DOOR}:2" in r["сказано"])
    check("П-з) пакет не тронут: стоит на своём коммите", "свой коммит копии",
          git(r["пакет"], "log", "-1", "--format=%s").stdout.strip())

    print("— П-м. раскладчик снял обёртку сторожа копии: владелец копии узнаёт это из вести")
    talking = STAND / "пакет-говорящий-раскладчик"
    note = "обёртка сторожа снята с хуков и сохранена в harness_shelved_hooks: my-guard.sh"
    write(talking, "harness/razlozhit-harnes.sh", f"echo 'обычная строка раскладки'\necho '  .claude/settings.json: {note}'\n")

    def talking_layout(archive):
        real_package = update.пакет
        update.пакет = lambda: talking
        try:
            return update._launch_layout(archive=archive)
        finally:
            update.пакет = real_package
    r = install("обёртка", passing_hook(STAND / "хук-обёртка"), Counter(), forward=talking_layout)
    check("П-м) поставлено", (True, None), (r["итог"].get("поставлено"), r["итог"].get("исключение")))
    check("П-м) весть владельцу несёт строку раскладчика", True, note in r["сказано"])
    check("П-м) обычные строки раскладки в весть не идут", False, "обычная строка" in r["сказано"])

    print("— П-л. грязь — только слова копии в словаре имён пакета: перенесены в её словарь, постановка идёт")

    def own_words(project: Path, package: Path) -> None:
        WORDS_LOCAL.unlink(missing_ok=True)
        write(package, ALLOWLIST, f"# словарь пакета\nnginx\n{PRODUCT}\nzorvaxq  # своё слово копии\n")
    r = install("слова", passing_hook(STAND / "хук-слова"), Counter(), prepare=own_words)
    local = WORDS_LOCAL.read_text(encoding="utf-8").split() if WORDS_LOCAL.is_file() else []
    check("П-л) поставлено, отказа по чистоте нет", (True, None),
          (r["итог"].get("поставлено"), r["итог"].get("беда")))
    check("П-л) слова копии — в её словаре NAME_WORDS_LOCAL", (True, True),
          (PRODUCT in local, "zorvaxq" in local))
    check("П-л) слово пакета в словарь копии не уехало", False, "nginx" in local)
    check("П-л) в словаре пакета слов копии нет", False,
          PRODUCT in (r["пакет"] / ALLOWLIST).read_text(encoding="utf-8"))
    check("П-л) владельцу сказано, куда перенесены слова", True, str(WORDS_LOCAL) in r["сказано"])

    print("— П-м. словарь имён и другая грязь вместе: отказ, подсказка называет словарь копии")

    def mixed(project: Path, package: Path) -> None:
        WORDS_LOCAL.unlink(missing_ok=True)
        write(package, ALLOWLIST, f"# словарь пакета\nnginx\n{PRODUCT}\n")
        write(package, DOOR, f"#!/bin/bash\necho {PRODUCT}\n")
    r = install("слова-и-грязь", passing_hook(STAND / "хук-слова-и-грязь"), Counter(), prepare=mixed)
    check("П-м) не поставлено, ворота не запускались", (False, []), (r["итог"].get("поставлено"), r["зовы"]))
    check("П-м) подсказка: перенеси слова в словарь копии по пути", True,
          "NAME_WORDS_LOCAL" in str(r["итог"].get("беда")) and str(WORDS_LOCAL) in str(r["итог"].get("беда")))
    check("П-м) пакет не тронут: слова копии на месте, словарь копии не заведён", (True, False),
          (PRODUCT in (r["пакет"] / ALLOWLIST).read_text(encoding="utf-8"), WORDS_LOCAL.exists()))

    print("— П-е. хук копии отказал: постановка стоит, причина и число названы, находка ушла")
    r = install("отказ", refusing_hook(), Counter())
    new7 = r["новый"][:7]
    check("П-е) поставлено (отказ коммита не откатывает)", True, r["итог"].get("поставлено"))
    check("П-е) пакет на новой версии", r["новый"],
          git(r["пакет"], "rev-parse", "HEAD").stdout.strip())
    check("П-е) сказано: коммит укладки не удался", True, "Коммит укладки не удался" in r["сказано"])
    check("П-е) сказано: текст отказа хука", True, HOOK_REFUSAL in r["сказано"])
    check("П-е) сказано: число незакоммиченных", True,
          f"незакоммичено {len(SELECTED)}" in r["сказано"])
    check("П-е) итог несёт число незакоммиченных", len(SELECTED),
          (r["итог"].get("коммит укладки") or {}).get("незакоммичено"))
    check("П-е) находка в сеть о коммите укладки", True,
          f"# Коммит укладки {new7} не удался" in r["находки"])
    check("П-е) имя файла находки называет суть", True,
          re.search(rf"-update-{new7}-layout-commit-\d+-ok\.md", r["находки"]) is not None)
    check("П-е) находка несёт текст отказа хука", True, HOOK_REFUSAL in r["находки"])
    check("П-е) владельцу — первая строка отказа, хвоста хука в словах нет", False,
          HOOK_TAIL in r["сказано"])
    check("П-е) хвост хука — в находке и в итоге целиком", (True, True),
          (HOOK_TAIL in r["находки"], HOOK_TAIL in str((r["итог"].get("коммит укладки") or {}).get("беда"))))


    print("— П-и. раскладка не удалась: коммита укладки не было — нет и коммита отката")

    def own_package_file(project: Path, package: Path) -> None:
        BEFORE_EXTRA[OWN_PACKAGE] = "своя проба копии\n"
        write(project, OWN_PACKAGE, BEFORE_EXTRA[OWN_PACKAGE])
        write(project, ".layout-manifest", manifest_before())
    try:
        r = install("упала", passing_hook(STAND / "хук-упала"), Counter(), prepare=own_package_file,
                    forward_ok=False)
        refused = install("упала-гейт", refusing_hook(), Counter(), prepare=own_package_file,
                          forward_ok=False)
    finally:
        BEFORE_EXTRA.clear()
    check("П-и) не поставлено: раскладка не удалась", (False, True),
          (r["итог"].get("поставлено"), "раскладка пакета не удалась" in str(r["итог"].get("беда"))))
    check("П-и) HEAD проекта прежний: коммита отката нет", r["старт"],
          git(r["проект"], "rev-parse", "HEAD").stdout.strip())
    check("П-и) свой файл копии из её коммита пакета остался неотслеженным", [OWN_PACKAGE],
          dirty(r["проект"], [OWN_PACKAGE]))
    check("П-и) хук копии отказал бы — коммит отката не звался, отказа в словах нет", False,
          "Коммит отката не удался" in refused["сказано"])

    print("— П-к. раскладчик упал кодом 1: код и хвост его вывода — в итоге и в отчёте установки")
    # Откуда: отчёт копии sample-11 15.12 нёс только «раскладка пакета не удалась» —
    # ни кода, ни вывода раскладчика, причину отката по отчёту не найти.
    fake = STAND / "пакет-падающий-раскладчик"
    write(fake, "harness/razlozhit-harnes.sh",
          # Строки шума по ~220 байт: двадцать последних не влезли бы в предел хвоста.
          f'for i in $(seq 1 400); do echo "строка-шума-$i {"ш" * 100}"; done\n'
          f"echo '{LAYOUT_MARK}' >&2\nexit 1\n")

    def falling_layout(archive):
        real_package = update.пакет
        update.пакет = lambda: fake
        try:
            return update._launch_layout(archive=archive)
        finally:
            update.пакет = real_package
    r = install("раскладчик-1", passing_hook(STAND / "хук-раскладчик-1"), Counter(), forward=falling_layout)
    layout = r["итог"].get("раскладка") or {}
    check("П-к) постановка без исключения", None, r["итог"].get("исключение"))
    check("П-к) не поставлено, откат", (False, True), (r["итог"].get("поставлено"), bool(r["итог"].get("откат"))))
    check("П-к) итог несёт код раскладчика", 1, layout.get("код"))
    check("П-к) итог несёт метку из вывода раскладчика", True, LAYOUT_MARK in str(layout.get("хвост")))
    check("П-к) хвост ограничен по байтам", True,
          len(str(layout.get("хвост")).encode("utf-8")) <= getattr(update, "LAYOUT_TAIL_BYTES", 0))
    check("П-к) беда называет код раскладчика", True, "код 1" in str(r["итог"].get("беда")))
    FINDINGS.unlink(missing_ok=True)
    word = update._report_install(r["итог"], r["прежний"], [], 1)
    sent = FINDINGS.read_text(encoding="utf-8") if FINDINGS.exists() else ""
    check("П-к) отчёт установки ушёл в сеть", "", word)
    check("П-к) в отчёте установки — код и метка раскладчика", (True, True),
          ("код: 1" in sent, LAYOUT_MARK in sent))


# Хук-двойник гейта пайплайна: у рабочей копии wip всегда больше одной, трейлера у укладки нет —
# пропускает только честная дверь, причину пишет в файл (письмо sample-35 04.12).
def pipeline_hook(why_file: Path) -> str:
    return ('#!/bin/bash\n'
            'if [ -n "$HARNESS_PIPELINE_FORCE" ] && [ -n "$HARNESS_PIPELINE_WHY" ]; then\n'
            f'  printf "%s" "$HARNESS_PIPELINE_WHY" > "{why_file}"; exit 0\nfi\n'
            'echo "безопасность: задето классов 5, находок 0" >&2\n'
            'echo "[пайплайн] крупная работа, а задача не названа: карточек в статусе wip — 20" >&2\n'
            'echo "[pre-commit] GATE FAIL: пайплайн" >&2\n'
            'echo "[pre-commit] КОММИТ ОСТАНОВЛЕН: красных гейтов 1:" >&2\n'
            'echo "  - пайплайн" >&2\nexit 1\n')


# Отказ настоящих ворот: первая строка — сведения гейта «безопасность», отказал другой.
GATE_REFUSAL = ('#!/bin/bash\necho "безопасность: задето классов 5, находок 0" >&2\n'
                'echo "[pre-commit] GATE FAIL: библиотека_процессов" >&2\n'
                'echo "[pre-commit] КОММИТ ОСТАНОВЛЕН: красных гейтов 1:" >&2\n'
                'echo "  - библиотека_процессов" >&2\nexit 1\n')


def peer_letter_cases() -> None:
    """Письма sample-35 04.12 и 05.12 (разбор 07.12, строки 25 и 47): коммит укладки встал на гейте
    пайплайна, отказ назван «безопасностью», а новые файлы остались в индексе пустыми заготовками."""
    for key in ("HARNESS_PIPELINE_FORCE", "HARNESS_PIPELINE_WHY"):
        os.environ.pop(key, None)
    print("— П5-25а. коммит укладки идёт честной дверью пайплайна с причиной-укладкой")
    project = STAND / "проект-пайплайн"
    why = STAND / "причина-обхода"
    start = make_project(project, pipeline_hook(why))
    archive = STAND / "архив-пайплайн"
    lay_forward(project, archive)
    message = "Укладка харнеса aaaaaaa → bbbbbbb"
    ok, paths, _, failure = commit_layout(project, project / ".layout-manifest", archive, message)
    check("25а) гейт пайплайна (wip>1, без трейлера) пропустил укладку", (True, ""), (ok, failure))
    check("25а) коммит укладки лёг поверх начала", start,
          git(project, "rev-parse", "HEAD^").stdout.strip())
    check("25а) причина обхода называет укладку", message,
          why.read_text(encoding="utf-8") if why.is_file() else "причины нет")
    check("25а) дверь открыта только коммиту укладки, не всему процессу обновления", (None, None),
          (os.environ.get("HARNESS_PIPELINE_FORCE"), os.environ.get("HARNESS_PIPELINE_WHY")))

    print("— П5-25б. владельцу — имя отказавшего гейта, не первая строка вывода")
    project = STAND / "проект-гейт-отказ"
    make_project(project, GATE_REFUSAL)
    archive = STAND / "архив-гейт-отказ"
    lay_forward(project, archive)
    commit = update.commit_layout(project, project / ".layout-manifest", archive,
                                  "Укладка харнеса aaaaaaa → bbbbbbb")
    words = update._layout_commit_words(commit, "b" * 40, archive)
    check("25б) слова называют отказавший гейт", True, "библиотека_процессов" in words)
    check("25б) сведения гейта «безопасность» не выданы за отказ", False, "задето классов" in words)

    print("— П5-47. отказ коммита не оставляет новых файлов пустыми заготовками в индексе")
    new = "harness/new.txt"
    check("47) отказ — ok False", False, commit.ok)
    check("47) новый файл укладки не в индексе (ни заготовкой intent-to-add)", "",
          git(project, "ls-files", "--stage", "--", new).stdout.strip())
    check("47) новый файл укладки на диске цел", "new v2\n",
          (project / new).read_text(encoding="utf-8") if (project / new).is_file() else "нет файла")


def quarantine_cases() -> None:
    """Записи карантина обновление пишет ПОСЛЕ коммита укладки (копия sample-28 08.12): без своего
    коммита ворота по снимку их не видят, а грязный файл держит коммиты копии."""
    rel = "harness/config/gates-quarantine.yaml"
    card_door = STAND / "дверь-карточки"
    card_door.write_text("#!/bin/bash\n[ \"$1\" = --open ] && exit 0\necho 'заведена hr.alert-update-quarantine-abc1234'\n",
                         encoding="utf-8")
    card_door.chmod(0o755)
    own = "карантин: []\n# правка копии\n"

    def run(name: str, edit: bool, hook: str) -> dict:
        def prepare(project: Path, _package: Path) -> None:
            write(project, rel, "карантин: []\n")
            commit_quietly(project, {rel: "карантин: []\n"})
            if edit:
                write(project, rel, own)
            os.environ["HARNESS_GATES_QUARANTINE"] = str(project / rel)
        return install(name, hook, Counter({"прочая проверка": 1}), prepare=prepare)

    door_was = {key: os.environ.get(key) for key in ("HARNESS_ALERT_TASK", "HARNESS_GATES_QUARANTINE")}
    os.environ["HARNESS_ALERT_TASK"] = str(card_door)
    try:
        print("— К-а. новая красная ушла в карантин: файл закоммичен, дерево по нему чисто")
        r = run("карантин", False, passing_hook(STAND / "хук-карантин"))
        check("К-а) поставлено", True, r["итог"].get("поставлено"))
        check("К-а) запись в HEAD", True, "прочая проверка" in git(r["проект"], "show", f"HEAD:{rel}").stdout)
        check("К-а) файл карантина чист", [], dirty(r["проект"], [rel]))
        check("К-а) в коммите только карантин", [rel], head_paths(r["проект"]))

        print("— К-б. файл правлен копией до обновления и за время хвоста: своя запись в HEAD, правки — на диске")
        tail = update._хвост_после_s

        def edited_during_tail(*args, **kwargs):
            path = Path(os.environ["HARNESS_GATES_QUARANTINE"])
            path.write_text(path.read_text(encoding="utf-8") + "# правка за хвост\n", encoding="utf-8")
            return tail(*args, **kwargs)
        update._хвост_после_s = edited_during_tail
        try:
            r = run("карантин-правка", True, passing_hook(STAND / "хук-карантин-правка"))
        finally:
            update._хвост_после_s = tail
        head = git(r["проект"], "show", f"HEAD:{rel}").stdout
        disk = (r["проект"] / rel).read_text(encoding="utf-8")
        check("К-б) своя запись в HEAD", True, "прочая проверка" in head)
        check("К-б) правок копии в HEAD нет", False, "правка" in head)
        check("К-б) обе правки копии на диске", (True, True), ("# правка копии" in disk, "# правка за хвост" in disk))
        check("К-б) в общем индексе — то же, что в HEAD", "",
              git(r["проект"], "diff", "--cached", "--name-only", "--", rel).stdout)

        print("— К-в. хук отказал: следующая постановка догоняет, запись самой копии не берёт")
        r = run("карантин-отказ", False, refusing_hook())
        check("К-в) итог называет отказ", True, bool(r["итог"].get("коммит карантина")))
        check("К-в) отказ: записи в HEAD нет", False,
              "прочая проверка" in git(r["проект"], "show", f"HEAD:{rel}").stdout)
        (r["проект"] / ".git/hooks/pre-commit").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        with (r["проект"] / rel).open("a", encoding="utf-8") as handle:
            handle.write("".join(f'  - гейт: "{gate}"\n    карточка: copy.own\n    заведено: "2030-01-01"\n'
                                 f'    срок: "2030-01-05"\n    причина: {reason}\n' for gate, reason in
                                 (("своя", '"одной строкой"'), ("своя вторая", '"на двух\n      строках"'))))
        check("К-в) догон удался", "", update.commit_quarantine("f" * 40))
        head = git(r["проект"], "show", f"HEAD:{rel}").stdout
        check("К-в) в HEAD запись обновления, записи копии нет", (True, False),
              ("прочая проверка" in head, "copy.own" in head))
        subject = git(r["проект"], "rev-parse", "HEAD").stdout
        update.commit_quarantine("f" * 40)
        check("К-в) повтор без нового — коммита нет", subject, git(r["проект"], "rev-parse", "HEAD").stdout)

        print("— К-г. карантин в HEAD не той формы: беда одной строкой, не исключение")
        disk = (r["проект"] / rel).read_text(encoding="utf-8")
        for shape in ("- а\n", "карантин: [строка]\n", "карантин: [\n"):
            commit_quietly(r["проект"], {rel: shape})
            write(r["проект"], rel, disk)
            try:
                trouble = update.commit_quarantine("f" * 40)
            except Exception as error:  # noqa: BLE001 — исключение и есть находка
                trouble = f"исключение\n{error!r}"
            check(f"К-г) {shape!r}: названо одной строкой", (True, False), (trouble.startswith("коммит не"), "\n" in trouble))
    finally:
        for key, value in door_was.items():
            os.environ.pop(key, None) if value is None else os.environ.update({key: value})


def main() -> int:
    groups = (function_cases, refusal_cases, review_minor_cases, busy_index_cases, cards_and_lock_cases,
              returned_edit_cases, settings_cases, install_cases, peer_letter_cases, quarantine_cases)
    try:
        for group in groups:
            if not sys.argv[1:] or group.__name__ in sys.argv[1:]:
                group()
    finally:
        shutil.rmtree(STAND, ignore_errors=True)
    if cases.ok:
        print(f"падений 0 из {cases.paths} путей")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths} путей")
    return 1


if __name__ == "__main__":
    sys.exit(main())
