#!/usr/bin/env python3
"""Проба: выбор поезда не судит «живое» в срезе, «живое» — своей выборкой (`--живое`).

    python3 scripts/test_select_checks_live.py

Почему. Поезд №2 24.11.2026: «задачи из канала» (журналы канала в $LOG_DIR) судилась в
дереве среза и красила выпуск голосом, пришедшим после среза. Проверки из
`harness/config/gates-live.yaml: живое:` судят машину, а не коммит (спека
«выпуск без новых красных» §0.2): `select-checks.py --поезд` их вычитает, новый режим
`--живое` оставляет только их — по тем же правилам поезда (тяжёлые — только из входы_проб).

Слово владельца 04.12 07:2x: «Поезд должен гонять только то что его касается». Вердикт живого —
о машине в миг прогона, а не о срезе, который едет копиям; поэтому `--живое` берёт только записи
с полем `выпуск:` (дверь для спорных, значение — причина). Красная «указания» (не занесено в
ORDERS.md) дважды отказала ходу 04.12 07:03 и 07:14 — её в выборе поезда нет нигде.

Стенд — тот же, что у самотеста select-checks.py (его make_stand, STAND_GATES: «бета» —
лёгкая, «тяжёлая проба двери» — тяжёлая из входы_проб, «тяжёлая» — тяжёлая вне них), плюс
свой gates-live.yaml по случаю. Случаи — отдельной пробой, а не в самотесте модуля: самотест
живёт в файле механизма, а пробы пишет вид «тесты» (harness/config/model-artifacts.yaml).

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py (мутировать КОПИЮ).
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE_ROOT = HERE.parent
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
LIVE_FILE = "harness/config/gates-live.yaml"
STAND_LIVE = """\
живое:
  - проверка: "бета"
    почему: стенд — судит машину
  - проверка: "тяжёлая проба двери"
    почему: стенд — тяжёлая из входы_проб
    выпуск: стенд — судит и то, что едет копиям
  - проверка: "тяжёлая"
    почему: стенд — тяжёлая вне входы_проб
