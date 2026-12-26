#!/usr/bin/env python3
"""Проба: самопроверку своего механизма копии гоняет verify-mechanisms.py --слой-копии.

Слой копии — файл на стенде (дверь HARNESS_PROCESS_LIBRARY_LOCAL). Красная самопроверка в нём даёт
код 1 с именем механизма, зелёная и пустой слой — 0, нечитаемый слой — отказ, а не «своих нет». Отказ своего хука — тоже
падение. Прибор с этим ключом зовут ворота.
Дверь: VERIFY_MECHANISMS_UNDER_TEST — прибор (мутация).
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = os.environ.get("VERIFY_MECHANISMS_UNDER_TEST") or str(HERE / "verify-mechanisms.py")


def main() -> int:
    bad = 0
    with tempfile.TemporaryDirectory(prefix="proba-copy-mechanisms-") as folder:
        stand = Path(folder)
        layer, trace = stand / "layer.json", stand / "trace"
        (stand / "good.py").write_text(f"open({str(trace)!r}, 'w').close()\n", encoding="utf-8")
        (stand / "bad.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
        good, red = ({"файл": f"own/{name}", "вид": "гейт", "проверяется": f"python3 {stand / name}"}
                     for name in ("good.py", "bad.py"))
        for title, text, code, said in (
                ("слоя нет", None, 0, "прогнано 0"),
                ("своя самопроверка зелёная", json.dumps({"механизмы": [good]}), 0, "прогнано 1 · упало 0"),
                ("своя самопроверка красная", json.dumps({"механизмы": [good, red]}), 1, "ПЛОХО own/bad.py"),
                ("свой хук красный", json.dumps({"механизмы": [{**red, "вид": "хук"}]}), 1, "ПЛОХО own/bad.py"),
                ("слой не читается", "{обрывок", 1, "не прочитан")):
            trace.unlink(missing_ok=True)
            layer.unlink(missing_ok=True)
            if text is not None:
                layer.write_text(text, encoding="utf-8")
            env = {**os.environ, "HARNESS_PROCESS_LIBRARY_LOCAL": str(layer), "PYTHONPATH": str(HERE / "lib")}
            done = subprocess.run([sys.executable, "-B", TOOL, "--слой-копии"], env=env, text=True,
                                  capture_output=True, timeout=120)
            out = done.stdout + done.stderr
            ok = done.returncode == code and said in out and trace.exists() == ("own/good.py" in out)
            bad += not ok
            print(f"  {'ок   ' if ok else 'ПЛОХО'} {title}{'' if ok else f': код {done.returncode}: {out[-300:]}'}")
    gates = (HERE / "gates.sh").read_text(encoding="utf-8").splitlines()
    called = any(line.strip().startswith("проверка ") and "verify-mechanisms.py --слой-копии" in line for line in gates)
    bad += not called
    print(f"  {'ок   ' if called else 'ПЛОХО'} ворота зовут прибор со слоем копии")
    print(f"МЕХАНИЗМЫ КОПИИ: {'КРАСНЫЙ, провалов ' + str(bad) if bad else 'свои самопроверки идут'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
