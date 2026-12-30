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
import functools
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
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

# Код судей меняют чаще раза в сутки. Память другого кода сверять не с чем: сборка обязана сказать
# это и не сдвинуть срок сверки, иначе забытый вход не поймает никто.
recoded = json.loads(REMEMBERED.read_text(encoding="utf-8"))
recoded["code"][next(iter(recoded["code"]))] = "прежний код"
REMEMBERED.write_text(json.dumps(recoded, ensure_ascii=False), encoding="utf-8")
BEFORE_DUE = TOMORROW + board_memory.FULL_EVERY - timedelta(hours=1)
_, rejudged, memory = remembered_build(BEFORE_DUE)
with contextlib.redirect_stdout(io.StringIO()) as said:
    getattr(board_module, "report_divergence")(memory)
check(len(rejudged) == len(everyone) and "не состоялась" in said.getvalue(),
      "код судей сменился: судятся все, сборка говорит, что сверка не состоялась",
      f"код судей сменился: судили {len(rejudged)}, сказано {said.getvalue()!r}")
_, rejudged, _ = remembered_build(BEFORE_DUE)
check(rejudged == [], "до срока сверки память нового кода служит", f"до срока сверки судили {rejudged}")
poisoned = json.loads(REMEMBERED.read_text(encoding="utf-8"))
poisoned["cards"][next(mark for mark, snap in poisoned["cards"].items() if snap["id"] == "t.backlog")]["колонка"] = "не та"
REMEMBERED.write_text(json.dumps(poisoned, ensure_ascii=False), encoding="utf-8")
CHECKED = BEFORE_DUE + timedelta(hours=1)
_, rejudged, memory = remembered_build(CHECKED)
with contextlib.redirect_stdout(io.StringIO()) as said:
    getattr(board_module, "report_divergence")(memory)
check(memory.diverged() == ["t.backlog"] and f"сверено с памятью карточек {len(everyone)}" in said.getvalue(),
      "смена кода срок сверки не сдвинула: в срок сверено с настоящей памятью",
      f"после смены кода в срок судили {len(rejudged)}, расхождение {memory.diverged()}, сказано {said.getvalue()!r}")

# Индекс общий: чужой незакоммиченный файл карточке не принадлежит, а память хранила бы ответ о нём сутки.
LATE = {"started": "2026-11-10"}     # шаг «безопасность» включён позже дат стенда
rewrite_map("t.test1", when=LATE)
remembered_build(CHECKED)
put("Dockerfile", "FROM base:latest\n")
git_root("add", "-f", "Dockerfile")
put(".tasks/t.test1/план.md", "план при чужом индексе\n")
crowded, rejudged, _ = remembered_build(CHECKED)
security = next((s for t in crowded["задачи"] if t["id"] == "t.test1" for s in t["шаги"] if s["шаг"] == "безопасность"), None)
check("t.test1" in rejudged and security is not None and security["есть"] is True,
      "чужой файл в индексе шага «безопасность» не красит", f"чужой файл в индексе: судили {rejudged}, шаг {security}")
git_root("rm", "-q", "--cached", "Dockerfile")
(ROOT / "Dockerfile").unlink()
built, _, _ = remembered_build(CHECKED)
check(same_as_plain(built, CHECKED), "индекс опустел — доска с памятью = доске без неё",
      "ответ о чужом индексе остался в памяти карточки")
os.environ["AUTOMATION_LEVEL"] = "partial"

# Задачу в работе ждёт закрывающий коммит: мерка истории обещала бы «закрыть в test» над устаревшей бумагой.
real_debts, asked = getattr(judge, "беды_в_двух_корнях"), {}
setattr(judge, "беды_в_двух_корнях", lambda card_data, *args, **kwargs: (
    asked.setdefault(card_data["id"], set()).add((kwargs.get("staged"), kwargs.get("closing", False)))
    or real_debts(card_data, *args, **kwargs)))
getattr(board_module, "build")(MAP_PATH, judge, NOW)
setattr(judge, "беды_в_двух_корнях", real_debts)
check((False, True) in asked["t.debt2"] and asked["t.test1"] == {(False, False)},
      "задача в работе судится меркой закрытия, закрытая — своей историей", f"мерки: {asked['t.debt2']}, {asked['t.test1']}")

