#!/usr/bin/env python3
"""Проба гейта «обещание → носитель» (scripts/check-promise-carriers.py).

Каждый случай строит свой пакет-репозиторий во временном каталоге: дерево сборки
с дырой — судья красен, та же сборка без дыры — зелёный. Пустое дерево — провал.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

JUDGE = Path(__file__).resolve().parent / "check-promise-carriers.py"
fails = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global fails
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": {detail[-600:]}"))
    fails += not ok


def package(root: Path, files: dict) -> Path:
    pkg = root / "пакет"
    for rel, text in files.items():
        path = pkg / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for argv in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "сборка"]):
        subprocess.run(["git", "-C", str(pkg), *argv], check=True, capture_output=True)
    return pkg


def run(files: dict, *args: str) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as tmp:
        pkg = package(Path(tmp), files)
        done = subprocess.run([sys.executable, str(JUDGE), "--пакет", str(pkg), *args],
                              capture_output=True, text=True, timeout=300)
        return done.returncode, done.stdout + done.stderr


PY_PROBE = ('from pathlib import Path\nHERE = Path(__file__).resolve().parent\n'
            'SUBJECT = HERE / "alpha.py"\nfake = Path("/tmp/x") / "fixture.py"\n')
SH_PROBE = ('#!/bin/bash\nHERE="$(cd "$(dirname "$0")" && pwd)"\nbash "$HERE/beta.sh"\n'
            'T=$(mktemp -d); echo > "$T/fixture.sh"\n')
ROOT_PROBE = ('from pathlib import Path\nROOT = Path(__file__).resolve().parent.parent\n'
              'GATE = ROOT / "scripts" / "lib" / "gamma.py"\n')

print("[проба] обещание → носитель")

rc, out = run({"README.md": "только корень пакета\n"}, "--виды", "e")
check("пустое дерево сборки — провал", rc == 1 and "пусто" in out, out)

rc, out = run({"harness/scripts/test_alpha.py": PY_PROBE}, "--виды", "e")
check("e: питон-проба без предмета в сборке — красный", rc == 1 and "scripts/alpha.py" in out, out)
check("e: подставной путь пробы предметом не считается", "fixture.py" not in out, out)
rc, out = run({"harness/scripts/test_alpha.py": PY_PROBE, "harness/scripts/alpha.py": "x = 1\n"}, "--виды", "e")
check("e: предмет в сборке — зелёный", rc == 0, out)

rc, out = run({"harness/scripts/test_beta.sh": SH_PROBE}, "--виды", "e")
check("e: bash-проба без предмета — красный", rc == 1 and "scripts/beta.sh" in out and "fixture" not in out, out)
rc, out = run({"harness/scripts/test_beta.sh": SH_PROBE, "harness/scripts/beta.sh": "true\n"}, "--виды", "e")
check("e: bash-предмет в сборке — зелёный", rc == 0, out)

rc, out = run({"harness/scripts/test_gamma.py": ROOT_PROBE}, "--виды", "e")
check("e: путь от корня проекта (parent.parent) — красный", rc == 1 and "scripts/lib/gamma.py" in out, out)
rc, out = run({"harness/scripts/test_gamma.py": ROOT_PROBE, "harness/scripts/lib/gamma.py": "\n"}, "--виды", "e")
check("e: путь от корня проекта в сборке — зелёный", rc == 0, out)

FALLBACK = ('#!/bin/bash\nHERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n'
            'D="$HERE/../harness/demons/w.sh"\n[ -f "$D" ] || D="$HERE/../demons/w.sh"\n')
rc, out = run({"harness/scripts/test_w.sh": FALLBACK, "harness/demons/w.sh": "true\n"}, "--виды", "e")
check("e: запасной путь второй раскладки нашёл предмет — зелёный", rc == 0, out)
rc, out = run({"harness/scripts/test_w.sh": FALLBACK}, "--виды", "e")
check("e: ни один путь предмета не ведёт в сборку — красный", rc == 1 and "w.sh" in out, out)

PKG_ROOT = '#!/bin/bash\nhere=$(cd "$(dirname "$0")/.." && pwd)\nsrc="$here/../USTANOVIT.sh"\n'
rc, out = run({"harness/scripts/test_inst.sh": PKG_ROOT, "USTANOVIT.sh": "true\n"}, "--виды", "e")
check("e: путь от раскладки пакета (корень пакета) — зелёный", rc == 0, out)
rc, out = run({"harness/scripts/test_inst.sh": PKG_ROOT}, "--виды", "e")
check("e: файла корня пакета нет — красный", rc == 1 and "USTANOVIT.sh" in out, out)

GENERATED = ('from pathlib import Path\nCODE = """\nfrom pathlib import Path\n'
             'm = Path(__file__).resolve().parent / "meh.py"\n"""\n')
rc, out = run({"harness/scripts/test_gen.py": GENERATED}, "--виды", "e")
check("e: путь внутри строки-кода стенда предметом не считается", rc == 0, out)

CLAUDE = "Носитель: `scripts/carrier.py`; гейт продукта `src/scripts/other.py`.\n"
rc, out = run({"harness/CLAUDE.md": CLAUDE}, "--виды", "g")
check("g: CLAUDE.md сборки обещает носитель без файла — красный",
      rc == 1 and "scripts/carrier.py" in out and "other.py" not in out, out)
rc, out = run({"harness/CLAUDE.md": CLAUDE, "harness/scripts/carrier.py": "\n"}, "--виды", "g")
check("g: носитель в сборке — зелёный", rc == 0, out)
rc, out = run({"harness/CLAUDE.md": CLAUDE}, "--виды", "g", "--предупреждать", "g")
check("g: вид в предупреждении — код 0 и строка ПРЕДУПРЕЖДЕНИЕ", rc == 0 and "ПРЕДУПРЕЖДЕНИЕ" in out, out)

rc, out = run({"harness/scripts/check-switches.py": "import sys\nprint('дыра')\nsys.exit(1)\n"}, "--виды", "f")
check("f: судья ИЗ ДЕРЕВА СБОРКИ красен — вид красный", rc == 1 and "дыра" in out, out)
rc, out = run({"harness/scripts/check-switches.py": "import sys\nsys.exit(0)\n"}, "--виды", "f")
check("f: судья из дерева сборки зелёный — вид зелёный", rc == 0, out)

print(f"[проба] {'ПРОЙДЕНА' if not fails else f'ПРОВАЛЕНА: {fails}'}")
sys.exit(1 if fails else 0)
