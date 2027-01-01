#!/usr/bin/env python3
"""Проба: автовходы кэша ворот (GATES_AUTO_INPUTS) — проверка без `входы:` берётся из
кэша, только пока не тронуты её код, вызываемые, читаемые файлы, судья и окружение среза.

    python3 scripts/test_gates_auto_inputs.py

Стенд — git-репозиторий во временном каталоге: свой scripts/gates.sh из семи проверок,
копии обёртки scripts/lib/gates_check.sh и помощника scripts/gates_cache.py, свои
LOG_DIR, паспорт (HARNESS_HOME), пакет (HARNESS_STARTER — свой git) и PROJECT_DIR.
Боевые журналы и дерево не трогаются. Что проверка ЗАПУСКАЛАСЬ, судит метка-файл
$MARKS/<имя>: вердикт «из кэша» без новой метки — доказательство, что команда не шла.

Больной случай (риск §8 плана): зелёный вердикт, полученный в срезе (PROJECT_DIR —
дерево А), не отдаётся прогону в живом дереве (PROJECT_DIR — дерево Б), где та же
проверка красна. Ложный зелёный хуже медленного.

Двери для мутаций (мутировать КОПИЮ):
  GATES_AUTO_CACHE_PY — путь помощника кэша (gates_cache.py), он строит ключ;
  GATES_CHECK_LIB     — путь обёртки проверки (gates_check.sh), она решает «из кэша».
Код возврата: 0 — все случаи зелёные, 1 — есть красный.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
from stand import git_with, with_imports  # noqa: E402

CACHE_PY = Path(os.environ.get("GATES_AUTO_CACHE_PY") or ROOT / "scripts/gates_cache.py")
CHECK_LIB = Path(os.environ.get("GATES_CHECK_LIB") or ROOT / "scripts/lib/gates_check.sh")
# Копируются как есть, вместе со всем, что импортируют: разбор проверок, граф «кто зовёт», загрузчик
# конфига, журнал событий.
COPIED = with_imports(ROOT, (
    "scripts/select-checks.py", "scripts/check-who-calls.py", "scripts/lib/config.py", "scripts/lib/demon_parts.py",
    "scripts/lib/stand_copies.py", "scripts/lib/events.sh", "scripts/lib/events.py"))

STAND_GATES = r"""#!/usr/bin/env bash
set -uo pipefail
export LC_ALL=C.UTF-8
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ROOT
cd "$ROOT" || exit 99
. "$ROOT/scripts/lib/gates_check.sh"
проверка "альфа" python3 scripts/check-alpha.py
проверка "бета" bash scripts/check-beta.sh
проверка "красная" python3 scripts/check-red.py
проверка "обход" python3 scripts/check-scan.py
проверка "срез" python3 scripts/check-slice.py
проверка "живая" python3 scripts/check-live.py
проверка "без файла" bash -c 'echo "без файла ок"'
gates_wait_all
echo "=== итог: зелёных $GREEN, красных $RED"
exit "$RED"
"""

MARK_PY = 'import os\nopen(os.path.join(os.environ["MARKS"], "{name}"), "a").write("run\\n")\n'
FILES = {
    "scripts/gates.sh": STAND_GATES,
    # Альфа зовёт библиотеку (граф глубины 1), библиотека читает файл данных литералом.
    "scripts/check-alpha.py": 'import alpha_lib\n\nQUEUE = "scripts/merge-queue.py"\n' + MARK_PY.format(name="альфа") + "alpha_lib.run()\n",
    "scripts/alpha_lib.py": ('from pathlib import Path\n\n\ndef run():\n'
                             '    data = Path("data/alpha.json").read_text()\n'
                             '    print("альфа ок", len(data))\n'),
    "data/alpha.json": "{}\n",
    # Альфа называет точку входа, а файл данных читает её часть.
    # Загрузчик — по нему demon_parts.py узнаёт части. Имя части из двух строк: слитное кэш счёл бы
    # путём из переменной, альфа зависела бы от всего дерева, и случай о части зеленел бы вхолостую.
    "scripts/merge-queue.py": ('from pathlib import Path\n\nPARTS = ("x",)\nfor _part in PARTS:\n'
                               '    _path = Path(__file__).parent / "lib" / (f"merge_queue_{_part}" ".py")\n'
                               '    exec(compile(_path.read_text(), str(_path), "exec"), globals())\n'),
    "scripts/lib/merge_queue_x.py": 'SEEN = "data/part.json"\n',
    "data/part.json": "{}\n",
    "scripts/check-beta.sh": ('#!/usr/bin/env bash\necho run >> "$MARKS/бета"\n'
                              'cat "harness/config/beta.yaml" > /dev/null && echo "бета ок"\n'),
    "harness/config/beta.yaml": "x: 1\n",
    "scripts/check-red.py": MARK_PY.format(name="красная") + 'print("красная падает")\nraise SystemExit(1)\n',
    # Обход каталога: читает не названные литералом файлы — ключ берёт всё дерево.
    "scripts/check-scan.py": ("from pathlib import Path\n\n" + MARK_PY.format(name="обход")
                              + 'print("обход ок", len(sorted(Path("scripts").glob("*.py"))))\n'),
    # Вердикт зависит от проекта по паспорту среды (PROJECT_DIR), а не от файлов дерева ворот.
    "scripts/check-slice.py": ("import os\nfrom pathlib import Path\n\n" + MARK_PY.format(name="срез")
                               + 'flag = Path(os.environ["PROJECT_DIR"], "флаг.txt").read_text().strip()\n'
                               'print("срез", flag)\nraise SystemExit(0 if flag == "ок" else 1)\n'),
    "флаг.txt": "ок\n",
    "scripts/check-live.py": MARK_PY.format(name="живая") + 'print("живая ок")\n',
    "harness/config/gates-live.yaml": 'живое:\n  - проверка: "живая"\n    почему: проба — судит машину\n',
    # Имени data/beta-1.json в коде беты нет — его называет только шаблон.
    "harness/config/release-train.yaml": ('выбор_глубина_вызовов: 1\nвсегда_всё: []\n'
                                          'входы_проб:\n  scripts/check-beta.sh: ["data/beta-*.json"]\n'),
    "data/beta-1.json": "{}\n",
    "harness/config/mechanisms.yaml": "механизмы: []\n",
}
CACHEABLE = ["альфа", "бета", "обход", "срез"]


git = git_with(config=("user.name=t", "user.email=t@t"))


def write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def make_repo(root: Path, files: dict) -> None:
    write(root, files)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "стенд")


def make_stand(base: Path) -> Path:
    stand = base / "стенд"
    write(stand, FILES)
    (stand / "scripts/lib").mkdir(parents=True, exist_ok=True)
    for rel in COPIED:
        shutil.copy(ROOT / rel, stand / rel)
    # Предметы под мутацией — последними: gates_cache.py едет и импортом из списка выше.
    shutil.copy(CACHE_PY, stand / "scripts/gates_cache.py")
    shutil.copy(CHECK_LIB, stand / "scripts/lib/gates_check.sh")
    git(stand, "init", "-q")
    git(stand, "add", "-A")
    git(stand, "commit", "-q", "-m", "стенд")
    return stand


class Run:
    def __init__(self, out: str, rc: int, marks: dict) -> None:
        self.out, self.rc, self.marks = out, rc, marks

    def ran(self) -> set:
        return {name for name, n in self.marks.items() if n}

    def hits(self) -> int:
        found = re.search(r"из кэша (\d+), прогнано", self.out)
        return int(found.group(1)) if found else -1

    def line(self, name: str) -> str:
        return next((ln for ln in self.out.splitlines() if f" · {name}" in ln), "")


class Bench:
    """Стенд со своими LOG_DIR, паспортом, пакетом и метками; run() — один прогон ворот."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.stand = make_stand(base)
        self.logs = base / "журналы"
        self.marks = base / "метки"
        self.home = base / "паспорт"
        self.package = base / "пакет"
        for d in (self.logs, self.marks, self.home):
            d.mkdir()
        (self.home / "install.conf").write_text(f'LOG_DIR="{self.logs}"\n', encoding="utf-8")
        (self.home / "harness.conf").write_text('GATES_CHECK_TIMEOUT_SEC="60"\n', encoding="utf-8")
        make_repo(self.package, {"VERSION": "1\n"})

    def env(self, **extra: str) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GATES_", "HARNESS_"))}
        env.pop("PROJECT_DIR", None)
        env.update(LOG_DIR=str(self.logs), MARKS=str(self.marks), HARNESS_HOME=str(self.home),
                   HARNESS_STARTER=str(self.package), PROJECT_DIR=str(self.stand),
                   GATES_TIMING_DIR=str(self.logs), GATES_JOBS="1", GATES_AUTO_INPUTS="1",
                   HARNESS_EVENTS_LIB=str(ROOT / "scripts/lib/events.py"))
        env.update(extra)
        return env

    def run(self, stand: Path | None = None, **extra: str) -> Run:
        where = stand or self.stand
        for f in self.marks.iterdir():
            f.unlink()
        env = self.env(**extra)
        if stand is not None and "PROJECT_DIR" not in extra:
            env["PROJECT_DIR"] = str(stand)
        done = subprocess.run(["bash", str(where / "scripts/gates.sh")], cwd=where, env=env,
                              capture_output=True, text=True, timeout=300)
        marks = {name: 0 for name in [*CACHEABLE, "красная", "живая"]}
        for f in self.marks.iterdir():
            marks[f.name] = len(f.read_text().splitlines())
        return Run(done.stdout + done.stderr, done.returncode, marks)