# «Входы без изменений» решает inputs_fingerprint: вход, которого он не видит, держит доску сутки.
print("── входы суда и отпечаток доски ──")
PRODUCT = TMP / "product"
PRODUCT.mkdir()
git_product = functools.partial(stand_git, PRODUCT)
git_product("init", "-q")
git_product("commit", "-q", "--allow-empty", "-m", "база")
plain_conf = HARNESS_CONF.read_text(encoding="utf-8")
HARNESS_CONF.write_text(plain_conf.replace('PRODUCT_REPO=""', f'PRODUCT_REPO="{PRODUCT}"'), encoding="utf-8")
product_spec = PRODUCT / "docs" / "specs" / "t-product.md"


def product_commit() -> None:
    git_product("add", "-A")
    git_product("commit", "-qm", "спека\n\nDev-Map: t.product")


def append(path: Path) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n")


inputs_mark = getattr(board_module, "inputs_fingerprint")
mark = inputs_mark(ROOT)
check(mark == inputs_mark(ROOT), "входы те же — отпечаток доски тот же", "отпечаток доски плавает без смены входов")
for what, act in (
        ("бумага продукта написана", lambda: (product_spec.parent.mkdir(parents=True), product_spec.write_text("а", encoding="utf-8"))),
        ("бумага продукта закоммичена", product_commit),
        ("паспорт установки", lambda: INSTALL_CONF.write_text(
            INSTALL_CONF.read_text(encoding="utf-8") + "# правка\n", encoding="utf-8")),
        ("ключ в каталоге секретов", lambda: (SECRETS / "second_key").write_text("не-секрет-образец-второй", encoding="utf-8")),
        *((f"журнал {name}", functools.partial(append, LOGS / name)) for name in board_memory.APPROVAL_JOURNALS)):
    act()
    before, mark = mark, inputs_mark(ROOT)
    check(mark != before, f"{what} — отпечаток доски другой", f"{what}, а отпечаток доски прежний — доска застынет")

# Перечень входов берётся не по памяти: сборка записывает, какие файлы вне репозиториев судьи открыли
# на самом деле. Новый источник у судьи краснит пробу, пока его не внесут в отпечаток.
put("Dockerfile", "FROM base:latest\n")
commit_all("образ\n\nDev-Map: t.debt2", "Dockerfile")
rewrite_map("t.debt2", when=LATE)
put(".tasks/t.debt2/безопасность.yaml", "code_fingerprint: aaa\n")
DERIVED = (LOGS / "cache", LOGS / "security-fingerprints.json", LOGS / "pipeline-numstat.json")  # считаются из истории git
opened = set()
tracing = [True]


def trace(event: str, args: tuple) -> None:
    reads = event in ("os.listdir", "os.scandir") or event == "open" and "r" in (args[1] or "")
    if tracing and reads and isinstance(args[0], (str, Path)):
        opened.add(Path(args[0]))


# Право судят по паспорту машины, мимо окружения: в стенде машина — он сам.
board_config = sys.modules["config"]
real_machine = getattr(board_config, "корень_машины")
setattr(board_config, "корень_машины", lambda: str(TMP))
sys.addaudithook(trace)
try:
    getattr(board_module, "build")(MAP_PATH, judge, NOW)
    getattr(judge, "_ЦЕНА").признаки_задачи("t.debt2", ROOT)
finally:
    tracing.clear()
    setattr(board_config, "корень_машины", real_machine)
known = {*getattr(board_module, "outside_inputs")(LOGS), *map(Path, getattr(board_module, "config_files")()), SECRETS}
outside = {path for path in opened if path.is_relative_to(TMP) or str(path).startswith(("/var/", "/etc/harness"))}
outside = {path for path in outside if not any(path.is_relative_to(place) for place in (ROOT, PRODUCT, HERE.parent, *DERIVED))}
unseen = sorted(str(path) for path in outside if path not in known and path.parent not in known)
reached = {path.name for path in outside}
check({"consent-buttons.jsonl", "consent-requests.jsonl", "согласие.json", "artifact-seals.jsonl", "inbox"} <= reached,
      f"посылка: суд открыл {len(outside)} путей вне репозиториев", f"посылка: до журналов суд не дошёл, открыл {sorted(reached)}")
