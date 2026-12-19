#!/usr/bin/env python3
"""Проба одного переключателя режима, часть А: данные режимов и хакатон.

Решение владельца 18.12: режимов три — хакатон / обычный / экономный; «полный» убран
(дублировал средний). Контракт управляющего (журнал решений задачи):
  • modes.yaml → режимы: ровно {хакатон, обычный, экономный};
  • scripts/harness-mode.py принимает ровно эти три; полный, средний, лёгкий — код 2,
    файлы стенда не тронуты;
  • hackathon.active() = HARNESS_MODE == хакатон; HACKATHON_UNTIL не читается вовсе
    (срок в будущем при HARNESS_MODE=обычный — режима нет);
  • hackathon.py --включить [часы] — обёртка над harness-mode.py: пишет HARNESS_MODE=хакатон,
    строки HACKATHON_UNTIL не заводит, часы игнорирует с предупреждением в stderr;
    --выключить уводит из хакатона.

Стенд — CoreStand пробы test_harness_modes.py (свой mktemp: паспорт, конфиг, пакет-образец,
состояние, журналы, подменный tg_send.sh). Для --включить скрипты копируются в корень стенда:
обёртка зовёт harness-mode.py рядом с собой, и копия пишет models.yaml стенда, а не живой.

    python3 scripts/test_one_mode_switch.py     # 0 — всё зелёное, 1 — есть провал
"""
import datetime as dt
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_harness_modes as base                          # noqa: E402

ROOT = HERE.parent
MODES = ROOT / "harness" / "config" / "modes.yaml"
HACKATHON = ROOT / "scripts" / "hackathon.py"
NEW_MODES = ["хакатон", "обычный", "экономный"]
OLD_MODES = ["полный", "средний", "лёгкий"]

results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok)))
    print(f"  {'ок   ' if ok else 'ПРОВАЛ'} {name}" + ("" if ok else f" — {detail}"), flush=True)


def modes_data():
    names = list(base.mode_entries(MODES))
    check("А1 modes.yaml → режимы: ровно хакатон, обычный, экономный",
          sorted(names) == sorted(NEW_MODES), f"режимы: {names}")


def mode_cli():
    s = base.CoreStand()
    try:
        before = s.files()
        for old in OLD_MODES:
            run = s.mode(old, "--показать")
            check(f"А2 harness-mode.py {old} — код 2 (режима больше нет)", run.returncode == 2,
                  f"rc={run.returncode} {(run.stderr or run.stdout).strip()[-160:]!r}")
        check("А3 после отказов файлы стенда не тронуты", s.files() == before, "файлы изменены")
        for new in NEW_MODES:
            run = s.mode(new, "--показать")
            check(f"А4 harness-mode.py {new} --показать — код 0", run.returncode == 0,
                  f"rc={run.returncode} {(run.stderr or run.stdout).strip()[-160:]!r}")
    finally:
        s.cleanup()


ACTIVE_SNIPPET = r"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("hackathon", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print(mod.active(conf_path=sys.argv[2]))
"""


def active_of(s, script: Path) -> str:
    run = subprocess.run([sys.executable, "-c", ACTIVE_SNIPPET, str(script), str(s.conf)],
                         env=s.env(), capture_output=True, text=True, timeout=60)
    if run.returncode != 0:
        return f"упал: {run.stderr.strip().splitlines()[-1:]}"
    return run.stdout.strip()


def hackathon_active():
    s = base.CoreStand()
    try:
        future = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=10)).isoformat(timespec="seconds")
        s.drop_conf("HACKATHON_UNTIL")
        s.set_conf("HARNESS_MODE", "хакатон")
        got = active_of(s, HACKATHON)
        check("А5 HARNESS_MODE=хакатон без HACKATHON_UNTIL — active() истина", got == "True", got)
        s.set_conf("HARNESS_MODE", "обычный")
        s.set_conf("HACKATHON_UNTIL", future)
        got = active_of(s, HACKATHON)
        check("А6 HARNESS_MODE=обычный, HACKATHON_UNTIL в будущем — active() ложь (срок не читается)",
              got == "False", got)
        s.set_conf("HARNESS_MODE", "экономный")
        s.drop_conf("HACKATHON_UNTIL")
        got = active_of(s, HACKATHON)
        check("А7 HARNESS_MODE=экономный — active() ложь", got == "False", got)
    finally:
        s.cleanup()


def copy_scripts(s) -> Path:
    """Скрипты в корень стенда: обёртка и переключатель ищут корень вверх от себя."""
    scripts = s.root / "scripts"
    skip = shutil.ignore_patterns("__pycache__", "test_*", "*.pyc")
    shutil.copytree(ROOT / "scripts" / "lib", scripts / "lib", ignore=skip, dirs_exist_ok=True)
    for name in ("hackathon.py", "harness-mode.py", "write-key.py"):
        shutil.copy(ROOT / "scripts" / name, scripts / name)
    shutil.copy(ROOT / "harness" / "config" / "switches.yaml", s.cfg / "switches.yaml")
    return scripts / "hackathon.py"


def hackathon_wrapper():
    s = base.CoreStand()
    try:
        script = copy_scripts(s)
        s.set_conf("HARNESS_MODE", "обычный")
        s.drop_conf("HACKATHON_UNTIL")
        run = subprocess.run([sys.executable, str(script), "--включить", "5"], env=s.env(),
                             capture_output=True, text=True, timeout=120, cwd=str(s.root))
        check("А8 hackathon.py --включить 5 — код 0", run.returncode == 0,
              f"rc={run.returncode} {(run.stderr or run.stdout).strip()[-200:]!r}")
        check("А9 после --включить HARNESS_MODE=хакатон", s.conf_key("HARNESS_MODE") == "хакатон",
              f"HARNESS_MODE={s.conf_key('HARNESS_MODE')!r}")
        check("А10 строки HACKATHON_UNTIL не заведено",
              "HACKATHON_UNTIL" not in s.conf.read_text(encoding="utf-8"), "ключ HACKATHON_UNTIL в конфиге")
        check("А11 часы проигнорированы с предупреждением (stderr называет часы)",
              "час" in run.stderr, f"stderr={run.stderr.strip()[-200:]!r}")
        snapshot = s.root / "panel" / "modes" / "обычный.json"
        check("А12 смена шла через harness-mode.py: слепок уходящего режима снят", snapshot.is_file(),
              f"нет {snapshot}")
        run = subprocess.run([sys.executable, str(script), "--выключить"], env=s.env(),
                             capture_output=True, text=True, timeout=120, cwd=str(s.root))
        mode = s.conf_key("HARNESS_MODE")
        check("А13 hackathon.py --выключить — код 0 и режим уже не хакатон",
              run.returncode == 0 and mode in ("обычный", "экономный"),
              f"rc={run.returncode} HARNESS_MODE={mode!r} {(run.stderr or run.stdout).strip()[-160:]!r}")
    finally:
        s.cleanup()


def main() -> int:
    for group in (modes_data, mode_cli, hackathon_active, hackathon_wrapper):
        print(f"[{group.__name__}]", flush=True)
        try:
            group()
        except Exception as exc:  # noqa: BLE001 — группа краснеет с причиной, проба идёт дальше
            check(f"{group.__name__}: дошла до конца", False, f"{type(exc).__name__}: {exc}")
    failed = [n for n, ok in results if not ok]
    print(f"ОДИН РЕЖИМ А: {len(results) - len(failed)} ок, {len(failed)} провал из {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
