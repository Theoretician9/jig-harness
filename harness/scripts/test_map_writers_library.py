#!/usr/bin/env python3
"""Probes of the map-writers gate on a writer by ARGUMENT, written BEFORE its code.

Task hr.watchers-report-must-create-model-task, criterion K-9 (spec R-14,
Ф-15; plan Task 1.2). check-map-writers.py sees a file only where the map path
is ASSIGNED and then written. The shared writer `write_cards_locked` in
scripts/lib/cards.py writes the path it RECEIVES, and alert-task.py writes
through it: lose the lock in the library, or let the new writer write the map
by itself, and today's gate stays silent.

Groups of cases:
  * the door `cards.write_map`: a reader looping next to
    a writer never sees half a map; every real writer, found by parsing the tree,
    turns red once its door call becomes a direct write;
  * samples: a library writing the map by argument without dev-map.lock is
    red; the same with the lock is clean; a library writing a NON-map file by
    argument stays clean (the gate on the whole tree must not redden healthy code);
  * mutated COPIES of the real carriers: cards.py with the common lock taken
    away, alert-task.py writing the map by itself instead of through the
    library — each must be red;
  * the real tree: the gate stays clean, and its own --selftest names the case.

    python3 scripts/test_map_writers_library.py

Door for mutation runs ([[probe-loads-the-live-mechanism]]):
    HARNESS_MAP_WRITERS   path of check-map-writers.py under test
Last line: `map-writers library: случаев N, падений F`.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402
from selftest_cases import Cases  # noqa: E402

SUBJECT = Path(os.environ.get("HARNESS_MAP_WRITERS") or HERE / "check-map-writers.py")
CARDS = HERE / "lib" / "cards.py"
WRITER = HERE / "alert-task.py"

cases = Cases()
check = cases.check

SICK_LIBRARY = '''"""Writes cards into dev-map.yaml."""
from pathlib import Path


def write_cards(map_path, line_id, cards):
    map_path = Path(map_path)
    text = map_path.read_text(encoding="utf-8")
    map_path.write_text(insert(text, line_id, cards), encoding="utf-8")
'''

SICK_LIBRARY_REPLACE = '''"""Writes cards into dev-map.yaml atomically."""
import os


def write_cards(map_path, text):
    tmp = map_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, map_path)
'''

SICK_LIBRARY_OPEN = '''"""Writes cards into dev-map.yaml."""


def write_cards(map_path, text):
    with open(map_path, "w", encoding="utf-8") as handle:
        handle.write(text)
'''

HEALTHY_LIBRARY = '''"""Writes cards into dev-map.yaml under the common lock."""
import fcntl
from pathlib import Path


def lock_path():
    return Path(LOG_DIR) / "locks" / "services" / "dev-map.lock"


def write_cards(map_path, line_id, cards):
    map_path = Path(map_path)
    with open(lock_path(), "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        text = map_path.read_text(encoding="utf-8")
        map_path.write_text(insert(text, line_id, cards), encoding="utf-8")
'''

REPORT_LIBRARY = '''"""Reads dev-map.yaml and saves a report next to it."""
from pathlib import Path


def save_report(report_path, text):
    Path(report_path).write_text(text, encoding="utf-8")
'''


READER = r"""
import os, sys
path, stop = sys.argv[1], sys.argv[2]
print("готов", flush=True)
reads = broken = 0
while not os.path.exists(stop):
    with open(path, "rb") as handle:
        data = handle.read()
    reads += 1
    broken += not data.endswith(b"# END\n")
