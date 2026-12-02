#!/usr/bin/env python3
"""Проба: выбор берёт проверку, которая ЧИТАЕТ правленый файл данных (правило «читает файл»).

    python3 scripts/test_select_checks_reads.py

Почему. Поезд 0.15.1: правка harness/config/stack.yaml шла очередью с пустым выбором —
«реестр стека» строит путь сегментами (`HERE.parent / "harness" / "config" / "stack.yaml"`),
файл данных в граф «кто зовёт» не входит, и ни одно правило проверку не брало. Правило 4:
проверка задета файлом F вне населения графа (не код), если строковый литерал её файла или
прямо вызываемого им кода (граф глубины из данных) кончается хвостом пути F; голое имя —
только если такое имя в дереве одно. Читателей больше `читатели_потолок` — F не раскрывается,
строка «читатели: F — N проверок, судит полный прогон» уходит в stderr (stdout читают очередь,
поезд и стоп-линия как имена через «|»).

Стенд — make_stand модуля (его STAND_GATES и STAND_CALLS), плюс свои проверки-читатели и
git-индекс (единственность имени судит `git ls-files`). Случаи — отдельной пробой, а не в
самотесте модуля: самотест живёт в файле механизма, пробы пишет вид «тесты».

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py (мутировать КОПИЮ).
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIVE_ROOT = HERE.parent
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
CEILING = 3
REFUSAL = "судит полный прогон"

READERS_GATES = """\
проверка "реестр" python3 scripts/check-reg.py
проверка "реестр-баш" bash scripts/check-reg2.sh
проверка "комментарий" python3 scripts/check-com.py
проверка "через звено" python3 scripts/check-via.py
проверка "через два звена" python3 scripts/check-deep.py
проверка "вне" python3 scripts/check-out.py
проверка "без входов" python3 scripts/check-own.py
проверка "общий-1" python3 scripts/check-shared-1.py
проверка "общий-2" python3 scripts/check-shared-2.py
проверка "общий-3" python3 scripts/check-shared-3.py
проверка "общий-4" python3 scripts/check-shared-4.py
проверка "спека-голая" python3 scripts/check-spec.py
проверка "спека-а" python3 scripts/check-spec-a.py
проверка "чужой хвост" python3 scripts/check-other.py
"""
TWO_SHARED = 'A = ROOT / "harness/config/shared.yaml"\nB = ROOT / "harness/config/three.yaml"\n'
READERS_FILES = {
    # Путь сегментами — литерал без слеша, как у «реестра стека».
    "scripts/check-reg.py": ('from pathlib import Path\n\nROOT = Path(__file__).resolve().parent.parent\n'
                             'REG = ROOT / "harness" / "config" / "reg.yaml"\n'),
    "scripts/check-reg2.sh": '#!/usr/bin/env bash\ncat "$ROOT/harness/config/reg2.yaml"\n',
    "scripts/check-com.py": '# читает "harness/config/com.yaml"\nprint("комментарий")\n',
    "scripts/check-via.py": "import via_lib\n\nvia_lib.run()\n",
    "scripts/via_lib.py": 'PATH = "harness/config/via.yaml"\n\n\ndef run():\n    return PATH\n',
    "scripts/check-deep.py": "import deep_mid\n\ndeep_mid.run()\n",
    "scripts/deep_mid.py": "import deep_leaf\n\n\ndef run():\n    return deep_leaf.PATH\n",
    "scripts/deep_leaf.py": 'PATH = "harness/config/deep.yaml"\n',
    "scripts/check-out.py": 'PATH = "harness/config/out.yaml"\n',
    "scripts/check-own.py": 'PATH = "harness/config/own.yaml"\n',
    "scripts/check-shared-1.py": TWO_SHARED,
    "scripts/check-shared-2.py": TWO_SHARED,
    "scripts/check-shared-3.py": TWO_SHARED,
    "scripts/check-shared-4.py": 'A = ROOT / "harness/config/shared.yaml"\n',
    "scripts/check-spec.py": 'NAME = "spec.md"\n',
    "scripts/check-spec-a.py": 'PATH = "a/spec.md"\n',
    "scripts/check-other.py": 'PATH = "other/reg.yaml"\n',
    # Литерал в хабе всегда_всё: хаб звено-посредник, его тексты не сканируются.
    "scripts/lib/gates_check.sh": '#!/usr/bin/env bash\nproverka() { :; }\ncat "harness/config/hub.yaml"\n',
    "harness/config/reg.yaml": "x: 1\n",
    "harness/config/reg2.yaml": "x: 1\n",
    "harness/config/com.yaml": "x: 1\n",
    "harness/config/via.yaml": "x: 1\n",
    "harness/config/deep.yaml": "x: 1\n",
    "harness/config/hub.yaml": "x: 1\n",
    "harness/config/out.yaml": "x: 1\n",
    "harness/config/own.yaml": "x: 1\n",
    "harness/config/shared.yaml": "x: 1\n",
    "harness/config/three.yaml": "x: 1\n",
    "a/spec.md": "a\n",
    "b/spec.md": "b\n",
}
# Глубина 1 — как боевые данные: литерал на глубине 2 (deep_leaf) вне графа.
READERS_TRAIN = ("выбор_глубина_вызовов: 1\nвне_выбора:\n  - scripts/check-out.py\n"
                 "очередь_без_входов: [без входов]\n")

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


def names(root: Path, *args: str) -> tuple[int, str]:
    return run(root, "--имена", *args)[:2]


def stand(sc, base: Path, name: str, ceiling_line: str, repo: bool) -> Path:
    root = base / name
    sc.make_stand(root, gates=sc.STAND_GATES + READERS_GATES,
                  train=sc.STAND_TRAIN + READERS_TRAIN + ceiling_line)
    sc.make_files(root, READERS_FILES)
    if repo:
        sc.git_in(root, "init", "-q")
        sc.git_in(root, "add", "-A")
        sc.git_in(root, "commit", "-q", "-m", "стенд")
    return root


# Боевой случай берёт путь файла данных РАЗБОРОМ исходника проверки, а не литералом: литерал
# пути в этой пробе сделал бы её восьмым читателем файла при потолке 7, и проба меняла бы вход
# правила, которое судит. Разбор и честнее: переедет файл у реестра — случай поедет за ним.
LIVE_CHECK = "реестр стека"
OWN_NAME = "выбор: читает файл"
SEGMENTS = re.compile(r'HERE\.parent((?:\s*/\s*"[\w.-]+")+)')


def registry_data_file(sc) -> str | None:
    checks = sc.parse_checks((LIVE_ROOT / sc.GATES).read_text(encoding="utf-8"))
    own = next((sc.check_file(c.words) for c in checks if c.name == LIVE_CHECK), None)
    if not own:
        return None
    found = SEGMENTS.search((LIVE_ROOT / own).read_text(encoding="utf-8"))
    return "/".join(re.findall(r'"([\w.-]+)"', found.group(1))) if found else None


def refusal(err: str, f: str, n: int) -> bool:
    return any(line.startswith(f"читатели: {f} — {n} проверок") and REFUSAL in line
               for line in err.splitlines())


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    with tempfile.TemporaryDirectory(prefix="proba-select-reads-") as raw:
        base = Path(raw)
        root = stand(sc, base, "читатели", f"читатели_потолок: {CEILING}\n", repo=True)
        tight = stand(sc, base, "потолок-1", "читатели_потолок: 1\n", repo=True)
        default = stand(sc, base, "без-потолка", "", repo=True)
        loose = stand(sc, base, "не-репозиторий", f"читатели_потолок: {CEILING}\n", repo=False)

        # Стенд судит то, что думает: проверки-читатели — в разборе, файлы данных — в индексе git.
        parsed = {c.name for c in sc.parse_checks((root / sc.GATES).read_text(encoding="utf-8"))}
        check("стенд: проверки-читатели в разборе gates.sh", True,
              {"реестр", "общий-4", "спека-а", "без входов", "эпсилон"} <= parsed)
        listed = subprocess.run(["git", "-C", str(root), "ls-files"], capture_output=True, text=True).stdout.split()
        check("стенд: a/spec.md и b/spec.md в индексе git", True, {"a/spec.md", "b/spec.md"} <= set(listed))

        print("── читает файл ──")
        code, out, _ = run(root, "--очередь", "--файлы", "harness/config/reg.yaml")
        check("1 БОЛЬНОЙ: литерал без слеша (путь сегментами) — --очередь выбирает «реестр», "
              "причина «читает файл»", (0, "реестр ← читает файл ← harness/config/reg.yaml"), (code, out))
        check("2 литерал-путь в bash ($ROOT/…) — выбирает", (0, "реестр-баш"),
              names(root, "--очередь", "--файлы", "harness/config/reg2.yaml"))
        check("3 литерал в комментарии — не выбирает", (0, ""),
              names(root, "--очередь", "--файлы", "harness/config/com.yaml"))
        check("4 литерал в прямом вызываемом (глубина 1) — выбирает", (0, "через звено"),
              names(root, "--очередь", "--файлы", "harness/config/via.yaml"))
        check("4 литерал на глубине 2 при выбор_глубина_вызовов: 1 — не выбирает", (0, ""),
              names(root, "--очередь", "--файлы", "harness/config/deep.yaml"))
        check("5 литерал в хабе всегда_всё — не выбирает ни сам хаб, ни звавших", (0, ""),
              names(root, "--очередь", "--файлы", "harness/config/hub.yaml"))
        check("6 проверка из вне_выбора — не читатель", (0, ""),
              names(root, "--очередь", "--файлы", "harness/config/out.yaml"))
        check("6 из очередь_без_входов при --очередь — не читатель", (0, ""),
              names(root, "--очередь", "--файлы", "harness/config/own.yaml"))
        check("6 из очередь_без_входов без --очередь — читатель", (0, "без входов"),
              names(root, "--файлы", "harness/config/own.yaml"))

        print("── потолок читателей ──")
        code, out, err = run(root, "--очередь", "--имена", "--файлы", "harness/config/shared.yaml")
        check(f"7 БОЛЬНОЙ: читателей {CEILING + 1} при потолке {CEILING} — ни одна не выбрана, отказ в stderr",
              (0, "", True), (code, out, refusal(err, "harness/config/shared.yaml", CEILING + 1)))
        code, out, err = run(root, "--очередь", "--имена", "--файлы", "harness/config/three.yaml")
        check(f"7 читателей ровно {CEILING} — выбраны все, отказа нет",
              (0, "общий-1|общий-2|общий-3", False), (code, out, "читатели:" in err))
        code, out, err = run(tight, "--очередь", "--имена", "--файлы", "harness/config/three.yaml")
        check("8 потолок из данных: читатели_потолок: 1 — те же три читателя отказаны",
              (0, "", True), (code, out, refusal(err, "harness/config/three.yaml", 3)))
        check("8 ключа нет — умолчание 8: все четыре читателя shared.yaml выбраны",
              (0, "общий-1|общий-2|общий-3|общий-4"),
              names(default, "--очередь", "--файлы", "harness/config/shared.yaml"))
        code, out, err = run(root, "--очередь", "--имена", "--файлы",
                             "harness/config/shared.yaml", "harness/config/reg.yaml")
        check("9 --имена при отказе: stdout — только имена через «|», строка отказа — в stderr",
              (0, "реестр", False, True),
              (code, out, "читатели:" in out, refusal(err, "harness/config/shared.yaml", CEILING + 1)))

        print("── хвост пути и единственность имени ──")
        check("10 голое имя spec.md при двух spec.md в дереве — не выбирает; «a/spec.md» — выбирает",
              (0, "спека-а"), names(root, "--очередь", "--файлы", "a/spec.md"))
        check("10 «a/spec.md» не читатель b/spec.md, голое имя не единственно", (0, ""),
              names(root, "--очередь", "--файлы", "b/spec.md"))
        check("10 не репозиторий — единственность не проверить, голое имя выбирает (выбор шире)",
              (0, "спека-голая|спека-а"), names(loose, "--очередь", "--файлы", "a/spec.md"))
        check("11 хвост не совпал: «other/reg.yaml» не читатель harness/config/reg.yaml",
              (0, "реестр"), names(root, "--очередь", "--файлы", "harness/config/reg.yaml"))
        check("12 правка кода (scripts/epsilon.py, голое имя в данных names_data.py) — правило молчит",
              (0, "эпсилон"), names(root, "--очередь", "--файлы", "scripts/epsilon.py"))

        print("── поезд и стоп-линия ──")
        check("13 --поезд — правило действует", (0, "реестр"),
              names(root, "--поезд", "--файлы", "harness/config/reg.yaml"))
        check("13 без флагов (стоп-линия) — правило действует", (0, "реестр"),
              names(root, "--файлы", "harness/config/reg.yaml"))

    print("── боевое дерево ──")
    data_file = registry_data_file(sc)
    check("14 стенд: путь данных «реестра стека» найден разбором его исходника", True,
          data_file is not None and (LIVE_ROOT / data_file).is_file())
    if data_file:
        code, out, _ = run(LIVE_ROOT, "--очередь", "--файлы", data_file)
        rows = out.splitlines()
        check("14 боевое: --очередь по файлу данных «реестра стека» — он выбран правилом «читает файл»",
              (0, True), (code, f"{LIVE_CHECK} ← читает файл ← {data_file}" in rows))
        check("14 проба сама не читатель живого файла данных (её литерал менял бы вход правила)",
              False, any(r.startswith(f"{OWN_NAME} ←") for r in rows))

    print(f"итог: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