def cases(tmp: Path) -> list:
    bench = Bench(tmp)
    stand = bench.stand
    first = bench.run()
    second = bench.run()
    out = [
        ("первый прогон: все семь проверок шли, кэш пуст",
         first.hits() == 0 and first.ran() == {*CACHEABLE, "красная", "живая"}),
        ("БОЛЬНОЙ: второй прогон без правок — четыре кэшируемые из кэша, их команды не шли",
         second.hits() == 4 and second.ran() == {"красная", "живая"}),
        ("красный вердикт не кэшируется: красная шла снова и снова красна",
         "красная" in second.ran() and "ПЛОХО · красная" in second.line("красная")),
        ("проверка из gates-live.yaml не кэшируется и названа причиной",
         "живая" in second.ran() and "не кэш: судит машину" in second.line("живая")),
        ("проверка без файла (bash -c) не кэшируется",
         "не кэш" in second.line("без файла")),
    ]
    # Правка вызываемого (граф глубины 1): пересуд только читателей — альфа и обход всего дерева.
    (stand / "scripts/alpha_lib.py").write_text(
        FILES["scripts/alpha_lib.py"] + "# правка вызываемого\n", encoding="utf-8")
    callee = bench.run()
    out.append(("правка вызываемого: пересуд только альфы и обхода дерева, бета и срез из кэша",
                callee.ran() == {"альфа", "обход", "красная", "живая"} and callee.hits() == 2))
    # Правка файла, который код читает литералом.
    (stand / "data/alpha.json").write_text('{"a": 1}\n', encoding="utf-8")
    data = bench.run()
    out.append(("правка читаемого файла (литерал в вызываемом): альфа пересужена, бета из кэша",
                "альфа" in data.ran() and "бета" not in data.ran()))
    (stand / "data/part.json").write_text('{"p": 1}\n', encoding="utf-8")
    part = bench.run()
    out.append(("БОЛЬНОЙ: правка файла, который литералом читает часть точки входа, — альфа пересужена, бета из кэша",
                "альфа" in part.ran() and "бета" not in part.ran()))
    # Файл, который называет только шаблон входов_проб.
    (stand / "data/beta-1.json").write_text('{"b": 1}\n', encoding="utf-8")
    globbed = bench.run()
    out.append(("БОЛЬНОЙ: правка файла из шаблона входы_проб — бета пересужена, альфа из кэша",
                "бета" in globbed.ran() and "альфа" not in globbed.ran()))
    # Окружение среза: паспорт установки.
    (bench.home / "harness.conf").write_text('GATES_CHECK_TIMEOUT_SEC="61"\n', encoding="utf-8")
    conf = bench.run()
    out.append(("правка harness.conf паспорта — окружение среза: всё пересужено",
                conf.hits() == 0 and set(CACHEABLE) <= conf.ran()))
    # Окружение среза: переменная среды прогона.
    env_var = bench.run(HARNESS_PROBE_FLAVOUR="2")
    out.append(("другая переменная среды прогона — всё пересужено",
                env_var.hits() == 0 and set(CACHEABLE) <= env_var.ran()))
    bench.run()   # прогрев под обычной средой
    # Риск §8: срез (PROJECT_DIR = стенд, флаг «ок») зелёный; живое дерево с флагом «плохо» —
    # та же проверка обязана идти и краснеть, а не взять зелёный среза.
    live_tree = tmp / "живое-дерево"
    make_repo(live_tree, {"флаг.txt": "плохо\n"})
    live = bench.run(PROJECT_DIR=str(live_tree))
    out.append(("БОЛЬНОЙ (§8): зелёный среза не отдан живому дереву — «срез» шёл и красен",
                "срез" in live.ran() and "ПЛОХО · срез" in live.line("срез")))
    # Вид пакета: другой коммит пакета — другое окружение.
    write(bench.package, {"VERSION": "2\n"})
    git(bench.package, "commit", "-qam", "два")
    package = bench.run()
    out.append(("другой коммит пакета (HARNESS_STARTER) — всё пересужено",
                package.hits() == 0 and set(CACHEABLE) <= package.ran()))
    # Судья: правка помощника ключа в стенде.
    helper = stand / "scripts/gates_cache.py"
    helper.write_text(helper.read_text(encoding="utf-8") + "# правка судьи\n", encoding="utf-8")
    judge = bench.run()
    out.append(("правка судьи (gates_cache.py) — всё пересужено",
                judge.hits() == 0 and set(CACHEABLE) <= judge.ran()))
    # Общий кэш (2.2): та же правка дерева по другому пути с тем же LOG_DIR — зелёные взяты.
    git(stand, "add", "-A")
    git(stand, "commit", "-q", "-m", "правки")
    bench.run()
    twin = tmp / "двойник"
    shutil.copytree(stand, twin, symlinks=True)
    shared = bench.run(stand=twin)
    out.append(("общий кэш: копия дерева по другому пути (срез поезда) берёт зелёные под тем же ключом",
                shared.hits() == 4 and not set(CACHEABLE) & shared.ran()))
    # Неотслеживаемый файл проекта: флаг не под git, его правку видит только список
    # неотслеживаемых. Повтор без правки обязан взять из кэша — иначе случай пуст.
    raw_tree = tmp / "дерево-без-флага"
    make_repo(raw_tree, {"README": "флаг не под git\n"})
    write(raw_tree, {"флаг.txt": "ок\n"})
    bench.run(PROJECT_DIR=str(raw_tree))
    raw_again = bench.run(PROJECT_DIR=str(raw_tree))
    write(raw_tree, {"флаг.txt": "плохо\n"})
    raw_bad = bench.run(PROJECT_DIR=str(raw_tree))
    out.append(("правка неотслеживаемого файла проекта: «срез» шёл и красен, зелёный прошлого не взят",
                "срез" not in raw_again.ran() and "срез" in raw_bad.ran() and "ПЛОХО · срез" in raw_bad.line("срез")))
    # Ключ выключен — прежнее поведение.
    off = bench.run(GATES_AUTO_INPUTS="0")
    out.append(("GATES_AUTO_INPUTS=0: из кэша 0, все шли, «входы не описаны»",
                off.hits() == 0 and set(CACHEABLE) <= off.ran() and "входы не описаны" in off.line("альфа")))
    # Срок годности: строки кэша состарены на 25 ч при той же среде. GATES_AUTO_TTL_H
    # в среде не менять — переменная входит в ключ, и промах дал бы сам ключ, а не срок.
    fresh = bench.run()
    cache = bench.logs / "gates-cache.tsv"
    old = str(int(time.time()) - 25 * 3600)
    cache.write_text("".join(re.sub(r"^([^\t]*)\t\d+\t", rf"\1\t{old}\t", ln)
                             for ln in cache.read_text(encoding="utf-8").splitlines(keepends=True)),
                     encoding="utf-8")
    stale = bench.run()
    out.append(("вердикт старше GATES_AUTO_TTL_H (24 ч) не берётся: строки состарены на 25 ч — всё пересужено",
                fresh.hits() == 4 and stale.hits() == 0 and set(CACHEABLE) <= stale.ran()))
    return out


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="gates-auto-") as tmp:
        results = cases(Path(tmp))
    if not results:
        print("ПРОБА ПРОВАЛЕНА: случаев нет")
        return 1
    failed = 0
    for name, ok in results:
        print(f"  {'ок' if ok else 'ПЛОХО'} · {name}")
        failed += not ok
    print(f"итог: {len(results) - failed} из {len(results)}" + (" — КРАСНО" if failed else " — зелёно"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