print(reads, broken)
"""
BIG_MAP = "lines:\n" + "  - id: x  # строка карты\n" * 60000 + "# END\n"


def broken_reads(folder: Path, write, seconds: float) -> tuple[int, int]:
    """(чтений, битых) у читателя в цикле, пока `write(карта, текст)` переписывает карту."""
    folder.mkdir()
    board, stop = folder / "dev-map.yaml", folder / "stop"
    board.write_text(BIG_MAP, encoding="utf-8")
    reader = subprocess.Popen([sys.executable, "-c", READER, str(board), str(stop)],
                              stdout=subprocess.PIPE, text=True)
    reader.stdout.readline()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        write(board, BIG_MAP)
    stop.touch()
    reads, broken = reader.communicate(timeout=60)[0].split()
    return int(reads), int(broken)


def door_probes(cards_lib, root: Path) -> None:
    write_map = getattr(cards_lib, "write_map", None)
    check("дверь записи карты есть: cards.write_map", True, callable(write_map))
    if write_map is None:
        return
    reads, broken = broken_reads(root / "in-place", lambda p, t: p.write_text(t, encoding="utf-8"), 4)
    check("контроль: при записи на месте читатель ловит битую карту", True, broken > 0)
    print(f"        на месте: чтений {reads}, битых {broken}")
    reads, broken = broken_reads(root / "door", write_map, 6)
    check("читатель в цикле при пишущем через дверь: битых чтений 0", (True, 0), (reads > 20, broken))
    print(f"        через дверь: чтений {reads}, битых {broken}")

    folder = root / "attrs"
    folder.mkdir()
    board, link = folder / "dev-map.yaml", folder / "link.yaml"
    board.write_text("a: 1\n", encoding="utf-8")
    board.chmod(0o640)
    link.symlink_to(board)
    owner = (board.stat().st_uid, board.stat().st_gid)
    write_map(link, "a: 2\n")
    after = board.stat()
    check("права, владелец и ссылка прежние, текст новый", (0o640, owner, True, "a: 2\n"),
          (stat.S_IMODE(after.st_mode), (after.st_uid, after.st_gid), link.is_symlink(),
           board.read_text(encoding="utf-8")))

    def failing_replace(*_):
        raise OSError("стенд")

    try:
        write_map(board, " \n")
        empty = "записан"
    except SystemExit:
        empty = "отказ"
    check("БОЛЬНОЙ: пустой текст из python — отказ, карта прежняя", ("отказ", "a: 2\n"),
          (empty, board.read_text(encoding="utf-8")))

    real_replace, os.replace = os.replace, failing_replace
    try:
        write_map(board, "a: 3\n")
        failed = False
    except OSError:
        failed = True
    finally:
        os.replace = real_replace
    check("сбой записи: ошибка наружу, карта прежняя, временных файлов нет",
          (True, "a: 2\n", ["dev-map.yaml", "link.yaml"]),
          (failed, board.read_text(encoding="utf-8"), sorted(os.listdir(folder))))

    command = [sys.executable, str(CARDS), "--записать-карту", str(board)]
    done = subprocess.run(command, input="a: 4\n", capture_output=True, text=True)
    check("команда для bash пишет stdin", (0, "a: 4\n"),
          (done.returncode, board.read_text(encoding="utf-8")))
    done = subprocess.run(command, input="", capture_output=True, text=True)
    check("БОЛЬНОЙ: пустой stdin (упавший git show) — отказ, карта прежняя", (1, "a: 4\n"),
          (done.returncode, board.read_text(encoding="utf-8")))


PY_DOOR = re.compile(r"""\b\w+\.(?:write|update)_map\(([\w.]+|\w+\("[^"]*"\)), (.+)\)$""", re.M)
SH_DOOR = re.compile(r'python3 "(?:[^"]*/lib/cards\.py|\$CARDS)" --записать-карту ("[^"]*/dev-map\.yaml"|"\$DEVMAP")( < )?')


def bypassing_door(text: str) -> list[str]:
    """Копии текста писателя: в каждой один зов двери карты стал прямой записью."""
    # Архив карты пишется той же дверью, но он не карта — гейт его не судит.
    out = [text[:m.start()] + f"{m[1]}.write_text({m[2]})" + text[m.end():]
           for m in PY_DOOR.finditer(text) if "архив" not in m[1]]
    return out + [text[:m.start()] + (f"cp /dev/stdin {m[1]} < " if m[2] else f"cat > {m[1]}")
                  + text[m.end():] for m in SH_DOOR.finditer(text)]


SHELL_FUNCTION = ('DEVMAP="$PROJECT_DIR/dev-map.yaml"\nput() {\n    python3 - "$S" "$@" <<\'PY\'\n'
                  'import sys\nopen(sys.argv[2], "w").write("")\nPY\n}\n')

GATE_SAMPLES = (
    ("БОЛЬНОЙ: лок взят, запись на месте", HEALTHY_LIBRARY, "scripts/lib/s.py", 1),
    ("БОЛЬНОЙ: своя замена мимо двери", SICK_LIBRARY_REPLACE, "scripts/lib/s.py", 1),
    ("БОЛЬНОЙ: open(карта, 'w')", SICK_LIBRARY_OPEN, "scripts/lib/s.py", 1),
    ("отчёт рядом с картой — здоров", REPORT_LIBRARY, "scripts/lib/s.py", 0),
    ("БОЛЬНОЙ: карта приходит в функцию доводом с чужим именем",
     'from pathlib import Path\nM = Path("x") / "dev-map.yaml"\n'
     'def put(where, t):\n    where.write_text(t)\nput(M, "")\n', "scripts/s.py", 1),
    ("карта стенда во временном каталоге — здорова",
     'import tempfile\nfrom pathlib import Path\ndef f():\n'
     '    with tempfile.TemporaryDirectory() as d:\n'
     '        карта = Path(d) / "dev-map.yaml"\n        карта.write_text("")\n', "scripts/s.py", 0),
    ("БОЛЬНОЙ: оболочка, cp поверх карты",
     'DEVMAP="$PROJECT_DIR/dev-map.yaml"\ncp -p "$OLD" "$DEVMAP"\n', "scripts/s.sh", 1),
    ("БОЛЬНОЙ: оболочка, sed -i по прямому пути",
     'sed -i s/a/b/ "$PROJECT_DIR/dev-map.yaml"\n', "scripts/s.sh", 1),
    ("оболочка, копия карты наружу — здорова",
     'DEVMAP="$PROJECT_DIR/dev-map.yaml"\ncp -p "$DEVMAP" "$OLD"\n', "scripts/s.sh", 0),
    ("БОЛЬНОЙ: карта приходит python внутри функции bash через \"$@\"",
     SHELL_FUNCTION + 'if ! X=$(put "$DEVMAP" gate 2>&1); then :; fi\n', "scripts/s.sh", 1),
    ("та же функция, но пишет она копию карты — здорова",
     SHELL_FUNCTION + 'put "$COPY" "$DEVMAP"\n', "scripts/s.sh", 0),
    ("БОЛЬНОЙ: python внутри bash пишет карту из sys.argv",
     'DEVMAP="$PROJECT_DIR/dev-map.yaml"\npython3 - "$DEVMAP" x <<\'PY\'\nimport sys\n'
     'path, x = sys.argv[1], sys.argv[2]\nopen(path, "w").write(x)\nPY\n', "scripts/s.sh", 1),
)


# Карта приходит писателю доводом командной строки, а называет её только bash рядом.
FLAG_SCRIPT = ('import sys\nfrom pathlib import Path\n'
               'def arg(name):\n    return sys.argv[sys.argv.index(name) + 1]\n'
               'def main():\n    out, old = Path(arg("--после")), Path(arg("--до"))\n    out.write_text("")\nmain()\n')
DEST_SCRIPT = ('import argparse\nap = argparse.ArgumentParser()\nap.add_argument("--карта", dest="live")\n'
               'args = ap.parse_args()\nargs.live.write_text("")\n')
ARGPARSE_SCRIPT = ('import argparse\nap = argparse.ArgumentParser()\nap.add_argument("--out-file")\n'
                   'args = ap.parse_args()\nopen(args.out_file, "w").write("")\n')


def argument_probes(gate) -> None:
    caller = 'DEVMAP="$PROJECT_DIR/dev-map.yaml"\nX=$(python3 "$S/flag.py" --до "$OLD" \\\n  --после "$DEVMAP" --n 1)\n' \
             'python3 "$S/argp.py" --out-file "$DEVMAP"\npython3 "$S/read.py" --до "$DEVMAP"\n' \
             'python3 "$S/dest.py" --карта "$DEVMAP"\n'
    passed = gate.passed_maps([caller])
    for name, script, text, want in (
            ("БОЛЬНОЙ: bash отдаёт карту доводом --после, python пишет её", "flag.py", FLAG_SCRIPT, 1),
            ("БОЛЬНОЙ: то же через argparse", "argp.py", ARGPARSE_SCRIPT, 1),
            ("БОЛЬНОЙ: argparse кладёт довод с картой под другим именем (dest=)", "dest.py", DEST_SCRIPT, 1),
            ("карту отдают доводом --до, а пишут в --после — здоров", "read.py", FLAG_SCRIPT, 0)):
        check(name, want, len(gate.direct_writes(text, f"scripts/{script}", passed.get(script, frozenset()))))


def gate_probes(gate, root: Path) -> None:
    direct = getattr(gate, "direct_writes", None)
    check("гейт судит прямую запись карты: direct_writes", True, callable(direct))
    if direct is None:
        return
    for name, text, path, want in GATE_SAMPLES:
        check(name, want, len(direct(text, path)))

    argument_probes(gate)
    passed = gate.passed_maps(p.read_text(encoding="utf-8", errors="replace")
                              for p in (HERE.parent / "harness").rglob("*.sh"))
    writers = 0
    for path in sorted(p for folder in ("scripts", "harness") for p in (HERE.parent / folder).rglob("*")
                       if p.suffix in (".py", ".sh") and not p.name.startswith("test_")
                       and p.name != "check-map-writers.py"):      # зов двери там — образец в строке
        text = path.read_text(encoding="utf-8", errors="replace")
        copies = bypassing_door(text)
        if not copies:
            continue
        writers += 1
        rel = path.relative_to(HERE.parent).as_posix()
        known = passed.get(Path(gate.owner_of(rel)).name, frozenset())
        clean = len(direct(text, rel, known))
        check(f"{rel}: дверь → прямая запись, копий {len(copies)}: каждая красна",
              [True] * len(copies), [len(direct(c, rel, known)) > clean for c in copies])
    check("писатели найдены разбором дерева", True, writers >= 10)

    tree = gate_tree(root / "tree")
    (tree / "scripts" / "sick.sh").write_text(
        'DEVMAP="$PROJECT_DIR/dev-map.yaml"\nexec 9>"$L/dev-map.lock"\ncat x > "$DEVMAP"\n',
        encoding="utf-8")
    done = run_gate(tree)
    check("БОЛЬНОЙ: прямая запись под локом — код 1, названы файл и дверь", (1, True, True),
          (done.returncode, "scripts/sick.sh" in done.stdout, "write_map" in done.stdout))


def gate_tree(tree: Path) -> Path:
    """Дерево-стенд: гейт под судом и список частей."""
    (tree / "scripts" / "lib").mkdir(parents=True)
    shutil.copy(SUBJECT, tree / "scripts" / "check-map-writers.py")
    for name in ("demon_parts.py", "roots.py"):
        shutil.copy(HERE / "lib" / name, tree / "scripts" / "lib")
    return tree


def run_gate(tree: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(tree / "scripts" / "check-map-writers.py")],
                          capture_output=True, text=True, timeout=120)


