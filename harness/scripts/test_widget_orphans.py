#!/usr/bin/env python3
"""Проба виджета не оставляет сирот check-secrets.sh и не сканирует боевой репозиторий.

Улика 03.12.2026: на машине висело 25 процессов `bash scripts/check-secrets.sh
/var/www/project` по ~24 % ядра, у половины родитель — init. В их окружении
HARNESS_HOME стенда `test_status_widget.py`. Цепочка: проба → status-report.py →
build-board.py → судья безопасности → `bash check-secrets.sh <корень бумаг>`. Корнем
бумаг был боевой репозиторий (стенд не git-дерево — откат на корень кода), и скан шёл
десятки минут; предел пробы добивал только прямого ребёнка, внук-скан оставался сиротой.

Проба сама создаёт условие: в PATH стоит подставной `bash`, который на вызове
check-secrets.sh записывает корень скана и HARNESS_HOME вызвавшего и засыпает — так предел
пробы виджета (дверь WIDGET_PROBE_TIMEOUT) срабатывает при живом внуке на любой машине.
Стенды виджета уходят во временный каталог пробы (TMPDIR), по нему и судим /proc.

Два случая:
  СКАН В СТЕНДЕ — каждый вызов check-secrets.sh судит корень внутри своего HARNESS_HOME;
  НЕТ СИРОТ    — после выхода пробы виджета ни одного процесса check-secrets.sh с
                 HARNESS_HOME стенда.

    python3 scripts/test_widget_orphans.py
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
WIDGET_PROBE = HERE / "test_status_widget.py"
# Один случай с двумя вызовами status-report.py — на каждом зовётся судья безопасности.
CASE = "ReportJson.test_k1_one_json_object_and_text_equal"
LIMIT_S = 6
OUTER_LIMIT_S = 600
SHIM = """#!/bin/sh
case "$1" in
  */check-secrets.sh)
    for last; do :; done
    printf '%s\\t%s\\n' "$HARNESS_HOME" "$last" >> "$ORPHAN_PROBE_LOG"
    sleep 600 ;;
esac
exec {bash} "$@"
"""


def environ_of(pid: str) -> dict:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    pairs = (item.partition(b"=") for item in raw.split(b"\0") if item)
    return {k.decode(errors="replace"): v.decode(errors="replace") for k, _, v in pairs}


def cmdline_of(pid: str) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


def stand_processes(base: str) -> list:
    """(pid, cmdline) процессов, чей HARNESS_HOME лежит во временном каталоге пробы."""
    found = []
    for entry in os.listdir("/proc"):
        if entry.isdigit() and entry != str(os.getpid()):
            home = environ_of(entry).get("HARNESS_HOME", "")
            if home.startswith(base + os.sep):
                found.append((entry, cmdline_of(entry)))
    return found


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="proba-sirot-")).resolve()
    stands, shim_dir, log = base / "t", base / "bin", base / "skany.tsv"
    stands.mkdir()
    shim_dir.mkdir()
    real_bash = shutil.which("bash")
    (shim_dir / "bash").write_text(SHIM.format(bash=real_bash), encoding="utf-8")
    (shim_dir / "bash").chmod(0o755)
    env = {**os.environ, "PATH": f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}",
           "TMPDIR": str(stands), "ORPHAN_PROBE_LOG": str(log),
           "WIDGET_PROBE_TIMEOUT": str(LIMIT_S)}
    fails = 0
    try:
        proc = subprocess.Popen([sys.executable, str(WIDGET_PROBE), CASE], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                start_new_session=True)
        try:
            proc.communicate(timeout=OUTER_LIMIT_S)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            print(f"ПЛОХО: проба виджета не вышла за {OUTER_LIMIT_S} с")
            fails += 1
        time.sleep(1)
        scans = [row.split("\t", 1) for row in
                 (log.read_text(encoding="utf-8").splitlines() if log.is_file() else [])]
        outside = [(home, root) for home, root in scans
                   if not home or not os.path.realpath(root).startswith(os.path.realpath(home) + os.sep)]
        if not scans:
            # Корень бумаг вне стенда и без .git (копия дерева у прибора мутаций) обрывает
            # судью до скана: «ни разу» — тот же провал, что скан по чужому корню.
            print("ПЛОХО: СКАН В СТЕНДЕ — check-secrets.sh не позван ни разу: корень бумаг "
                  "не git-дерево стенда, либо условие пробы не создано")
            fails += 1
        elif outside:
            print(f"ПЛОХО: СКАН В СТЕНДЕ — {len(outside)} из {len(scans)} сканов вне своего стенда, "
                  f"например корень {outside[0][1]}")
            fails += 1
        else:
            print(f"ок: СКАН В СТЕНДЕ — {len(scans)} сканов, все внутри своего стенда")
        orphans = [(pid, cmd) for pid, cmd in stand_processes(str(stands)) if "check-secrets.sh" in cmd]
        if orphans:
            print(f"ПЛОХО: НЕТ СИРОТ — после пробы живы {len(orphans)} check-secrets.sh стенда: {orphans[0][1]}")
            fails += 1
        else:
            print("ок: НЕТ СИРОТ — после пробы ни одного check-secrets.sh стенда")
    finally:
        for pid, _cmd in stand_processes(str(stands)):
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass
        shutil.rmtree(base, ignore_errors=True)
    print(f"ИТОГ: неудач {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