"""

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def load_subject():
    # Модуль с @dataclass грузится только с записью в sys.modules (как merge-queue._load).
    spec = importlib.util.spec_from_file_location("select_checks_subject", SUBJECT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run(root: Path, *args: str) -> tuple[int, str, str]:
    proc = subprocess.run([sys.executable, "-I", str(SUBJECT), "--корень", str(root), *args],
                          capture_output=True, text=True, timeout=300)
    return proc.returncode, proc.stdout.strip(), proc.stderr


def stand(sc, base: Path, name: str, live_text: str | None) -> Path:
    root = base / name
    sc.make_stand(root)
    if live_text is not None:
        sc.make_files(root, {LIVE_FILE: live_text})
    return root


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    touched = ("--файлы", "scripts/beta.sh", "scripts/alpha.py", "--имена")
    with tempfile.TemporaryDirectory(prefix="proba-select-live-") as raw:
        base = Path(raw)
        plain = stand(sc, base, "без-живого", None)
        live = stand(sc, base, "живое", STAND_LIVE)
        stale = stand(sc, base, "живое-устаревшее",
                      STAND_LIVE + '  - проверка: "нет-такой-проверки"\n    почему: стенд\n')
        broken = stand(sc, base, "живое-битое", "живое: [незакрытый\n")
        not_list = stand(sc, base, "живое-не-список", "живое: бета\n")
        no_reason = stand(sc, base, "выпуск-без-причины",
                          'живое:\n  - проверка: "бета"\n    почему: стенд\n    выпуск: ""\n')

        # Стенд судит то, что думает: обе задетые проверки — в разборе и в выборе поезда.
        names = [c.name for c in sc.parse_checks((plain / sc.GATES).read_text(encoding="utf-8"))]
        check("стенд: в разборе gates.sh есть «альфа», «бета», «тяжёлая проба двери»",
              True, {"альфа", "бета", "тяжёлая проба двери"} <= set(names))
        check("стенд: «нет-такой-проверки» в разборе нет", False, "нет-такой-проверки" in names)

        print("── выбор поезда без «живого» ──")
        check("БОЛЬНОЙ: --поезд — проверка из живое:, задетая файлом, в выбор НЕ попадает",
              (0, "альфа"), run(live, *touched, "--поезд")[:2])
        check("нет gates-live.yaml — --поезд как прежде", (0, "альфа|бета"),
              run(plain, *touched, "--поезд")[:2])
        check("без ключа режима живое: не вычитает", (0, "альфа|бета"), run(live, *touched)[:2])
        check("--поезд: тяжёлая из входы_проб в живое: — вычтена", (0, "дельта"),
              run(live, "--файлы", "scripts/lib/door.py", "--имена", "--поезд")[:2])

        print("── вне_поезда: шум нагрузки ──")
        # Слово владельца 16.12 «меньше шума больше пользы»: проверка из `вне_поезда:` (release-train.yaml)
        # в выбор поезда не идёт, в очереди и полном прогоне остаётся.
        outside = "вне_поезда:\n  - проверка: \"альфа\"\n    почему: стенд — краснеет от нагрузки\n"
        quiet = stand(sc, base, "вне-поезда", None)
        sc.make_files(quiet, {sc.TRAIN: sc.STAND_TRAIN + outside})
        check("БОЛЬНОЙ: --поезд — проверка из вне_поезда:, задетая файлом, в выбор НЕ попадает",
              (0, "бета"), run(quiet, *touched, "--поезд")[:2])
        check("без --поезд вне_поезда: не вычитает", (0, "альфа|бета"), run(quiet, *touched)[:2])
        orphan = stand(sc, base, "вне-поезда-сирота", None)
        sc.make_files(orphan, {sc.TRAIN: sc.STAND_TRAIN + outside.replace("альфа", "нет-такой-проверки")})
        code, _, err = run(orphan, *touched, "--поезд")
        check("вне_поезда: имя вне gates.sh — код 2 и имя", (2, True), (code, "нет-такой-проверки" in err))
        mute = stand(sc, base, "вне-поезда-без-причины", None)
        sc.make_files(mute, {sc.TRAIN: sc.STAND_TRAIN + outside.replace("стенд — краснеет от нагрузки", '""')})
        code, _, err = run(mute, *touched, "--поезд")
        check("вне_поезда: без причины — код 2 и имя", (2, True), (code, "альфа" in err))

        print("── своя выборка «живого» ──")
        check("БОЛЬНОЙ: --живое — живая без «выпуск:» (как «указания») в выбор НЕ попадает", (0, ""),
              run(live, *touched, "--живое")[:2])
        check("нет gates-live.yaml — --живое пусто, код 0", (0, ""), run(plain, *touched, "--живое")[:2])
        check("--живое: живая с «выпуск:» берётся (тяжёлая из входы_проб — по правилам поезда)",
              (0, "тяжёлая проба двери"),
              run(live, "--файлы", "scripts/lib/door.py", "--имена", "--живое")[:2])
        check("--живое: тяжёлая вне входы_проб не берётся, хоть и в живое:", (0, ""),
              run(live, "--файлы", "scripts/heavy.py", "--имена", "--живое")[:2])
        check("--живое: незадетая живая не берётся", (0, ""),
              run(live, "--файлы", "scripts/alpha.py", "--имена", "--живое")[:2])

        print("── отказы ──")
        for mode in ("--поезд", "--живое"):
            code, _, err = run(stale, *touched, mode)
            check(f"имя живое: вне gates.sh — {mode}: код 2 и имя", (2, True),
                  (code, "нет-такой-проверки" in err))
        check("gates-live.yaml не YAML — код 2, а не «живого нет»", 2, run(broken, *touched, "--поезд")[0])
        check("живое: не список — код 2", 2, run(not_list, *touched, "--поезд")[0])
        code, _, err = run(no_reason, *touched, "--живое")
        check("«выпуск:» без причины — код 2 и имя", (2, True), (code, "бета" in err))
        check("без ключа режима живое: не читает (битый файл — не отказ)", 0, run(broken, *touched)[0])

    print("── боевое дерево ──")
    real = ("--файлы", "scripts/tasks-from-channel.py", "--имена")
    code, out, _ = run(LIVE_ROOT, *real, "--поезд")
    check("боевое: --поезд без «задачи из канала»", (0, False), (code, "задачи из канала" in out.split("|")))
    code, out, _ = run(LIVE_ROOT, *real, "--живое")
    check("боевое: --живое без «задачи из канала» (журналы канала — не выпуск)", (0, ""), (code, out))
    code, out, _ = run(LIVE_ROOT, "--файлы", "scripts/orders.py", "--имена", "--живое")
    check("БОЛЬНОЙ боевое: «указания» не в живой выборке поезда", (0, ""), (code, out))
    code, out, _ = run(LIVE_ROOT, "--файлы", "scripts/orders.py", "--имена", "--поезд")
    check("БОЛЬНОЙ боевое: «указания» не в выборе среза", (0, False), (code, "указания" in out.split("|")))
    code, out, _ = run(LIVE_ROOT, "--файлы", "scripts/check-external-callers.py", "--имена", "--живое")
    check("боевое: спорная «внешние вызовы» (дверь выпуск:) — в живой выборке", (0, "внешние вызовы"), (code, out))
    queue = ("--файлы", "scripts/test_merge_queue.py", "--имена")
    code, out, _ = run(LIVE_ROOT, *queue, "--поезд")
    picked = out.split("|")
    check("БОЛЬНОЙ боевое: --поезд без шардов «очередь слияния» и без «очередь через runner»",
          (0, False, False), (code, any(n.startswith("очередь слияния ") and "/" in n for n in picked),
                              "очередь через runner" in picked))
    code, out, _ = run(LIVE_ROOT, *queue)
    picked = out.split("|")
    check("боевое: без --поезд шарды «очередь слияния 1/4» и «очередь через runner» в выборе",
          (0, True, True), (code, "очередь слияния 1/4" in picked, "очередь через runner" in picked))
    code, out, _ = run(LIVE_ROOT, "--файлы", "scripts/publish.sh")
    rows = out.splitlines()
    # Счёт строк не судим: новая проверка, задетая publish.sh, — не поломка вычитания.
    check("боевое: выбор очереди по publish.sh несёт «двери согласия» и «слово владельца: носитель»",
          (0, True, True), (code, any(r.startswith("двери согласия ←") for r in rows),
                            any(r.startswith("слово владельца: носитель ←") for r in rows)))

    print(f"итог: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
