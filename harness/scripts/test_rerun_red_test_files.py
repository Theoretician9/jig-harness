#!/usr/bin/env python3
"""Проба: красный файл общего прогона тестов продукта перегоняется соло; соло-зелёный — флейк.

    python3 scripts/test_rerun_red_test_files.py

Находка копии sample-34 09.12.2026: ворота коммита frontend_tests под нагрузкой (load 7–15)
семь попыток подряд роняли РАЗНЫЕ файлы (5 и 11 из 3663), каждый соло зелёный, — коммит
стоял часами. Договор scripts/rerun-red-test-files.py:
  * общий прогон зелёный — соло не идёт, код 0;
  * красный — из отчёта (формат jest/vitest JSON: testResults[].name/status) берутся
    упавшие файлы, каждый один раз соло; все соло-зелёные — код 0, на каждый событие
    gate.flake в журнал gates-timing и строка «флейк · <файл>»;
  * хоть один соло-красный — «ПЛОХО · <файл>» и код общего прогона;
  * красный без упавших файлов в отчёте (сборка, синтаксис) или без отчёта — красный:
    перегонять нечего, правом обхода флейк не становится;
  * отчёт прошлого прогона не судит новый: удаляется до общего прогона.

Сцена — поддельный прогонщик в своём каталоге rerun-red-*; продукт и журналы машины
не трогаются. Дверь мутаций: RERUN_RED_TEST_FILES (путь обёртки).
Код возврата: 0 — все случаи зелёные, 1 — есть красный.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WRAPPER = os.environ.get("RERUN_RED_TEST_FILES") or str(ROOT / "scripts/rerun-red-test-files.py")

# Поддельный прогонщик. Без довода-файла — общий прогон: пишет отчёт по FAKE_FILES;
# файл из FAKE_FLAKY падает только в общем прогоне, из FAKE_RED — всегда.
# С доводом — соло этого файла; каждый соло-вызов строкой в solo.log.
FAKE = r'''import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
flaky = os.environ.get("FAKE_FLAKY", "").split()
red = os.environ.get("FAKE_RED", "").split()
if len(sys.argv) > 1:
    open(os.path.join(here, "solo.log"), "a").write(sys.argv[1] + "\n")
    sys.exit(1 if sys.argv[1] in red else 0)
if os.environ.get("FAKE_NO_REPORT"):
    sys.exit(2)
files = os.environ.get("FAKE_FILES", "").split()
rows = [{"name": f, "status": "failed" if f in flaky + red else "passed"} for f in files]
json.dump({"testResults": rows}, open(os.path.join(here, "report.json"), "w"))
sys.exit(1 if any(r["status"] == "failed" for r in rows) else 0)
'''


def stage(env_extra: dict, stale_report: dict | None = None) -> tuple[int, str, list[str], list[dict]]:
    tmp = Path(tempfile.mkdtemp(prefix="rerun-red-"))
    (tmp / "fake.py").write_text(FAKE, encoding="utf-8")
    (tmp / "log").mkdir()
    if stale_report is not None:
        (tmp / "report.json").write_text(json.dumps(stale_report), encoding="utf-8")
    env = {**os.environ, "HARNESS_LOG_DIR": str(tmp / "log"), "HARNESS_EVENTS_STATE": str(tmp / "ev"),
           **env_extra}
    fake = f"{sys.executable} {tmp / 'fake.py'}"
    proc = subprocess.run(
        [sys.executable, WRAPPER, "--report", str(tmp / "report.json"), "--solo", fake,
         "--", sys.executable, str(tmp / "fake.py")],
        env=env, capture_output=True, text=True, timeout=60)
    solo = (tmp / "solo.log").read_text().split() if (tmp / "solo.log").exists() else []
    journal = tmp / "log" / "gates-timing.jsonl"
    events = [json.loads(x) for x in journal.read_text().splitlines()] if journal.exists() else []
    shutil.rmtree(tmp, ignore_errors=True)
    return proc.returncode, proc.stdout + proc.stderr, solo, events


def main() -> int:
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(f"  {'ok ' if ok else 'КРАСНЫЙ'} · {name}")
        if not ok:
            failures.append(name)
            if detail:
                print("      " + detail.replace("\n", "\n      "))

    if not Path(WRAPPER).exists():
        print(f"  КРАСНЫЙ · обёртки нет: {WRAPPER}")
        return 1

    rc, out, solo, ev = stage({"FAKE_FILES": "a.test b.test c.test"})
    check("зелёный общий прогон: код 0, соло не идёт, событий нет", rc == 0 and not solo and not ev, out)

    rc, out, solo, ev = stage({"FAKE_FILES": "a.test b.test c.test", "FAKE_FLAKY": "b.test c.test"})
    flakes = sorted((e.get("data") or {}).get("name", "") for e in ev if e.get("event") == "gate.flake")
    check("флейки: код 0, соло только упавшие b и c", rc == 0 and sorted(solo) == ["b.test", "c.test"], out)
    check("флейки: событие gate.flake на каждый файл", flakes == ["b.test", "c.test"], json.dumps(ev, ensure_ascii=False))
    check("флейки: вывод называет «флейк · b.test»", "флейк · b.test" in out, out)

    rc, out, solo, ev = stage({"FAKE_FILES": "a.test b.test c.test", "FAKE_FLAKY": "b.test", "FAKE_RED": "c.test"})
    check("красный и соло: код не 0, «ПЛОХО · c.test»", rc != 0 and "ПЛОХО · c.test" in out, out)
    check("красный и соло: флейк рядом не прощает коммит, но назван событием",
          [(e.get("data") or {}).get("name") for e in ev if e.get("event") == "gate.flake"] == ["b.test"],
          json.dumps(ev, ensure_ascii=False))

    rc, out, solo, ev = stage({"FAKE_NO_REPORT": "1"})
    check("красный без отчёта: код не 0, соло не идёт", rc != 0 and not solo and not ev, out)

    rc, out, solo, ev = stage({"FAKE_NO_REPORT": "1"},
                              stale_report={"testResults": [{"name": "old.test", "status": "failed"}]})
    check("отчёт прошлого прогона не судит новый: код не 0, old.test соло не гонялся",
          rc != 0 and "old.test" not in solo, out)

    print(f"итог: {'красных ' + str(len(failures)) if failures else 'все зелёные'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