check(not unseen, "каждый открытый судом файл вне репозиториев есть в отпечатке", f"входы суда мимо отпечатка: {unseen}")
HARNESS_CONF.write_text(plain_conf, encoding="utf-8")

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

# Молчание git под нагрузкой — не ответ: ни память карточки, ни «входы без изменений» хранить его не вправе.
print("── чтение не ответило ──")
import task_history  # noqa: E402

# Оба вопроса задаёт только проба: сбой достаётся одной карточке.
GIT_QUESTION, NET_QUESTION = "HEAD~0", "аудит-пробы"


def reading_snapshot(card_data, *args):
    known = real_snapshot_of(card_data, *args)
    if card_data["id"] == "t.plan":
        git_said = task_history.read_git(ROOT, "rev-parse", GIT_QUESTION)
        net_said = subprocess.run(["true", NET_QUESTION], capture_output=True).returncode == 0
        known["колонка"] = "ответ есть" if git_said and net_said else "не прочитано"
    return known


def timed_out(args):
    raise subprocess.TimeoutExpired(args, 1)


def ended(code: int):
    return lambda args: subprocess.CompletedProcess(args, code, "", "")


@contextlib.contextmanager
def failing_run(asked, fail):
    """Запуск, в чьих доводах есть `asked`, кончается сбоем `fail`; прочие живые."""
    setattr(subprocess, "run", lambda args, *rest, **kwargs:
            fail(args) if asked in args else real_subprocess_run(args, *rest, **kwargs))
    try:
        yield
    finally:
        setattr(subprocess, "run", real_subprocess_run)


def main_column() -> str:
    """Колонка t.plan на доске после очередной сборки."""
    with contextlib.redirect_stdout(io.StringIO()):
        getattr(board_module, "main")()
    return next(t["колонка"] for t in json.loads(crash_target.read_text(encoding="utf-8"))["задачи"] if t["id"] == "t.plan")


setattr(board_module, "snapshot_of", reading_snapshot)
for what, question, fail in (("вышло время git", GIT_QUESTION, timed_out), ("git убит сигналом", GIT_QUESTION, ended(-9)),
                             ("сеть отказала", NET_QUESTION, ended(1))):
    rewrite_map("t.plan", title=what)
    with failing_run(question, fail):
        muted = main_column()
    answered = main_column()
    check((muted, answered) == ("не прочитано", "ответ есть"), f"{what}: следующая сборка судит карточку заново",
          f"{what}: на доске было «{muted}», следующая сборка показала «{answered}»")
setattr(board_module, "snapshot_of", real_snapshot_of)
with failing_run("status", timed_out):
    silent_marks = [inputs_mark(ROOT), inputs_mark(ROOT)]
check(silent_marks[0] != silent_marks[1], "git дважды промолчал о дереве — это не «входы без изменений»",
      "git дважды промолчал о дереве, а отпечаток доски один — правок дерева доска не увидит")

# Полная сборка идёт минуты, и слияние посреди неё меняет код судей: ответы дал прежний.
print("── код судей сменился посреди сборки ──")
real_code_root = getattr(board_memory, "ROOT")
judge_part = TMP / "code" / "judge_part.py"
judge_part.parent.mkdir()
setattr(board_memory, "ROOT", judge_part.parent)
try:
    for what, after, trusted in (("код тот же", "ANSWER = 1\n", True), ("код сменился", "ANSWER = 2\n", False)):
        judge_part.write_text("ANSWER = 1\n", encoding="utf-8")
        memory = board_memory.Memory(TMP / f"swapped-{trusted}.json", [], NOW)
        load("judge_part", judge_part)
        memory.put("отпечаток", {}, {"id": "t.plan"})
        judge_part.write_text(after, encoding="utf-8")
        memory.settle(None)
        memory.save()
        served = board_memory.Memory(memory.place, [], NOW).get("отпечаток") is not None
        check(served == trusted, f"{what}: память {'служит' if served else 'не служит'}",
              f"{what}: память {'выдала ответ прежнего кода за ответ нового' if served else 'негодна'}")
finally:
    setattr(board_memory, "ROOT", real_code_root)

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
