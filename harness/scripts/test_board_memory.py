#!/usr/bin/env python3
"""Проба памяти доски: судится только карточка, чьи входы сменились (`lib/board_memory.py`).

Цена ошибки — застывшая карточка: владелец видит старую стадию и решает по ней. Поэтому
каждый случай меняет один вход (карту, бумагу, коммит, журнал), называет, кого обязаны
судить заново, и сверяет доску с памятью и доску, собранную без неё. Здесь же — сбой
посреди сборки, суточная сверка и общие проходы с памятью (`lib/shared_passes.py`,
`lib/paper_versions.py`): их ответ обязан быть тем же, что у живого запуска.

Прогон:
    python3 scripts/test_board_memory.py
Последняя строка: «ДОСКА: путей N, неудач M»; код 0 — все пути зелёные.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import yaml  # noqa: E402
from board_stand import *  # noqa: E402,F403

NOW = datetime(2026, 10, 13, 12, 0)
real_subprocess_run = subprocess.run
board_module = load("build_board", HERE / "build-board.py")
judge, _ = make_judge(ROOT, FEATURES)


def comparable(snapshot) -> str:
    return json.dumps(snapshot, ensure_ascii=False, sort_keys=True)


# ── судится только изменившаяся карточка ─────────────────────────────────
# Полная сборка стоит минуты процессора, поэтому любой коммит не вправе пересобирать всё.
# Цена ошибки — застывшая карточка: каждый случай сверяет доску с памятью и доску без неё.
print("── судится только изменившаяся карточка ──")
import board_memory  # noqa: E402
import paper_versions  # noqa: E402
import shared_passes  # noqa: E402

REMEMBERED = TMP / "cards.json"
MEMORY_STORE = TMP / "memory-store"
real_snapshot_of = getattr(board_module, "snapshot_of")
judged_ids = []


def counting_snapshot(card_data, *args):
    judged_ids.append(card_data["id"])
    return real_snapshot_of(card_data, *args)


def remembered_build(now=NOW):
    """(доска, судимые карточки, память) сборки с памятью на диске."""
    judged_ids.clear()
    memory = board_memory.Memory(REMEMBERED, getattr(board_module, "config_files")(), now)
    setattr(board_module, "snapshot_of", counting_snapshot)
    try:
        built = getattr(board_module, "build")(MAP_PATH, judge, now, store=MEMORY_STORE, memory=memory)
    finally:
        setattr(board_module, "snapshot_of", real_snapshot_of)
    memory.save()
    return built, list(judged_ids), memory


def same_as_plain(built, now=NOW) -> bool:
    return comparable(built) == comparable(getattr(board_module, "build")(MAP_PATH, judge, now))


def rewrite_map(task_id: str, **fields) -> None:
    next(t for t in HARNESS_TASKS if t["id"] == task_id).update(fields)
    MAP_PATH.write_text(yaml.safe_dump(MAP, allow_unicode=True, sort_keys=False), encoding="utf-8")


def commit_all(message: str, *names: str) -> None:
    git_root("add", "-f", *names)
    git_root("commit", "-qm", message)


# На частичном уровне слово владельца о спеке ищется по всей карте и всем входящим: там
# карточки в работе судятся заново при любой их правке. Счёт «одна» — на полном.
os.environ["AUTOMATION_LEVEL"] = "full"
first, everyone, _ = remembered_build()
check(len(everyone) == len(first["задачи"]) and same_as_plain(first), f"первая сборка судит все {len(everyone)}",
      f"первая сборка судила {len(everyone)} из {len(first['задачи'])} или разошлась со сборкой без памяти")
again, repeated, _ = remembered_build()
check(repeated == [] and comparable(again) == comparable(first), "входы те же — не судится ни одна карточка",
      f"без изменений судили {repeated}")

for what, act, expected in (
        ("правка карточки в карте", lambda: rewrite_map("t.queued", title="другое имя"), ["t.queued"]),
        ("смена статуса", lambda: rewrite_map("t.plan", status="беклог"), ["t.plan"]),
        ("бумага переписана", lambda: put(".tasks/t.debt2/план.md", "план другой\n"), ["t.debt2"]),
        ("бумага удалена", lambda: (ROOT / "docs/specs/t-named.md").unlink(), ["t.named"]),
        ("пришёл файл в каталог review", lambda: put(".tasks/t.small/review/ревью-круг-1.md"), ["t.small"]),
        ("журнал задачи дописан", lambda: put(".tasks/t.test2/журнал.md", "строка\n"), ["t.test2"]),
        ("вызов скила задачи", lambda: (LOGS / "skills.jsonl").open("a", encoding="utf-8").write(
            json.dumps({"ts": "2026-10-12T09:00:00Z", "skill": "tdd", "task": "t.weird"}) + "\n"), ["t.weird"]),
        ("коммит с трейлером", lambda: (put("scripts/other.txt"), commit_all("правка\n\nDev-Map: t.fix", "scripts/other.txt")),
         ["t.fix"]),
        ("файл задачи правлен чужой задачей", lambda: (put("scripts/other.txt", "иначе\n"), commit_all(
            "чужая правка\n\nDev-Map: t.nodepth", "scripts/other.txt")), ["t.nodepth", "t.fix"]),
        ("коммит без задачи и карточки", lambda: (put("прочее.txt"), commit_all("прочее", "прочее.txt")), [])):
    act()
    built, rejudged, _ = remembered_build()
    check(sorted(rejudged) == sorted(expected) and same_as_plain(built),
          f"{what}: судили {rejudged or 'никого'}, доска = доске без памяти",
          f"{what}: судили {rejudged}, ждали {expected}; доска "
          f"{'совпала' if same_as_plain(built) else 'РАЗОШЛАСЬ'} с доской без памяти")

before_rows = yaml.safe_load((ROOT / MUTATION_TABLE).read_text(encoding="utf-8"))
before_rows["пробы"]["scripts/alien.txt"] = {"механизм": "scripts/alien-mechanism.txt", "мутация": "s/а/б/"}
put(MUTATION_TABLE, yaml.safe_dump(before_rows, allow_unicode=True))
_, rejudged, _ = remembered_build()
check(rejudged == [], "чужая запись таблицы мутаций карточек не трогает", f"чужая запись мутаций: судили {rejudged}")
before_rows["пробы"]["scripts/probe.txt"]["мутация"] = "s/а/в/"
put(MUTATION_TABLE, yaml.safe_dump(before_rows, allow_unicode=True))
built, rejudged, _ = remembered_build()
check(set(GREEN_PAPER_TASKS) <= set(rejudged) and same_as_plain(built),
      "своя запись таблицы мутаций сменилась — задачи механизма судятся заново", f"своя запись мутаций: судили {rejudged}")

# Дерево сменилось посреди сборки: ответ судили по смеси входов, помнить его нельзя.
put(".tasks/t.debt/план.md", "первый\n")
setattr(board_module, "snapshot_of", lambda card_data, *args: (
    real_snapshot_of(card_data, *args), put(".tasks/t.debt/план.md", "второй\n"))[0])
torn_memory = board_memory.Memory(REMEMBERED, getattr(board_module, "config_files")(), NOW)
getattr(board_module, "build")(MAP_PATH, judge, NOW, store=MEMORY_STORE, memory=torn_memory)
setattr(board_module, "snapshot_of", real_snapshot_of)
torn_memory.save()
put(".tasks/t.debt/план.md", "первый\n")
_, rejudged, _ = remembered_build()
check(rejudged == ["t.debt"], "бумага сменилась посреди сборки — карточка не запомнена",
      f"после смены посреди сборки судили {rejudged}, ждали ['t.debt']")

# Раз в сутки судится всё: забытый отпечатком вход иначе застыл бы навсегда.
poisoned = json.loads(REMEMBERED.read_text(encoding="utf-8"))
sick = next(mark for mark, snap in poisoned["cards"].items() if snap["id"] == "t.backlog")
poisoned["cards"][sick]["колонка"] = "не та"
REMEMBERED.write_text(json.dumps(poisoned, ensure_ascii=False), encoding="utf-8")
stale, rejudged, _ = remembered_build()
check(rejudged == [] and not same_as_plain(stale), "посылка: порченая память до срока отдаётся как есть",
      f"посылка не сложилась: судили {rejudged}")
TOMORROW = NOW + board_memory.FULL_EVERY
healed, rejudged, memory = remembered_build(TOMORROW)
check(len(rejudged) == len(healed["задачи"]) and same_as_plain(healed, TOMORROW),
      "через сутки судятся все, доска верна", f"через сутки судили {len(rejudged)}")
with contextlib.redirect_stdout(io.StringIO()) as said:
    getattr(board_module, "report_divergence")(memory)
event = (LOGS / "build-board.jsonl").read_text(encoding="utf-8") if (LOGS / "build-board.jsonl").exists() else ""
check(memory.diverged() == ["t.backlog"] and "board.diverged" in event and "t.backlog" in said.getvalue(),
      "расхождение названо событием и строкой журнала", f"расхождение: {memory.diverged()}, событие {event[:200]!r}")
_, rejudged, _ = remembered_build(TOMORROW)
check(rejudged == [], "после полной память верна", f"после полной судили {rejudged}")
os.environ["AUTOMATION_LEVEL"] = "partial"

# Сбой посреди сборки: доска и память остаются прежними целиком.
print("── сбой посреди сборки ──")
crash_target = PANEL / "board.json"
crash_memory = LOGS / "cache" / "build-board-cards.json"
setattr(judge, "КОРЕНЬ", ROOT)
setattr(board_module, "load_gate", lambda: judge)
with contextlib.redirect_stdout(io.StringIO()):
    getattr(board_module, "main")()
whole = (crash_target.read_bytes(), crash_memory.read_bytes())
rewrite_map("t.plan", title="после сбоя")
rewrite_map("t.done", title="после сбоя")


def failing_snapshot(card_data, *args):
    if card_data["id"] == "t.done":
        raise RuntimeError("обрыв")
    return real_snapshot_of(card_data, *args)


setattr(board_module, "snapshot_of", failing_snapshot)
try:
    getattr(board_module, "main")()
    path_bad("посылка: сборка не оборвалась")
except RuntimeError:
    check((crash_target.read_bytes(), crash_memory.read_bytes()) == whole, "доска и память прежние, байт в байт",
          "оборванная сборка тронула доску или память")
finally:
    setattr(board_module, "snapshot_of", real_snapshot_of)
with contextlib.redirect_stdout(io.StringIO()):
    getattr(board_module, "main")()
titles = {t["id"]: t["название"] for t in json.loads(crash_target.read_text(encoding="utf-8"))["задачи"]}
check(titles["t.plan"] == titles["t.done"] == "после сбоя", "следующая сборка довела обе карточки", f"{titles}")

# ── общие проходы с памятью = живые ──────────────────────────────────────
print("── общие проходы ──")
PASSES = TMP / "passes"
LOG_ARGS = ["git", "-C", str(ROOT), "log", "-c", "--name-only", "--no-renames", "--format=%x00%H%x00%h%x00%B%x00"]
SCAN_ARGS = ["bash", str(HERE / "check-secrets.sh"), str(ROOT)]
OPTIONS = {"capture_output": True, "text": True}


def pass_answers() -> tuple:
    """(вывод через память, вывод живьём, живые запуски) для истории и скана."""
    ran = []
    run = shared_passes.SharedPasses(PASSES, lambda args, **kw: ran.append(args) or real_subprocess_run(args, **kw)).run
    kept = [run(args, **OPTIONS).stdout for args in (LOG_ARGS, SCAN_ARGS)]
    live = [real_subprocess_run(args, **OPTIONS).stdout for args in (LOG_ARGS, SCAN_ARGS)]
    live[1] = "".join(row + "\n" for row in live[1].splitlines() if row.startswith("СЕКРЕТ? "))
    return kept, live, ran


pass_answers()
leak = "token = " + "a9f3k2x7q1"  # не-секрет: образец больного случая
for what, act, whole_history in (
        ("ничего", lambda: None, False),
        ("коммит с секретом", lambda: (put("scripts/leak.txt", leak + "\n"), commit_all("a", "scripts/leak.txt")), False),
        ("секрет убран", lambda: (put("scripts/leak.txt", "чисто\n"), commit_all("b", "scripts/leak.txt")), False),
        ("слияние", lambda: (git_root("checkout", "-q", "-b", "side", "HEAD~1"), put("side.txt"),
                             commit_all("c", "side.txt"), git_root("checkout", "-q", "-"),
                             git_root("merge", "-q", "--no-edit", "side")), True),
        ("история переписана", lambda: git_root("commit", "-q", "--amend", "-m", "иначе"), True)):
    act()
    kept, live, ran = pass_answers()
    # Дочитанное — диапазон «..», целиком — голый sha последним доводом.
    read_whole = any("log" in args and ".." not in args[-1] for args in ran)
    check(kept == live and read_whole == whole_history, f"{what}: история и скан те же, что живьём",
          f"{what}: история {'та же' if kept[0] == live[0] else 'ДРУГАЯ'}, скан {'тот же' if kept[1] == live[1] else 'ДРУГОЙ'}, "
          f"история целиком: {read_whole}, ждали {whole_history}")

# Печать бывает в ветке помощника: версия бумаги обязана найтись вне HEAD и пропасть с веткой.
PAPER = ".tasks/t.sealed/безопасность.yaml"


def paper_answers() -> tuple:
    paper_versions.use_store(PASSES)
    try:
        with paper_versions.run_cache_scope():
            kept = paper_versions.fingerprints(ROOT, PAPER)
    finally:
        paper_versions.use_store(None)
    return kept, paper_versions.fingerprints(ROOT, PAPER)


paper_answers()
main_branch = git_root("branch", "--show-current").strip()
git_root("checkout", "-q", "-b", "helper")
put(PAPER, "code_fingerprint: aaa\n")
commit_all("бумага", PAPER)
git_root("checkout", "-q", main_branch)
kept, live = paper_answers()
check(kept == live and list(kept.values()) == ["aaa"], "версия бумаги из ветки помощника найдена", f"{kept} / {live}")
git_root("branch", "-q", "-D", "helper")
kept, live = paper_answers()
check(kept == live == {}, "ветку удалили — её версии бумаги нет", f"{kept} / {live}")

finish()
