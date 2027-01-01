#!/usr/bin/env python3
"""Пробы П9 шагов 5 и 6 (docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П9) — до кода.

Шаг 5 — допуск поезда раз за ход. Полный суд допуска (выключатель, прибытие прошлого поезда,
слово «перезапусти поезд», «Стоп») за один ход идёт до пяти раз: release-train.py restart_moment
и train_consent.admit в depart, затем три зова deploy_guard.py с --поезд-согласие в publish.sh
(checklist_train_consent в чек-листе, PREFLIGHT_REFUSAL и REFUSAL после ворот), каждый со своим
ls-remote. Между первыми двумя и между двумя последними состояние не меняется — это дубли.
Между чек-листом и концом ворот идут минуты: «Стоп», сказанный за это время, обязан остановить
выход — это честный пересчёт, а не дубль; он судит только слова после первого суда.

Шаг 6 — один сигнал «очередь занята». Сейчас их три: замок merge-queue.lock (queue_lock),
каталоги заявок (release-train.py merge_queue_busy: заявки, взяты, держатся) и метка пачки
пачка-идёт.json с pid слиятеля. Они расходятся при мёртвом держателе (замок свободен, метка
с мёртвым pid, заявка в «взяты») и при одних удержанных заявках: поезд ждёт очередь, которую
никто не двигает, до `ждёт_очередь_мин` (60) с прибытия прошлого.

Договор (что проба ждёт от кода):
  * Полный суд допуска начинается с train_consent.arrival_moment — по нему проба считает суды.
    Ход поезда (release-train.py --ход и publish.sh за ним) судит допуск полностью ОДИН раз;
    кто судит позже, берёт итог первого и пересчитывает лишь «Стоп» после него.
  * В publish.sh не больше одного зова двери согласия, который судит допуск поезда
    (--поезд-согласие), считая зовы его функции.
  * scripts/lib/queue_lock.py: busy(log_dir) -> bool — единственный источник «очередь занята»:
    True — у замка живой держатель, лежит заявка или свежая отметка «готова» без отказа;
    мёртвый держатель, одни удержанные заявки и пустая очередь — False. Поезд (release-train.py
    filled) отвечает так же; `queue_lock.py who` и слиятель (merge-queue.py try_lock) судят один
    замок: лежащая заявка его не держит. Своих функций «занято» над очередью нет.

Корень проекта — каталог над scripts/ этой пробы (из копии дерева проба судит копию).
Прогон: python3 scripts/test_train_admission_once.py [--случай <имя>]
"""
from __future__ import annotations

import ast
import contextlib
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PUBLISH = SCRIPTS / "publish.sh"
QUEUE_LOCK = SCRIPTS / "lib" / "queue_lock.py"
FUNC_START = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(\)\s*\{")
FUNC_ONE_LINE = re.compile(r"\{ [^#].*;\s*\}\s*(#.*)?$")
DOOR = '"$SCRIPTS_REAL/deploy_guard.py"'
TRAIN_CONSENT_MARKS = ("--поезд-согласие", "TRAIN_GUARD_ARGS[@]")
COUNTER_ENV = "P9_ADMISSION_COUNT"
# Счётчик полного суда в копии train_consent.py: имя arrival_moment — часть договора.
COUNTER = """

# ── проба П9 шаг 5: счётчик полного суда допуска ──
import os as _p9_os
_p9_arrival_moment = arrival_moment


def arrival_moment(at, holder):
    with open(_p9_os.environ["P9_ADMISSION_COUNT"], "a", encoding="utf-8") as _p9_fh:
        _p9_fh.write(f"{_p9_os.getpid()}\\n")
    return _p9_arrival_moment(at, holder)
"""

checked = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global checked, failed
    checked += 1
    if not ok:
        failed += 1
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": {detail}"))


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ───────────────────── шаг 5: допуск раз за ход (стенд поезда) ─────────────────────