PY_ENTRY = """from pathlib import Path
BOARD = Path("x") / "{target}"
PARTS = ("one", "two")
for _part in PARTS:
    exec((Path(__file__).parent / "lib" / f"{prefix}{{_part}}.py").read_text(), globals())
del _part
"""
PART_SAMPLES = (   # имя, файл в BOARD точки входа, первая часть, вторая часть, код, вывод о второй части
    ("БОЛЬНОЙ: имя карты у точки входа, запись в части", "dev-map.yaml", "",
     "\ndef put(t):\n    BOARD.write_text(t)\n", 1, ": строка 3 пишет карту мимо двери"),
    ("БОЛЬНОЙ: имя карты в соседней части", "report.txt", 'PLACE = Path("x") / "dev-map.yaml"\n',
     "def put(t):\n    PLACE.write_text(t)\n", 1, ": строка 2 пишет карту мимо двери"),
    ("БОЛЬНОЙ: часть пишет дверью без лока", "dev-map.yaml", "",
     "def put(t):\n    cards.write_map(BOARD, t)\n", 1, ": строка 2 пишет карту ("),
    ("та же часть пишет отчёт — здорова", "report.txt", "",
     "def put(t):\n    BOARD.write_text(t)\n", 0, ""),
)


def part_probes(root: Path) -> None:
    """Имя карты живёт у точки входа или в соседней части, запись — в части."""
    def verdict(entry: str, files: dict[str, str]) -> subprocess.CompletedProcess:
        tree = gate_tree(Path(tempfile.mkdtemp(dir=root)) / "tree")
        for name, text in files.items():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text(text, encoding="utf-8")
        return run_gate(tree)

    for entry, mask in demon_parts.PY_PARTS.items():
        first, second = mask.replace("*", "one"), mask.replace("*", "two")
        prefix = Path(mask.split("*")[0]).name
        for name, target, one, two, code, said in PART_SAMPLES:
            done = verdict(entry, {entry: PY_ENTRY.format(target=target, prefix=prefix), first: one, second: two})
            check(f"{entry}: {name}", (code, True), (done.returncode, (second + said if said else "чисто") in done.stdout))
    for entry, mask in demon_parts.PARTS.items():
        part = mask.replace("*", "two")
        done = verdict(entry, {entry: 'BOARD="$PROJECT_DIR/dev-map.yaml"\n'
                                      f'source "$HARNESS_SCRIPTS/lib/{Path(part).name}"\n',
                               part: 'put() {\n    cat x > "$BOARD"\n}\n'})
        check(f"{entry}: БОЛЬНОЙ: имя карты у точки входа, запись в части оболочки", (1, True),
              (done.returncode, f"{part}: строка 2 пишет карту мимо двери" in done.stdout))


