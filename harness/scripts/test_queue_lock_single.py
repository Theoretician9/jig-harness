#!/usr/bin/env python3
"""Пробы одного замка очереди слияния (П9 шаг 1, docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П9) — до кода.

Замок $LOG_DIR/merge-queue.lock брали пять своих реализаций: take_lock и try_lock в
merge-queue.py, держатель MERGE_QUEUE_HOLDER_PY в publish.sh, merge_queue_lock в lib/cards.py,
flock(1) в демонах master-gates.sh и memory-commit.sh. Они расходятся режимом открытия
(«w» и «a»), ожиданием и отказом; правка одной не доходит до других.

Договор (что проба ждёт от кода):
  * scripts/lib/queue_lock.py — единственное место, где в коде есть имя merge-queue.lock:
      LOCK_NAME = "merge-queue.lock"; path(log_dir) -> Path;
      take(log_dir, wait_seconds) -> (handle, waited_s) — flock LOCK_EX, ожидание с пределом,
          за пределом исключение Busy (поле waited);
      try_take(log_dir) -> handle | None — без ожидания;
      holders(log_dir) -> list[int] — pid держателей по /proc/locks (держатель виден);
    CLI: `queue_lock.py hold <log_dir> <предел_с>` — строки «занято» (один раз), «взят», держит до
      закрытия stdin; за пределом «ОТКАЗ: …» и код 1 (это держатель publish.sh);
      `queue_lock.py who <log_dir>` — «держатель <pid>[, <pid>]» или «свободен», код 0.
  * Все, кто берёт замок (список — разбором исходников), зовут queue_lock, а не своё flock;
    держателя MERGE_QUEUE_HOLDER_PY в publish.sh и его частях нет. Самотест publish.sh (--selftest) — свои
    подставные держатели, он из разбора исключён.
  * Python-путь очереди (merge-queue.py take_lock) и путь publish.sh (CLI hold) исключают друг
    друга на одном файле во временном каталоге.

Корень проекта — каталог над scripts/ этой пробы или HARNESS_QUEUE_LOCK_ROOT (дверь мутаций копии).
Прогон: python3 scripts/test_queue_lock_single.py
"""
from __future__ import annotations

import fcntl
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402

ROOT = Path(os.environ.get("HARNESS_QUEUE_LOCK_ROOT") or Path(__file__).resolve().parents[1])
LIB = ROOT / "scripts" / "lib" / "queue_lock.py"
QUEUE = ROOT / "scripts" / "merge-queue.py"
LOCK_NAME = "merge-queue.lock"
# Кто берёт замок: имя файла, модуль или переменная «замок уже держит очередь».
TAKER_MARKS = (LOCK_NAME, "queue_lock", "MERGE_QUEUE_LOCK_HELD")
# Зов модуля, а не подстрока: merge_queue_lock и take_merge_queue_lock — свои реализации.
CALLS_LIB = re.compile(r"\bqueue_lock\b")
SELFTEST_START = re.compile(r'^if \[ "\$\{1:-\}" = "--selftest" \]; then')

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
    """Код харнеса, где живут держатели замка; пробы (test_*) — свои подставные держатели."""
    found = [*(ROOT / "scripts").glob("*.py"), *(ROOT / "scripts").glob("*.sh"),
             *(ROOT / "scripts" / "lib").glob("*.py"), *(ROOT / "scripts" / "lib").glob("*.sh"),
             *(ROOT / "harness" / "demons").glob("*.sh")]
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


def lock_sites() -> dict[Path, list[tuple[int, str]]]:
    """Файл → строки кода, где он касается замка очереди (по TAKER_MARKS)."""
    sites = {}
    for path in product_sources():
        hits = [(n, line) for n, line in code_lines(path) if any(mark in line for mark in TAKER_MARKS)]
        if hits:
            sites[path] = hits
    return sites


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def parse_cases() -> None:
    sites = lock_sites()
    check("разбор: держатели замка найдены (пустой список — разбор ослеп)",
          len([p for p in sites if p != LIB]) > 0, f"в {ROOT} ни одной строки с {TAKER_MARKS}")
    literal = [f"{rel(p)}:{n}" for p, hits in sites.items() if p != LIB
               for n, line in hits if LOCK_NAME in line]
    check(f"имя {LOCK_NAME} в коде — только в scripts/lib/queue_lock.py", not literal,
          f"своё имя замка у {len(literal)}: {', '.join(literal)}")
    # Разрезанный файл — один держатель: функцию замка из одной части зовут другая часть и точка входа.
    holders: dict[str, list[str]] = {}
    for p, hits in sites.items():
        if p != LIB:
            holders.setdefault(demon_parts.whole_of(rel(p)), []).extend(line for _, line in hits)
    own = [name for name, lines in holders.items() if not any(map(CALLS_LIB.search, lines))]
    check("каждый держатель зовёт queue_lock, а не своё flock", not own,
          f"без queue_lock: {', '.join(own)}")
    publish = [ROOT / "scripts" / "publish.sh", *demon_parts.parts_of(ROOT, "scripts/publish.sh")]
    twin = [f"{rel(p)}:{n}" for p in publish for n, line in code_lines(p) if "MERGE_QUEUE_HOLDER_PY" in line]
    check("в publish.sh и его частях нет своего держателя MERGE_QUEUE_HOLDER_PY", len(publish) > 1 and not twin,
          ", ".join(twin) or "частей publish.sh не найдено")