def counting_code(root: Path) -> Path:
    """Копия кода хода и замка 2 со счётчиком в train_consent.arrival_moment → release-train.py копии."""
    code = root / "код" / "scripts"
    code.mkdir(parents=True)
    # Все соседи, а не список: новый import в поезде или замке иначе ронял бы стенд, а не судился.
    for path in SCRIPTS.glob("*.py"):
        shutil.copy2(path, code / path.name)
    shutil.copytree(SCRIPTS / "lib", code / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    consent = code / "lib" / "train_consent.py"
    text = consent.read_text(encoding="utf-8")
    if "def arrival_moment(" not in text:
        raise RuntimeError("в train_consent.py нет arrival_moment — счётчику полного суда не на что встать")
    consent.write_text(text + COUNTER, encoding="utf-8")
    return code


def train_stand_module(root: Path):
    """Стенд test_release_train (GuardStand: ход + НАСТОЯЩИЙ замок 2) на копии со счётчиком."""
    code = counting_code(root)
    os.environ["HARNESS_RELEASE_TRAIN"] = str(code / "release-train.py")
    os.environ["DEPLOY_GUARD_UNDER_TEST"] = str(code / "deploy_guard.py")
    return load("p9_train_stand", code / "test_release_train.py")


def judged(counter: Path) -> int:
    return len(counter.read_text(encoding="utf-8").splitlines()) if counter.exists() else 0


def case_admission_once_per_run(root: Path) -> None:
    # Поломка, которую ловит: суд допуска в ходе и снова в замке 2 (сейчас 3: restart_moment,
    # admit в depart, admit в deploy_guard); счёт по pid называет, кто судил.
    # Поломка, которая оставит зелёной: второй суд своим кодом, минуя arrival_moment (договор
    # называет его входом суда); три зова двери в publish.sh — заглушка стенда зовёт замок 2
    # один раз, их ловит case_publish_one_admission_door.
    t = train_stand_module(root)
    counter = root / "суды.txt"
    os.environ[COUNTER_ENV] = str(counter)
    try:
        s = t.GuardStand(root, "допуск-раз")
        s.plan({"head": t.RELEASED, s.p2: t.RELEASED})
        code, out = s.go()
        check("допуск-раз: стенд жив — ход выпустил срез, замок 2 открыт",
              code == 0 and s.locks() == ["открыт"] and s.day().get("состояние") == 2,
              f"код {code}, замок {s.locks()}, train.day {s.day()}: {out[-300:]}")
        pids = counter.read_text(encoding="utf-8").split() if counter.exists() else []
        check("допуск-раз: ход с выездом судит допуск полностью один раз", len(pids) == 1,
              f"полных судов {len(pids)} в {len(set(pids))} процессах (ход и замок 2)")
        before = judged(counter)
        s.train("--ход", "--на", t.at("12:10"))
        check("допуск-раз: ход без выезда (тот же срез) — не больше одного суда",
              judged(counter) - before <= 1, f"полных судов {judged(counter) - before}")
    finally:
        os.environ.pop(COUNTER_ENV, None)
        while t.STUBS:
            t.STUBS.pop().close()


def case_stop_during_gates_recounted(root: Path) -> None:
    # Пересчёт честный: «Стоп», сказанный, пока шли ворота (после суда хода), закрывает замок 2.
    # Слово ложится в журнал входящих со временем РАНЬШЕ суда хода (заглушка ставит «сейчас − 60 с»,
    # как бывает при задержке диспетчера), поэтому пересчёт «слова после момента первого суда»
    # его пропустит — пересчитывать от того же начала окна, что и первый суд.
    # Поломка, которая оставит зелёной: замок 2 закрыт по другой причине — ловит сверка причины.
    t = train_stand_module(root)
    counter = root / "суды-стоп.txt"
    os.environ[COUNTER_ENV] = str(counter)
    try:
        g = t.GuardStand(root, "стоп-в-воротах")
        g.plan({"head": t.RELEASED, g.p2: {**t.RELEASED, "слова_во_время_ворот": [{"id": "807", "text": "Стоп"}]}})
        g.go()
        calls = g.publish_calls()
        check("стоп-в-воротах: «Стоп» после суда хода закрывает замок 2 (пересчёт, не итог первого)",
              g.locks() == ["закрыт"] and bool(calls) and "стоп" in (calls[0].get("отказ") or "").lower(),
              f"замок {g.locks()}, отказ «{(calls[0].get('отказ') if calls else '')}»")
        check("стоп-в-воротах: выпуска нет", not [st for st in g.steps() if st.get("состояние") == "выпущен"],
              f"строки publish.sh {g.steps()}")
    finally:
        os.environ.pop(COUNTER_ENV, None)
        while t.STUBS:
            t.STUBS.pop().close()


# ───────────────────── шаг 5: зовы допуска в publish.sh (разбор) ─────────────────────

def publish_code() -> list[tuple[int, str, str]]:
    """(строка, логическая строка, функция) publish.sh без комментариев и без самотеста;
    строки с «\\» в конце склеены — зов двери занимает несколько строк."""
    found, buf, start, func = [], "", 0, ""
    for number, line in demon_parts.product_lines(demon_parts.text_at(PUBLISH)):
        if not buf:
            start = number
            opened = FUNC_START.match(line)
            if opened:
                func = "" if FUNC_ONE_LINE.search(line) else opened.group(1)
            elif line == "}":
                func = ""
            if line.lstrip().startswith("#"):
                continue
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        found.append((start, buf + line, func))
        buf = ""
    return found


def calls_of(func: str, code: list[tuple[int, str, str]]) -> int:
    word = re.compile(rf"(?<![\w-]){re.escape(func)}(?![\w-])")
    return sum(1 for _, line, owner in code if owner != func and word.search(line))


def case_publish_one_admission_door(root: Path) -> None:
    # Поломка, которую ловит: три зова двери с --поезд-согласие (чек-лист, предполёт, замок 2),
    # по ≈5 с каждый (замер 13.12: 4,6–5,2 с, из них ls-remote ≈2 с, admit 0,4–1,2 с).
    # Поломка, которая оставит зелёной: допуск своим python в publish.sh, мимо двери; зов
    # внутри функции, которую зовёт другая функция дважды (считается один уровень).
    code = publish_code()
    doors = [(n, line, func) for n, line, func in code if DOOR in line]
    check("publish.sh: зовы двери согласия найдены разбором", bool(doors),
          f"строк с {DOOR} нет — разбор пуст, это провал")
    train = [(n, func) for n, line, func in doors if any(mark in line for mark in TRAIN_CONSENT_MARKS)]
    weighted = [(n, func, calls_of(func, code) if func else 1) for n, func in train]
    total = sum(w for _, _, w in weighted)
    check("publish.sh: допуск поезда судится одним зовом двери за ход", 1 >= total and bool(doors),
          f"зовов с допуском {total}: " + ", ".join(f":{n} {func or 'верх'}×{w}" for n, func, w in weighted))


# ───────────────────── шаг 6: один сигнал «очередь занята» ─────────────────────

def product_python() -> list[Path]:
    found = [*SCRIPTS.glob("*.py"), *(SCRIPTS / "lib").glob("*.py"), *(ROOT / "harness" / "demons").glob("*.py")]
    return sorted(p for p in found if not p.name.startswith("test_"))


BUSY_NAME = re.compile(r"busy|BUSY|PENDING|занят", re.IGNORECASE)


def own_busy_sources() -> list[str]:
    """Свои источники «очередь занята» вне queue_lock.py: функции и константы с именем «занято»
    в файлах, что читают каталог очереди слияния."""
    found = []
    for path in product_python():
        if path == QUEUE_LOCK:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if "merge-queue" not in text and "merge_queue" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            names = ([node.name] if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else
                     [t.id for t in node.targets if isinstance(t, ast.Name)] if isinstance(node, ast.Assign) else [])
            for name in names:
                if BUSY_NAME.search(name) and ("merge" in name.lower() or "QUEUE" in name or "очеред" in name):
                    found.append(f"{path.relative_to(ROOT)}:{node.lineno} {name}")
    return found


def case_one_busy_source(root: Path) -> None:
    # Поломка, которую ловит: своя функция или список каталогов «занято» вне queue_lock
    # (release-train merge_queue_busy, QUEUE_PENDING).
    # Поломка, которая оставит зелёной: своя проверка под другим именем (без busy/PENDING/занят)
    # — её ловит сверка поведения case_busy_readers_agree.
    source = ast.parse(QUEUE_LOCK.read_text(encoding="utf-8")) if QUEUE_LOCK.exists() else None
    defs = [n.name for n in ast.walk(source) if isinstance(n, ast.FunctionDef)] if source else []
    check("queue_lock.busy — единственный источник «очередь занята» есть", "busy" in defs,
          f"функций queue_lock.py: {defs or 'файла нет'}")
    own = own_busy_sources()
    check("своих источников «очередь занята» вне queue_lock нет", not own, "; ".join(own))


def holder(log_dir: Path) -> subprocess.Popen:
    proc = subprocess.Popen([sys.executable, "-I", str(QUEUE_LOCK), "hold", str(log_dir), "5"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.stdout.readline().strip() == "взят":
            return proc
    raise RuntimeError("держатель стенда не взял замок за 30 с")


def lay_queue(log_dir: Path, sub: str, pid: int | None) -> None:
    folder = log_dir / "merge-queue" / sub
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "1797000000000000000-1.json").write_text('{"ветка": "agent-x"}', encoding="utf-8")
    if pid is not None:
        (log_dir / "merge-queue" / "пачка-идёт.json").write_text(json.dumps(
            {"пачка": "1797000000000000000", "ветки": ["agent-x"], "с": time.time(), "раунд": 0,
             "слиятель": pid}), encoding="utf-8")


def readers(log_dir: Path) -> dict:
    """Ответ «очередь занята» каждого читателя на этом каталоге журналов."""
    answers = {}
    who = subprocess.run([sys.executable, "-I", str(QUEUE_LOCK), "who", str(log_dir)],
                         capture_output=True, text=True, timeout=30).stdout.strip()
    answers["queue_lock who"] = who.startswith("держатель")
    queue = load("p9_merge_queue", SCRIPTS / "merge-queue.py")
    handle = queue.try_lock(types.SimpleNamespace(log_dir=log_dir))
    answers["merge-queue try_lock"] = handle is None
    if handle is not None:
        handle.close()
    train = load("p9_release_train", SCRIPTS / "release-train.py")
    journal = log_dir / "release-train.jsonl"
    now = dt.datetime.now().astimezone()
    journal.write_text(json.dumps({"v": 1, "ts": now.isoformat(), "src": "scripts/release-train.py",
                                   "event": "train.day", "outcome": "ok",
                                   "data": {"состояние": 2, "конец": (now - dt.timedelta(minutes=5)).isoformat()}},
                                  ensure_ascii=False) + "\n", encoding="utf-8")
    ctx = types.SimpleNamespace(log=log_dir, journal=journal, at=now, queue_wait_min=60)
    answers["release-train filled (ждёт)"] = not train.filled(ctx)
    lib = load("p9_queue_lock", QUEUE_LOCK)
    if hasattr(lib, "busy"):
        answers["queue_lock.busy"] = bool(lib.busy(log_dir))
    return answers


def case_busy_readers_agree(root: Path) -> None:
    # Поломка, которую ловит: поезд ждёт очередь по каталогам заявок, когда замок свободен
    # (мёртвый держатель, одни удержанные) — простой до 60 мин; читатель, что считает иначе.
    # Поломка, которая оставит зелёной: читатель вне списка (speed_mode MERGE_WAITING,
    # merge-queue watch_pack_stall) — список читателей назван здесь, не найден разбором.
    states = {}
    log = root / "свободна"
    log.mkdir()
    states["свободна"] = (log, False, None)
    log = root / "живой"
    log.mkdir()
    live = holder(log)
    lay_queue(log, "взяты", live.pid)
    states["живой держатель"] = (log, True, live)
    log = root / "мёртвый"
    log.mkdir()
    dead = holder(log)
    lay_queue(log, "взяты", dead.pid)
    dead.stdin.close()
    dead.wait(timeout=30)
    states["мёртвый держатель"] = (log, False, None)
    log = root / "удержаны"
    log.mkdir()
    lay_queue(log, "держатся", None)
    states["одни удержанные"] = (log, False, None)
    try:
        for name, (log_dir, want, _) in states.items():
            answers = readers(log_dir)
            check(f"очередь «{name}»: читатели найдены", len(answers) >= 3, f"{answers}")
            wrong = {k: v for k, v in answers.items() if v != want}
            missing = "" if "queue_lock.busy" in answers else "источника queue_lock.busy нет; "
            check(f"очередь «{name}»: все читатели отвечают «{'занята' if want else 'свободна'}»",
                  not wrong and not missing, f"{missing}иначе: {wrong}")
    finally:
        live.stdin.close()
        live.wait(timeout=30)


def case_busy_without_merger(root: Path) -> None:
    # Поломка, которую ловит: заявка или отметка ждёт дежурного, а поезд считает очередь свободной; и
    # обратная — поезд стоит из-за того, что никто не двигает: отметка отказана, старая, битая, недописанная.
    now = dt.datetime.now().astimezone()
    fresh, old = now.isoformat(timespec="seconds"), (now - dt.timedelta(hours=5)).isoformat(timespec="seconds")
    for number, (name, sub, file, body, want) in enumerate((
            ("заявка лежит", "заявки", "1-1.json", {"ветка": "x"}, True),
            ("заявка недописана", "заявки", ".tmp-1.json", {"ветка": "x"}, False),
            ("отметка свежая", "готовы", "x.json", {"ветка": "x", "когда": fresh}, True),
            ("отметка отказана", "готовы", "x.json", {"ветка": "x", "когда": fresh, "причина": "конфликт"}, False),
            ("отметка старая", "готовы", "x.json", {"ветка": "x", "когда": old}, False),
            ("отметка из будущего", "готовы", "x.json",
             {"ветка": "x", "когда": (now + dt.timedelta(hours=5)).isoformat()}, False),
            ("отметка битая", "готовы", "x.json", [], False))):
        log = root / str(number)
        (log / "merge-queue" / sub).mkdir(parents=True)
        (log / "merge-queue" / sub / file).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        answers = readers(log)
        got = tuple(answers[key] for key in ("queue_lock.busy", "release-train filled (ждёт)", "queue_lock who"))
        check(f"«{name}»: busy и поезд — {'занята' if want else 'свободна'}, замок свободен",
              got == (want, want, False), f"{answers}")


# Дежурный очереди стенда: пишет свои доводы и свободен ли в этот миг замок хода поезда.
STUB_QUEUE = """import fcntl, json, sys
with open("{log}/release-train-day.lock", "a") as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        free = True
    except BlockingIOError:
        free = False
with open("{log}/stub-queue.log", "a", encoding="utf-8") as fh:
    fh.write(json.dumps([sys.argv[1:], free]) + "\\n")
"""


@contextlib.contextmanager
def train_stand(root: Path):
    """Стенд поезда; его держатели и серверы закрываются с концом случая."""
    t = train_stand_module(root)
    os.environ[COUNTER_ENV] = str(root / "суды.txt")
    try:
        yield t
    finally:
        os.environ.pop(COUNTER_ENV, None)
        while t.STUBS:
            t.STUBS.pop().close()


def case_train_waits_lying_request(root: Path) -> None:
    # Поломка, которую ловит: слиятеля до хода дежурного нет, и поезд берёт срез при лежащей заявке;
    # заявка ждётся без предела; отметка, отказанная предпроверкой, держит поезд.
    with train_stand(root) as t:
        s, p3 = t.released_then_change(root, "заявка-лежит")
        t.free_queue(s)
        lay_queue(s.logs, "заявки", None)
        s.train("--ход", "--на", t.at("12:10"))
        check("заявка-лежит: слиятеля нет — поезд ждёт", len(s.published_args()) == 1, f"{s.published_args()}")
        s.train("--ход", "--на", t.at("13:06"))
        check("заявка-лежит: предел с прибытия вышел — едет", s.day().get("срез_пакета") == p3, f"{s.day()}")
        r, _ = t.released_then_change(root, "отметка-отказана")
        t.free_queue(r)
        lay_queue(r.logs, "готовы", None)
        mark = next((r.logs / "merge-queue" / "готовы").iterdir())
        row = {"ветка": "agent-x", "когда": dt.datetime.now().astimezone().isoformat()}
        mark.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        r.train("--ход", "--на", t.at("12:10"))
        check("отметка-свежая: ветку вот-вот подадут — поезд ждёт", len(r.published_args()) == 1, f"{r.published_args()}")
        mark.write_text(json.dumps({**row, "причина": "конфликт с master"}, ensure_ascii=False), encoding="utf-8")
        r.train("--ход", "--на", t.at("12:15"))
        check("отметка-отказана: очередь не занята — поезд едет", len(r.published_args()) == 2, f"{r.published_args()}")


def case_wait_ends_always(root: Path) -> None:
    # Поломка, которую ловит: предел ждёт_очередь_мин не срабатывает — часы шли вперёд, и прибытие в
    # будущем; отметку обновляют без конца; заявка лежит вечно.
    train = load("p9_release_train", SCRIPTS / "release-train.py")
    now = dt.datetime.now().astimezone()
    for number, (name, sub, minutes, want) in enumerate((
            ("заявка, срок не вышел", "заявки", -5, False),
            ("заявка, срок вышел", "заявки", -61, True),
            ("отметка обновлена сейчас, срок вышел", "готовы", -61, True),
            ("заявка, прибытие в будущем", "заявки", 600, True))):
        log = root / str(number)
        lay_queue(log, sub, None)
        lying = next((log / "merge-queue" / sub).iterdir())
        lying.write_text(json.dumps({"ветка": "x", "когда": now.isoformat()}, ensure_ascii=False), encoding="utf-8")
        ended = (now + dt.timedelta(minutes=minutes)).isoformat()
        journal = log / "release-train.jsonl"
        journal.write_text(json.dumps({"v": 1, "ts": ended, "src": "scripts/release-train.py", "event": "train.day",
                                       "outcome": "ok", "data": {"состояние": 2, "конец": ended}},
                                      ensure_ascii=False) + "\n", encoding="utf-8")
        ctx = types.SimpleNamespace(log=log, journal=journal, at=now, queue_wait_min=60)
        check(f"предел: {name} — поезд {'едет' if want else 'ждёт'}", train.filled(ctx) is want)


def case_train_end_wakes_queue(root: Path) -> None:
    # Поломка, которую ловит: после выпуска заявка лежит до хода дежурного по расписанию; дежурный
    # зовётся под замком хода, при пустой очереди или рядом с живым слиятелем; владелец погасил фоновые
    # процессы, пока ход шёл, а поезд всё равно поднял дежурного.
    with train_stand(root) as t:
        for name, lies, merger, switch in (("заявка", True, False, "on"), ("пусто", False, False, "on"),
                                           ("слиятель", True, True, "on"), ("погашено", True, False, "off")):
            s = t.Stand(root, f"будит-{name}")
            (s.proj / "scripts" / "merge-queue.py").write_text(STUB_QUEUE.format(log=s.logs), encoding="utf-8")
            (s.proj / "scripts" / "run-background.sh").symlink_to(SCRIPTS / "run-background.sh")
            with s.harness.open("a", encoding="utf-8") as conf:
                conf.write(f'MERGE_QUEUE_DUTY_ENABLED="1"\nBACKGROUND_PROCESSES="{switch}"\n')
            s.env["HARNESS_SWITCH_STATE_DIR"] = str(s.yard)
            s.plan({"head": t.RELEASED, s.p2: t.RELEASED})
            if lies:
                lay_queue(s.logs, "заявки", None)
            if merger:
                t.busy_queue(s)
            s.go()
            check(f"будит-{name}: выпуск вышел (стенд жив)", s.day().get("состояние") == 2, f"{s.day()}")
            want = [[["--дослужить"], True]] if lies and not merger and switch == "on" else []
            log, until = s.logs / "stub-queue.log", time.monotonic() + (10 if want else 2)
            while not log.exists() and time.monotonic() < until:
                time.sleep(0.1)
            time.sleep(0.2)    # зов отсоединён: файл уже есть, строка ещё пишется
            calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
            check(f"будит-{name}: дежурный зван раз, после замка хода и только к лежащей заявке", calls == want, f"{calls}")


def cut_row(sha: str, cut_at: float, since, **extra) -> str:
    data = {"на": dt.datetime.fromtimestamp(cut_at).astimezone().isoformat(), "срез_пакета": sha,
            "допуск": {"годно": True, "с": since, "причина": "поезд едет сам: «Стопа» нет"}, **extra}
    return json.dumps({"v": 1, "src": "scripts/release-train.py", "event": "train.cut", "data": data},
                      ensure_ascii=False)


def case_cut_window_bounded(root: Path) -> None:
    # Замок 2 пересчитывает «Стоп» лишь от начала окна из train.cut: окно позже записи хода
    # (испорченное или подложенное «с», «Infinity» из json) прятало бы «Стоп», сказанный до него.
    # Окно хода не может начаться позже самого хода: since = max(прибытие, перезапуск) ≤ «на».
    # Поломка, которая оставит зелёной: open_admission всегда None (суд всегда полный) — ловит
    # сверка годной записи; срез не сверяется — ловит чужой срез.
    tj = load("p9_train_journal", SCRIPTS / "lib" / "train_journal.py")
    journal, sha, now = root / "release-train.jsonl", "a" * 40, time.time()
    cut_at = now - 600

    def judged(*lines: str, slice_sha: str | None = sha):
        journal.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return tj.open_admission(journal, slice_sha, now)

    good = judged(cut_row(sha, cut_at, cut_at - 300))
    check("окно-хода: годная запись хода даёт окно (стенд жив)",
          isinstance(good, dict) and float(good.get("с", -1)) == cut_at - 300, f"{good}")
    check("окно-хода: чужой срез — суд полный", judged(cut_row("b" * 40, cut_at, cut_at - 300)) is None)
    closed = json.dumps({"src": "scripts/release-train.py", "event": "train.day", "data": {"состояние": 2}})
    check("окно-хода: train.day после train.cut закрывает ход — суд полный",
          judged(cut_row(sha, cut_at, cut_at - 300), closed) is None)
    later = judged(cut_row(sha, cut_at, cut_at + 300))
    check("окно-хода: окно начинается позже записи хода — суд полный", later is None, f"{later}")
    endless = judged(cut_row(sha, cut_at, 0.0).replace('"с": 0.0', '"с": Infinity'))
    check("окно-хода: «с» = Infinity — суд полный", endless is None, f"{endless}")


CASES = [case_admission_once_per_run, case_stop_during_gates_recounted, case_publish_one_admission_door,
         case_one_busy_source, case_busy_readers_agree, case_busy_without_merger, case_train_waits_lying_request,
         case_wait_ends_always, case_train_end_wakes_queue, case_cut_window_bounded]


def main(argv: list[str]) -> int:
    only = argv[argv.index("--случай") + 1] if "--случай" in argv else None
    chosen = [c for c in CASES if only is None or c.__name__ in (only, f"case_{only}")]
    if not chosen:
        print(f"нет случая «{only}» — разбор пуст, это провал")
        return 1
    with tempfile.TemporaryDirectory(prefix="проба-допуска-") as raw:
        for case in chosen:
            print(f"— {case.__name__}")
            place = Path(raw) / case.__name__
            place.mkdir()
            try:
                case(place)
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                check(case.__name__, False, f"исключение {type(exc).__name__}: {exc}")
    print(f"ИТОГ: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, {len(chosen)} случаев, "
          f"неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