def load(path: Path):
    spec = importlib.util.spec_from_file_location("map_writers_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def findings(gate, text: str, path: str) -> int:
    return len(gate.находки_в(text, path))


def without_common_lock(text: str) -> str:
    """cards.py whose lock is its own, not the common one: the gate's sick case 2."""
    return text.replace("dev-map.lock", "cards-own.lock")


def writing_by_itself(text: str) -> tuple[str, int]:
    """alert-task.py writing the map by itself instead of through the library."""
    return re.subn(r"cards\.write_cards_locked\(\s*([\w.]+)\s*,[^)]*\)",
                   r"\1.write_text(build(\1.read_text()))", text)


def main() -> int:
    gate = load(SUBJECT)

    print("── образцы: библиотека пишет карту по аргументу (Р-14) ──")
    for name, text, want in (
            ("БОЛЬНОЙ: библиотека пишет карту по аргументу write_text без лока", SICK_LIBRARY, 1),
            ("БОЛЬНОЙ: та же через os.replace без лока", SICK_LIBRARY_REPLACE, 1),
            ("БОЛЬНОЙ: та же через open(…, \"w\") без лока", SICK_LIBRARY_OPEN, 1),
            ("та же библиотека с общим dev-map.lock — здорова", HEALTHY_LIBRARY, 0),
            ("библиотека пишет по аргументу НЕ карту, а отчёт — здорова", REPORT_LIBRARY, 0)):
        check(name, want, findings(gate, text, "scripts/lib/sample.py"))

    print("── копии боевых носителей с поломкой ──")
    cards_text = CARDS.read_text(encoding="utf-8")
    check("cards.py как есть — чист", 0, findings(gate, cards_text, "scripts/lib/cards.py"))
    mutated = without_common_lock(cards_text)
    check("мутация встала: в копии cards.py нет dev-map.lock", False, "dev-map.lock" in mutated)
    check("БОЛЬНОЙ: cards.py без общего лока — красный", True,
          findings(gate, mutated, "scripts/lib/cards.py") >= 1)

    writer_text = WRITER.read_text(encoding="utf-8")
    check("alert-task.py как есть — чист", 0, findings(gate, writer_text, "scripts/alert-task.py"))
    mutated, replaced = writing_by_itself(writer_text)
    check("мутация встала: зов write_cards_locked в копии alert-task.py заменён", 1, replaced)
    # Лок модуль берёт и сам (accept_green_cards), поэтому копию ловит суд записи мимо двери.
    check("alert-task.py как есть — мимо двери не пишет", [], gate.direct_writes(writer_text, "scripts/alert-task.py"))
    check("БОЛЬНОЙ: alert-task.py пишет карту сам, мимо общего писателя — красный", True,
          len(gate.direct_writes(mutated, "scripts/alert-task.py")) >= 1)

    with tempfile.TemporaryDirectory(prefix="map-door-") as tmp:
        print("── дверь записи карты ──")
        door_probes(load(CARDS), Path(tmp))
        print("── гейт: запись мимо двери ──")
        gate_probes(gate, Path(tmp))
        print("── гейт: файл, разрезанный на части ──")
        part_probes(Path(tmp))

    print("── живое дерево и самотест гейта ──")
    done = subprocess.run([sys.executable, str(SUBJECT)], capture_output=True, text=True,
                          cwd=str(HERE.parent), timeout=600)
    check("гейт по живому дереву: код 0, «чисто»", (0, True),
          (done.returncode, "чисто" in done.stdout))
    done = subprocess.run([sys.executable, str(SUBJECT), "--selftest"], capture_output=True,
                          text=True, timeout=120)
    check("самотест гейта зелёный", 0, done.returncode)
    check("самотест гейта несёт случай «библиотека» (К-9)", True,
          "библиотек" in done.stdout.lower())

    print(f"map-writers library: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
