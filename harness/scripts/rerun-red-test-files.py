#!/usr/bin/env python3
"""Красные файлы общего прогона тестов продукта — один раз соло; соло-зелёный — флейк, не красный.

    python3 scripts/rerun-red-test-files.py --report <отчёт.json> --solo '<команда одного файла>' \\
        -- <команда общего прогона, пишущая отчёт>

Отчёт — формат jest/vitest JSON (testResults[].name, .status), например
`npx vitest run --reporter=default --reporter=json --outputFile=<отчёт.json>`; соло —
`--solo 'npx vitest run'`, файл дописывается последним доводом.

Зачем: общий прогон под нагрузкой машины роняет ожидания findBy*/spy в случайных файлах
(копия sample-34, 09.12.2026: семь попыток коммита, каждый раз другие файлы, соло зелёные) —
ворота без ошибки в коде держали коммит часами. Тот же договор, что у ворот харнеса
(lib/gates_check.sh): красный перегоняется соло один раз, соло-зелёный пишется событием
gate.flake — флейк виден и считается, а не прощается молча. Красный без упавших файлов в
отчёте (сборка, синтаксис) остаётся красным: перегонять нечего.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import events  # noqa: E402

SRC = "scripts/rerun-red-test-files.py"


def failed_files(report: str) -> list[str]:
    try:
        with open(report, encoding="utf-8") as fh:
            rows = json.load(fh).get("testResults") or []
    except (OSError, ValueError, AttributeError):
        return []
    return [r["name"] for r in rows if isinstance(r, dict) and r.get("status") == "failed" and r.get("name")]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", required=True)
    ap.add_argument("--solo", required=True)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    # Отчёт прошлого прогона назвал бы чужие файлы, если новый не допишет свой.
    if os.path.exists(args.report):
        os.remove(args.report)

    first = subprocess.run(cmd).returncode
    if first == 0:
        return 0
    reds = failed_files(args.report)
    if not reds:
        print(f"  ПЛОХО · общий прогон красный (код {first}), упавших файлов в отчёте нет — соло нечего перегонять")
        return first

    still_red = []
    for name in reds:
        solo = subprocess.run(shlex.split(args.solo) + [name]).returncode
        if solo == 0:
            events.emit(SRC, "gate.flake", "ok", journal="gates-timing",
                        data={"name": name, "rc_first": first, "rc_solo": 0})
            print(f"  флейк · {name} — красный в общем прогоне (код {first}), соло зелёный")
        else:
            still_red.append(name)
            print(f"  ПЛОХО · {name} — красный и соло (код {solo})")
    return first if still_red else 0


if __name__ == "__main__":
    sys.exit(main())