# ───────────────────────────── поведение ─────────────────────────────

def load(path: Path, name: str):
    """Модуль по пути или None — отсутствие модуля судят отдельным случаем, а не ImportError."""
    if not path.is_file():
        return None
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def raw_holder(log_dir: Path) -> subprocess.Popen:
    """Независимый держатель: голый flock на log_dir/merge-queue.lock — мерило имени и вида замка."""
    proc = subprocess.Popen([sys.executable, "-I", "-c",
                             "import fcntl,sys; h=open(sys.argv[1],'a'); fcntl.flock(h, fcntl.LOCK_EX);"
                             " print('взят', flush=True); sys.stdin.read()", str(log_dir / LOCK_NAME)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "взят"
    return proc


def cli_hold(log_dir: Path, limit: float) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-I", str(LIB), "hold", str(log_dir), str(limit)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def read_until(proc: subprocess.Popen, want: str, seconds: float) -> list[str]:
    """Строки держателя до want или до конца вывода; предел — свой, чтобы зависание не повесило пробу."""
    seen, until = [], time.monotonic() + seconds
    os.set_blocking(proc.stdout.fileno(), False)
    while time.monotonic() < until:
        line = proc.stdout.readline()
        if line:
            seen.append(line.strip())
            if seen[-1].startswith(want):
                break
        elif proc.poll() is not None:
            break
        else:
            time.sleep(0.05)
    return seen


def stop(proc: subprocess.Popen) -> int | None:
    try:
        proc.stdin.close()
        return proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        return None


def queue_take(log_dir: Path, wait: float) -> tuple[str, float]:
    """take_lock очереди в своём процессе: («взят»|«код N»|«ошибка …», секунд)."""
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-I", "-c", """
import importlib.util, sys, types
from pathlib import Path
spec = importlib.util.spec_from_file_location("queue", sys.argv[1]); queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
try:
    queue.take_lock(types.SimpleNamespace(log_dir=Path(sys.argv[2]), wait_seconds=float(sys.argv[3])))[0].close()
    print("взят")
except queue.Stop as stop:
    print(f"код {stop.code}")
""", str(QUEUE), str(log_dir), str(wait)], capture_output=True, text=True, timeout=60)
    said = (done.stdout.strip().splitlines() or [f"ошибка rc={done.returncode} {done.stderr.strip()[-200:]}"])[-1]
    return said, time.monotonic() - started


def library_cases(lib, tmp: Path) -> None:
    check("scripts/lib/queue_lock.py есть", lib is not None, f"модуля нет: {LIB}")
    needed = ("LOCK_NAME", "path", "take", "try_take", "holders", "Busy")
    missing = [name for name in needed if lib is None or not hasattr(lib, name)]
    check("queue_lock даёт LOCK_NAME, path, take, try_take, holders, Busy", not missing,
          f"нет: {', '.join(missing)}")
    if missing:
        for name in ("путь замка — log_dir/merge-queue.lock", "занятый замок: try_take — None",
                     "занятый замок: take ждёт предел и отказывает Busy", "держатель виден: holders — pid держателя",
                     "свободный замок: take берёт сразу, holders видит этот процесс"):
            check(name, False, "нечего судить — договора queue_lock нет")
        return

    log_dir = tmp / "библиотека"
    log_dir.mkdir()
    check("путь замка — log_dir/merge-queue.lock", Path(lib.path(log_dir)) == log_dir / LOCK_NAME,
          f"{lib.path(log_dir)}")
    holder = raw_holder(log_dir)
    try:
        got = lib.try_take(log_dir)
        check("занятый замок: try_take — None", got is None, f"взял {got!r} при чужом держателе")
        started = time.monotonic()
        try:
            lib.take(log_dir, 0.5)
            refused, waited = False, time.monotonic() - started
        except lib.Busy:
            refused, waited = True, time.monotonic() - started
        check("занятый замок: take ждёт предел и отказывает Busy", refused and 0.4 <= waited < 5,
              f"отказ {refused}, ждал {waited:.2f} с при пределе 0,5")
        check("держатель виден: holders — pid держателя", holder.pid in lib.holders(log_dir),
              f"holders {lib.holders(log_dir)}, держатель {holder.pid}")
    finally:
        stop(holder)
    handle, waited = lib.take(log_dir, 5)
    try:
        check("свободный замок: take берёт сразу, holders видит этот процесс",
              waited < 1 and os.getpid() in lib.holders(log_dir), f"ждал {waited:.2f} с, holders {lib.holders(log_dir)}")
    finally:
        handle.close()


def content_case(lib, tmp: Path) -> None:
    """Открытие замка не трогает файл: «w» обнулил бы его у чужого держателя — flock молчит,
    поэтому судит содержимое, записанное до take, try_take и hold."""
    name = "содержимое файла замка цело после take, try_take и hold (открытие не «w»)"
    if lib is None or not LIB.is_file() or not all(hasattr(lib, n) for n in ("take", "try_take")):
        check(name, False, "нечего судить — договора queue_lock нет")
        return
    log_dir = tmp / "содержимое"
    log_dir.mkdir()
    sign = "знак до take\n"
    (log_dir / LOCK_NAME).write_text(sign, encoding="utf-8")

    def intact() -> bool:
        return (log_dir / LOCK_NAME).read_text(encoding="utf-8") == sign

    damaged = []
    handle, _ = lib.take(log_dir, 5)
    handle.close()
    if not intact():
        damaged.append("take")
        (log_dir / LOCK_NAME).write_text(sign, encoding="utf-8")
    handle = lib.try_take(log_dir)
    if handle is not None:
        handle.close()
    if not intact():
        damaged.append("try_take")
        (log_dir / LOCK_NAME).write_text(sign, encoding="utf-8")
    holder = cli_hold(log_dir, 5)
    lines = read_until(holder, "взят", 15)
    stop(holder)
    if not intact():
        damaged.append("hold")
    check(name, not damaged and lines[-1:] == ["взят"],
          f"обнулили файл: {', '.join(damaged) or '—'}; держатель {lines}")


def cross_cases(tmp: Path) -> None:
    """Путь publish.sh (CLI hold) и путь очереди (take_lock) на одном файле."""
    if not LIB.is_file():
        for name in ("publish-путь держит — take_lock очереди отказывает кодом 8",
                     "publish-путь отпустил — take_lock очереди берёт",
                     "очередь держит — publish-путь говорит «занято» и отказывает за предел",
                     "who называет держателя publish-пути"):
            check(name, False, f"держателя publish-пути нет: {LIB}")
        return
    log_dir = tmp / "перекрёст"
    log_dir.mkdir()
    holder = cli_hold(log_dir, 5)
    lines = read_until(holder, "взят", 15)
    try:
        said, _ = queue_take(log_dir, 1)
        check("publish-путь держит — take_lock очереди отказывает кодом 8",
              lines[-1:] == ["взят"] and said == "код 8", f"держатель {lines}, очередь «{said}»")
        who = subprocess.run([sys.executable, "-I", str(LIB), "who", str(log_dir)],
                             capture_output=True, text=True, timeout=30)
        check("who называет держателя publish-пути", who.returncode == 0 and str(holder.pid) in who.stdout,
              f"rc={who.returncode} «{who.stdout.strip() or who.stderr.strip()[-200:]}», держатель {holder.pid}")
    finally:
        stop(holder)
    said, _ = queue_take(log_dir, 5)
    check("publish-путь отпустил — take_lock очереди берёт", said == "взят", f"очередь «{said}»")

    queue_holder = subprocess.Popen([sys.executable, "-I", "-c", """
import importlib.util, sys, types
from pathlib import Path
spec = importlib.util.spec_from_file_location("queue", sys.argv[1]); queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
handle, _ = queue.take_lock(types.SimpleNamespace(log_dir=Path(sys.argv[2]), wait_seconds=5))
print("взят", flush=True); sys.stdin.read()
""", str(QUEUE), str(log_dir)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert read_until(queue_holder, "взят", 30)[-1:] == ["взят"], "очередь не взяла свободный замок"
        started = time.monotonic()
        publisher = cli_hold(log_dir, 1)
        lines = read_until(publisher, "ОТКАЗ", 15)
        rc = stop(publisher)
        check("очередь держит — publish-путь говорит «занято» и отказывает за предел",
              "занято" in lines and lines[-1:] and lines[-1].startswith("ОТКАЗ") and rc == 1
              and time.monotonic() - started < 10, f"строки {lines}, rc={rc}")
    finally:
        stop(queue_holder)


def main() -> int:
    print(f"пробы одного замка очереди: {ROOT}")
    parse_cases()
    with tempfile.TemporaryDirectory(prefix="queue-lock-probe-") as tmp:
        lib = None
        try:
            lib = load(LIB, "queue_lock")
        except Exception as error:  # модуль есть, но не грузится — это провал договора, не пробы
            check("scripts/lib/queue_lock.py грузится", False, f"{type(error).__name__}: {error}")
        library_cases(lib, Path(tmp))
        content_case(lib, Path(tmp))
        cross_cases(Path(tmp))
    print(f"итог: {checked - failed} из {checked} зелёные, красных {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
