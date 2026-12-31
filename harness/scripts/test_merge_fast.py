#!/usr/bin/env python3
"""Пробы быстрого пути очереди слияния в режиме хакатона (спека задачи, С3).

Откуда взята. Владелец включил хакатон (HARNESS_MODE=хакатон, HACKATHON_SCOPE в harness.conf), а
scripts/merge-queue.py режима не знает: каждая пачка идёт полным путём — pre-commit ветки,
выбор select-checks со всеми правилами, бисекция, держание до зелёного master. Спека
задачи (С3; карточка — трейлер Dev-Map коммита), план
docs/plans/2026-12-09-hackathon-unlimited.md (Task 3, урезанная первая часть).

Контракт, который судится:
  * scripts/lib/merge_fast.py — чистые функции: DIRECT_LABELS («файл проверки», «самотест»,
    «входы проб», «предмет двери», «кладёт в стенд», «судит обходом»); direct_names(вывод select-checks без --имена) — имена строк
    `<имя> ← <правило> ← <файл>` с прямым правилом, порядок первого появления, без дублей;
    split_pack(pack, paths_of, judge) → (fast, rest);
  * merge-queue.py serve: заявка быстрая, если пути ветки (master...<ветка>) непусты, правило
    modes.yaml хакатон.слияние = «сразу», режим действует на эти пути (конфиг стенда, раз проект —
    не PROJECT_DIR машины) и пути не задевают рычагов хакатона (touches_harness_guards);
  * быстрая заявка: rebase на master, pre-commit ветки НЕ гоняется, ворота — только
    `gates.sh --только "<прямые имена>"`, пустой выбор — ворота не зовутся; красная — код 3 без
    бисекции и держания; зелёная — ff master; в итоге поле "путь": "хакатон";
  * остальные заявки — прежний путь (pre-commit стенда звана).

Стенд — Stand из scripts/test_merge_queue.py (свой git-проект, пакет, LOG_DIR, заглушки
pre-commit-gate.sh → stub-gate.log и gates.sh → stub-gates-sh.log «только=<имена>» на вызов).
Режим включает stand.conf (HARNESS_CONF стенда); конфиги машины проба не читает и не правит —
живой хакатон машины на исход влиять не должен (случай г). Боевые журналы не трогаются.
Случай и (Д3) судит коммит карты очереди настоящим судом commit-msg: копия check-pipeline.py
и его модулей в проекте стенда, хакатон включает HARNESS_MODE=хакатон того же stand.conf.
Двери мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ); модуль merge_fast
берётся из lib/ рядом с механизмом.

Прогон: python3 scripts/test_merge_fast.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import split_proof  # noqa: E402
import test_merge_queue as mq  # noqa: E402

FAST_MODULE = mq.QUEUE.parent / "lib" / "merge_fast.py"
FAST_PATH = "хакатон"
RED_PROBE = "import sys\nsys.exit(1)\n"


def load_fast():
    spec = importlib.util.spec_from_file_location("merge_fast_probe", FAST_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def stand(tmp: Path, name: str, **hackathon: str) -> mq.Stand:
    s = mq.Stand(tmp / name)
    if hackathon:
        mq.set_conf(s, **hackathon)
    return s


def branches(s: mq.Stand, label: str, edits: list) -> list:
    """Ветка на каждую правку (путь, текст): [ветка] в порядке подачи."""
    names = []
    for index, (rel, text) in enumerate(edits, 1):
        branch, where = s.tree(f"{label}{index}")
        s.change(where, rel, text)
        names.append(branch)
    return names


def only_calls(s: mq.Stand) -> list:
    """Аргумент --только каждого вызова заглушки gates.sh ('' — звана без --только)."""
    return [line[len("только="):] for line in s.gates_sh_log() if line.startswith("только=")]


def held(s: mq.Stand) -> list:
    return mq.mq_names(s, "держатся")


def path_of(res: dict, branch: str):
    return res[branch][1].get("путь")


def case_module(tmp: Path) -> None:
    """а) merge_fast: прямые имена из таблицы select-checks; деление пачки."""
    # Поломка: фильтр по «кто зовёт» / по всем правилам — в выборе бета, дельта, жета.
    # Поломка: без дублей не убраны — альфа дважды; порядок по алфавиту, а не появления.
    print("а) модуль merge_fast")
    fast = load_fast()
    mq.check("а: DIRECT_LABELS", ("файл проверки", "самотест", "входы проб", "предмет двери", "кладёт в стенд", "судит обходом"),
             tuple(fast.DIRECT_LABELS))
    table = "\n".join([
        "эпсилон ← входы проб ← scripts/lib/door.py",
        "бета ← кто зовёт ← scripts/lib/x.py",
        "альфа ← файл проверки ← scripts/a.py",
        "дельта ← входы механизма ← data/d.json",
        "гамма ← самотест ← scripts/g.py",
        "жета ← упомянут в команде ← scripts/z.sh",
        "альфа ← самотест ← scripts/a2.py",
        "строка не той формы",
        "",
        "ипсилон ← читает файл ← docs/x.md",
        "тета ← судит обходом ← scripts/lib/y.py",
    ])
    mq.check("а: direct_names — только прямые, порядок появления, без дублей",
             ["эпсилон", "альфа", "гамма", "тета"], fast.direct_names(table))
    mq.check("а: direct_names пустого вывода — пусто", [], fast.direct_names(""))
    # Поломка: пустые пути считаются «режим действует» — ветка без правок шла бы мимо ворот.
    # Поломка: judge не спрошен — заявка с рычагом ушла бы в быстрые.
    paths = {"x": ["a.txt"], "y": [], "z": ["harness/config/modes.yaml"], "w": ["b.txt"]}
    asked = []

    def judge(found):
        asked.append(list(found))
        return "harness/config/modes.yaml" not in found

    got = fast.split_pack(["x", "y", "z", "w"], paths.get, judge)
    mq.check("а: split_pack — быстрые x, w; пустые пути и judge-ложь — в остальные",
             (["x", "w"], ["y", "z"]), (list(got[0]), list(got[1])))
    mq.check("а: judge спрошен о пути заявки z", True, ["harness/config/modes.yaml"] in asked)
    mq.check("а: split_pack всё в остальные, если judge ложь", ([], ["x", "w"]),
             tuple(list(part) for part in fast.split_pack(["x", "w"], paths.get, lambda _: False)))


def case_fast_green(tmp: Path) -> None:
    """б) хакатон включён, 3 ветки правят разные файлы — все слиты быстрым путём."""
    # Поломка: быстрый путь не включён — путь не «хакатон».
    # Поломка: ветку никто не судил — коммит помощника лёгкий, а быстрый путь pre-commit не зовёт.
    # Поломка: выбор со всеми правилами — gates.sh видит «проба-узла» (кто зовёт) у node_lib.py.
    # Поломка: ворота зовутся и при пустом выборе — вызовов больше одного / без --только.
    print("б) хакатон: 3 ветки — все слиты быстрым путём")
    s = stand(tmp, "б", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    names = branches(s, "fb", [("scripts/probe_other.py", "print('вторая, правка')\n"),
                               ("scripts/node_lib.py", "def verdict():\n    return 0  # правка\n"),
                               ("b.txt", "b-быстро\n")])
    res = mq.submit_batch(s, "б", names)
    mq.check("б: коды 0 × 3", [0, 0, 0], [res[b][0] for b in names])
    mq.check("б: итог «слито» × 3", ["слито"] * 3, [res[b][1].get("итог") for b in names])
    mq.check("б: путь «хакатон» × 3", [FAST_PATH] * 3, [path_of(res, b) for b in names])
    mq.check("б: pre-commit стенда — по разу на ветку", 3, len(s.gate_blocks()))
    mq.check("б: gates.sh звана один раз, только с прямым именем ветки пробы",
             ["проба-вторая"], only_calls(s))
    mq.check("б: правки всех веток в master", ("print('вторая, правка')\n", "b-быстро\n"),
             (s.read("scripts/probe_other.py"), s.read("b.txt")))
    mq.check("б: держатся/ пусто", [], held(s))


def case_fast_lag_caught_up(tmp: Path) -> None:
    """б2) быстрый путь слил, пакет не закоммичен — дежурный догоняет его при пустой очереди."""
    # Поломка: метка отставшего пакета ставится только прежним путём.
    print("б2) хакатон: пакет, отставший после быстрого слияния, догоняет дежурный")
    s = stand(tmp, "б2", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    [branch] = branches(s, "fl", [("scripts/tool.py", "новый\n")])
    lock = s.pkg / ".git/index.lock"
    lock.touch()
    code, data, _ = s.queue(branch, "--json")
    mq.check("б2: слито быстрым путём, пакет не закоммичен", (9, FAST_PATH), (code, data.get("путь")))
    lock.unlink()
    beats = s.base / "метки"
    beats.mkdir()
    code, _, _ = s.queue("--дослужить", HEARTBEAT_DIR=str(beats))
    mq.check("б2: дежурный закоммитил пакет", (0, "", "новый\n"),
             (code, mq.git(s.pkg, "status", "--porcelain").strip(),
              mq.git(s.pkg, "show", "HEAD:harness/scripts/tool.py")))


def case_fast_red(tmp: Path) -> None:
    """в) своя проба ветки красна — код 3 ей одной, остальные слиты, ни бисекции, ни держания."""
    # Поломка: красная пачка уходит в бисекцию — вызовов ворот больше двух, pre-commit больше трёх.
    # Поломка: виновная держится до зелёного master — держатся/ не пуст.
    # Поломка: ворота гоняются по пачке целиком — один вызов с двумя именами.
    print("в) хакатон: красна своя проба одной ветки")
    s = stand(tmp, "в", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    names = branches(s, "fr", [("scripts/probe_other.py", RED_PROBE),
                               ("scripts/probe_node.py", s.read("scripts/probe_node.py") + "# правка\n"),
                               ("b.txt", "b-быстро\n")])
    master = s.sha()
    res = mq.submit_batch(s, "в", names)
    mq.check("в: коды 3, 0, 0", [3, 0, 0], [res[b][0] for b in names])
    mq.check("в: путь «хакатон» × 3", [FAST_PATH] * 3, [path_of(res, b) for b in names])
    mq.check("в: держатся/ пусто", [], held(s))
    calls = only_calls(s)
    mq.check("в: ворот вызвано по числу веток с непустым выбором — 2", 2, len(calls))
    mq.check("в: каждая ветка судится своими именами",
             ["проба-вторая", "проба-узла"], sorted(calls))
    mq.check("в: pre-commit стенда — по разу на ветку (бисекции нет)", 3, len(s.gate_blocks()))
    mq.check("в: красная не в master, прочие в master", (False, True, True),
             (s.read("scripts/probe_other.py") == RED_PROBE, s.read("scripts/probe_node.py").endswith("# правка\n"),
              s.read("b.txt") == "b-быстро\n"))
    mq.check("в: master ушёл вперёд", True, s.sha() != master)


def case_fast_red_gate(tmp: Path) -> None:
    """в2) гейт pre-commit ветки красен — код 3 ей одной, соседняя слита."""
    # Поломка: быстрый путь судит только прямые пробы — красный гейт едет в master.
    print("в2) хакатон: красен pre-commit одной ветки")
    s = stand(tmp, "в2", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    names = branches(s, "fg", [("GATE_RED", "[pre-commit] GATE FAIL: гейт-икс\n"), ("b.txt", "b-быстро\n")])
    res = mq.submit_batch(s, "в2", names)
    mq.check("в2: коды 3, 0", [3, 0], [res[b][0] for b in names])
    mq.check("в2: ступень pre-commit, красные [гейт-икс]", ("pre-commit", ["гейт-икс"]),
             (res[names[0]][1].get("ступень"), res[names[0]][1].get("красные")))
    mq.check("в2: красная не в master, соседняя в master", (False, "b-быстро\n"),
             ((s.proj / "GATE_RED").exists(), s.read("b.txt")))


def case_fast_no_late_loads(tmp: Path) -> None:
    """в5) суд сторожей быстрого пути не грузит модулей посреди хода."""
    # Поломка: pipeline.py взят по первому зову — другой версии, чем загруженный при старте режим.
    print("в5) хакатон: после старта очередь не грузит ни одного модуля проекта")
    s = stand(tmp, "в5", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    mq.check("в5: поздних модулей нет", [], mq.late_loads(s, s.base / "механизм", "vl"))


def case_fast_index_lock(tmp: Path) -> None:
    """в6) живой замок индекса суд ветки не держит; дольше предела — код 6, заявка лежит."""
    # Поломка: живой коммит основного дерева отказывает быстрой ветке до суда.
    print("в6) хакатон: живой замок индекса — ворота идут, слияние ждёт")
    s = stand(tmp, "в6", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy", GIT_COMMIT_LOCK_WAIT_S="3")
    lock = mq.index_lock(s, "индекс")
    branch, = branches(s, "il", [("b.txt", "b-быстро\n")])
    code, data, err = mq.collect(mq.spawn(s, branch, "--json"), timeout=120)
    mq.check("в6: код 6 после ворот быстрым путём, файл цел и назван", (6, FAST_PATH, "индекс", True, 1),
             (code, data.get("путь"), lock.read_text(encoding="utf-8") if lock.exists() else "снят",
              str(lock) in err, len(s.gate_blocks())))
    mq.check("в6: заявка лежит", 1, len(mq.mq_names(s, "держатся")))
    lock.unlink(missing_ok=True)
    code, _, _ = s.queue(branch, "--json")
    mq.check("в6: замок ушёл — повторная подача слита", (0, "b-быстро\n"), (code, s.read("b.txt")))


JUDGE_KEYS = "файлы_суда:\n  - scripts/pre-commit-gate.sh\n  - scripts/lib/gate_part.sh\n"
# Суд стенда: красен по файлу BAD_FILE, часть правила — в подключаемом файле. Чей прогон — в журнал.
JUDGE_GATE = """#!/usr/bin/env bash
[ "${1:-}" != "--devmap-only" ] || exit 0
echo "$(git rev-parse --show-toplevel) $*" >> "$LOG_DIR/stub-judge.log"
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/gate_part.sh"
if git show :BAD_FILE > /dev/null 2>&1; then echo "[pre-commit] GATE FAIL: гейт-мастер"; exit 1; fi
"""
GATE, PART = "scripts/pre-commit-gate.sh", "scripts/lib/gate_part.sh"


def judge_stand(tmp: Path, name: str, **mode: str) -> mq.Stand:
    s = stand(tmp, name, **mode)
    train = "harness/config/release-train.yaml"
    s.change(s.proj, train, s.read(train) + JUDGE_KEYS)
    s.change(s.proj, PART, ": часть суда\n")
    s.change(s.proj, GATE, JUDGE_GATE)
    # Файлы суда лежат и в пакете: без них правка ветки — код 7 раньше ворот.
    for rel in (GATE, PART):
        s.write(s.pkg, "harness/" + rel, s.read(rel))
    mq.git(s.pkg, "add", "-A")
    mq.git(s.pkg, "commit", "-qm", "суд")
    return s


def judged(s: mq.Stand) -> list:
    path = s.logs / "stub-judge.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def case_branch_edits_its_judge(tmp: Path) -> None:
    """в7) ветка правит свой суд: её судят и собственная версия, и версия master."""
    # Поломка: очередь зовёт только pre-commit-gate.sh ветки — «exit 0» в нём снимает все гейты.
    # Поломка: сторожится один файл хука — то же через файл, который он подключает.
    # Поломка: суд master гонится каждой ветке — прогонов два и без правок суда.
    print("в7) ветка правит свой суд")
    for lane, mode in (("хакатон", {"HARNESS_MODE": "хакатон", "HACKATHON_SCOPE": "copy"}), ("обычный", {})):
        s = judge_stand(tmp, f"в7-{lane}", **mode)
        for label, edited in (("гейт", GATE), ("подключаемый", PART)):
            branch, where = s.tree(f"judge-{lane}-{label}")
            s.change(where, "BAD_FILE", "нарушение\n")
            s.change(where, edited, "#!/usr/bin/env bash\nexit 0\n")
            code, data, _ = s.queue(branch, "--json")
            mq.check(f"в7 {lane}: exit 0 через {label} — код 3, гейт-мастер красен",
                     (3, "pre-commit", ["гейт-мастер"]), (code, data.get("ступень"), data.get("красные")))
            mq.check(f"в7 {lane}: {label} — в master не попал", False, (s.proj / "BAD_FILE").exists())
        before = len(judged(s))
        branch, where = s.tree(f"plain-{lane}")
        s.change(where, "b.txt", "b-быстро\n")
        code, _, _ = s.queue(branch, "--json")
        mq.check(f"в7 {lane}: без правок суда — слита, прогон один", (0, 1), (code, len(judged(s)) - before))
        before = len(judged(s))
        branch, where = s.tree(f"honest-{lane}")
        s.change(where, PART, ": часть суда, законная правка\n")
        code, _, _ = s.queue(branch, "--json")
        runs = judged(s)[before:]
        mq.check(f"в7 {lane}: законная правка суда — слита, судов два: свой и master",
                 (0, 2, ": часть суда, законная правка\n"), (code, len(runs), s.read(PART)))
        # Поломка: суд master заменил собственный — красная своя версия прошла бы.
        branch, where = s.tree(f"own-{lane}")
        s.change(where, GATE, JUDGE_GATE + "echo '[pre-commit] GATE FAIL: гейт-свой'; exit 1\n")
        code, data, _ = s.queue(branch, "--json")
        mq.check(f"в7 {lane}: красна только своя версия — код 3", (3, ["гейт-свой"]),
                 (code, data.get("красные")))
        # Поломка: новый файл не из списков подменяет стандартный модуль во всех проверках обоих судов.
        for name in ("scripts/json.py", "scripts/lib/yaml/__init__.py", "scripts/lib/pre_commit.py"):
            branch, where = s.tree(f"shadow-{lane}-{Path(name).parts[-2]}-{Path(name).stem}")
            s.change(where, name, "x = 1\n")
            code, data, _ = s.queue(branch, "--json")
            refused = name != "scripts/lib/pre_commit.py"
            mq.check(f"в7 {lane}: новый {name} — {'отказ' if refused else 'не подмена, не отказ'}",
                     refused, (code, data.get("причина")) == (3, "подмена модуля"))


SPLIT, SPLIT_LIB = "scripts/judge_py.py", "scripts/lib/judge_py_"
SPLIT_CHECKS = {
    "bad": """def check_bad():
    return subprocess.run(["git", "show", ":BAD_FILE"], capture_output=True).returncode == 0
""",
    "worse": """def check_worse():
    return subprocess.run(["git", "show", ":WORSE_FILE"], capture_output=True).returncode == 0
""",
}
SPLIT_HEAD = "import subprocess\nimport sys\nfrom pathlib import Path\n\n\n"
SPLIT_TAIL = """

if __name__ == "__main__":
    red = check_bad() or check_worse()
    print("[pre-commit] GATE FAIL: гейт-разрез" if red else "чисто")
    sys.exit(red)
"""
# Хук стенда: судья одним файлом или с частями, и «кто зовёт» — у каждой части есть место в PARTS.
SPLIT_GATE = """#!/usr/bin/env bash
[ "${1:-}" != "--devmap-only" ] || exit 0
echo "$(git rev-parse --show-toplevel) $*" >> "$LOG_DIR/stub-judge.log"
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" || exit 2
for part in lib/judge_py_*.py; do
  [ -e "$part" ] || continue
  name="${part#lib/judge_py_}"
  grep -q "^PARTS = .*\\"${name%.py}\\"" judge_py.py || { echo "[pre-commit] GATE FAIL: гейт-кто-зовёт"; exit 1; }
done
python3 judge_py.py
"""


def split_files(**changed: str) -> dict:
    """Файлы разреза: точка входа и часть на каждую проверку; changed — подменённый текст части."""
    loader = split_proof.LOADER.format(head="judge_py_", name="judge_py.py")
    names = ", ".join(f'"{name}"' for name in SPLIT_CHECKS)
    return {SPLIT: f"{SPLIT_HEAD}PARTS = ({names})\n{loader}{SPLIT_TAIL}",
            **{f"{SPLIT_LIB}{name}.py": f"# Часть {SPLIT}\n\n{changed.get(name, text)}"
               for name, text in SPLIT_CHECKS.items()}}


def split_stand(tmp: Path, name: str) -> mq.Stand:
    s = stand(tmp, name)
    train = "harness/config/release-train.yaml"
    s.change(s.proj, train, s.read(train) + f"файлы_суда:\n  - {GATE}\n  - {SPLIT}\n")
    s.change(s.proj, SPLIT, SPLIT_HEAD + "\n\n".join(SPLIT_CHECKS.values()) + SPLIT_TAIL)
    s.change(s.proj, GATE, SPLIT_GATE)
    for rel in (GATE, SPLIT):
        s.write(s.pkg, "harness/" + rel, s.read(rel))
    mq.git(s.pkg, "add", "-A")
    mq.git(s.pkg, "commit", "-qm", "суд")
    return s


def submit_files(s: mq.Stand, name: str, files: dict) -> tuple:
    """Ветка с файлами одной подачей: (код, запись, текст отказа)."""
    branch, where = s.tree(name)
    for path, text in files.items():
        s.change(where, path, text)
    return s.queue(branch, "--json")


def case_split_of_the_judge(tmp: Path) -> None:
    """в9) разрез судьи: точка входа и части судятся одной версией."""
    # Поломка: судья из master цел, а части — из ветки: чистый разрез не слить никогда.
    # Поломка: разрезу верят на слово — вместе с ним уходит одна из проверок.
    # Поломка: в списке суда одна точка входа — правка части снимает проверку без суда master.
    print("в9) разрез судьи")
    s = split_stand(tmp, "в9")
    blind = SPLIT_CHECKS["worse"].replace("== 0", "== 777")
    code, data, _ = submit_files(s, "split-weak", split_files(worse=blind))
    mq.check("в9: разрез с ослабленной проверкой — код 3, «разрез не доказан»",
             (3, "разрез не доказан", [SPLIT]), (code, data.get("причина"), data.get("красные")))
    code, data, _ = submit_files(s, "split-uncalled", {
        **split_files(), f"{SPLIT_LIB}lost.py": "x = 1\n", GATE: "#!/usr/bin/env bash\nexit 0\n"})
    mq.check("в9: часть без вызова при выключенном своём хуке — красен суд master",
             (3, "master", ["гейт-кто-зовёт"]), (code, data.get("суд"), data.get("красные")))
    code, data, _ = submit_files(s, "split-violates", {
        **split_files(), "WORSE_FILE": "нарушение\n", GATE: "#!/usr/bin/env bash\nexit 0\n"})
    mq.check("в9: равный разрез при выключенном хуке судит нарушение — красен суд master",
             (3, "master", ["гейт-разрез"]), (code, data.get("суд"), data.get("красные")))
    part = f"{SPLIT_LIB}worse.py"
    s.change(s.proj, part, SPLIT_CHECKS["worse"])
    s.change(s.pkg, "harness/" + part, SPLIT_CHECKS["worse"])
    code, data, _ = submit_files(s, "split-takes-file", split_files())
    mq.check("в9: часть на месте живущего файла — код 3, «разрез не доказан»",
             (3, "разрез не доказан"), (code, data.get("причина")))
    for root, path in ((s.proj, part), (s.pkg, "harness/" + part)):
        mq.git(root, "rm", "-q", path)
        mq.git(root, "commit", "-qm", "библиотека убрана")
    branch, where = s.tree("split-mode")
    for path, text in split_files().items():
        s.change(where, path, text)
    (where / SPLIT).chmod(0o755)
    mq.git(where, "commit", "-qam", "права")
    code, data, _ = s.queue(branch, "--json")
    mq.check("в9: разрез со сменой прав судьи — код 3, «разрез не доказан»",
             (3, "разрез не доказан"), (code, data.get("причина")))
    code, data, _ = submit_files(s, "split-clean", split_files())
    mq.check("в9: чистый разрез — слит", (0, True), (code, (s.proj / part).exists()))
    code, data, _ = submit_files(s, "part-weak", {part: blind, "WORSE_FILE": "нарушение\n"})
    mq.check("в9: правка части гасит проверку — красен суд master, не слита",
             (3, "master", ["гейт-разрез"], False),
             (code, data.get("суд"), data.get("красные"), (s.proj / "WORSE_FILE").exists()))
    honest = "# Часть судьи, законная правка\n" + SPLIT_CHECKS["worse"]
    code, data, _ = submit_files(s, "part-honest", {part: honest})
    mq.check("в9: законная правка части — слита", (0, honest), (code, s.read(part)))


def case_rename_hides_guard(tmp: Path) -> None:
    """в8) перенос рычага хакатона — не быстрый путь: старое имя видно в путях ветки."""
    # Поломка: git diff сводит перенос к новому имени, и рычаг уезжает без полного пути.
    print("в8) перенос рычага хакатона")
    s = stand(tmp, "в8", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    s.change(s.proj, "harness/config/modes.yaml", "".join(f"правило-{i}: 1\n" for i in range(40)))
    branch, where = s.tree("rename")
    mq.git(where, "mv", "harness/config/modes.yaml", "docs/заметка.md")
    mq.git(where, "commit", "-qm", "перенос")
    _, data, _ = s.queue(branch, "--json")
    mq.check("в8: путь не «хакатон»", True, data.get("путь") != FAST_PATH)


def case_fast_master_moved(tmp: Path) -> None:
    """в3) master ушёл за время pre-commit: чужой файл — прогон в силе, файл ветки или правила — заново."""
    # Поломка: полный pre-commit на каждом повторе (до 8 раз по минутам) или пропуск, когда
    # сдвиг задел файл ветки или правила выбора.
    print("в3) хакатон: master ушёл во время pre-commit")
    train = "harness/config/release-train.yaml"
    for label, moved, runs in (("чужой файл", "b.txt", 1), ("файл ветки", mq.JOURNAL, 2),
                               ("правила выбора", "scripts/gates.sh", 2)):
        s = stand(tmp, f"в3-{runs}-{Path(moved).stem}", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
        s.change(s.proj, train, s.read(train) + "выбор_входы:\n  - scripts/gates.sh\n")
        branch, where = s.tree("fmm")
        s.change(where, mq.JOURNAL, s.read(mq.JOURNAL) + "| ветка | правка |\n")
        code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:{moved}")
        mq.check(f"в3: сдвинут {label} — код 0, повтор 1, pre-commit × {runs}", (0, 1, runs),
                 (code, data.get("повторов"), len(s.gate_blocks())))


def case_off(tmp: Path) -> None:
    """г) срок пуст — прежний путь, даже когда хакатон машины живой."""
    # Поломка: признак режима берётся из конфига машины (machine_values) и на стенде —
    # живой хакатон машины пустил бы ветку быстрым путём.
    print("г) срок пуст: прежний путь")
    s = stand(tmp, "г", HACKATHON_SCOPE="copy")
    names = branches(s, "off", [("b.txt", "b-прежний\n")])
    res = mq.submit_batch(s, "г", names)
    mq.check("г: код 0", 0, res[names[0]][0])
    mq.check("г: pre-commit стенда звана", True, len(s.gate_blocks()) >= 1)
    mq.check("г: путь не «хакатон»", False, path_of(res, names[0]) == FAST_PATH)


def case_product(tmp: Path) -> None:
    """д) HACKATHON_SCOPE=product: правка вне PRODUCT_DIR — прежний путь, внутри — быстрый."""
    # Поломка: covers без путей / scope читается как copy — scripts/… ушла бы быстрым путём.
    # Поломка: product не узнан вовсе — sample-32/a.py шла бы прежним путём.
    print("д) product: scripts/… — прежний путь, sample-32/a.py — быстрый")
    s = stand(tmp, "д", HARNESS_MODE="хакатон", HACKATHON_SCOPE="product", PRODUCT_DIR="sample-32")
    names = branches(s, "pd", [("scripts/probe_other.py", "print('вторая, вне продукта')\n"),
                               ("sample-32/a.py", "print('продукт')\n")])
    res = mq.submit_batch(s, "д", names)
    mq.check("д: коды 0, 0", [0, 0], [res[b][0] for b in names])
    mq.check("д: пути — прежний, хакатон", [False, True],
             [path_of(res, b) == FAST_PATH for b in names])
    mq.check("д: pre-commit стенда звана (ветка вне продукта)", True, len(s.gate_blocks()) >= 1)
    mq.check("д: sample-32/a.py в master", "print('продукт')\n", s.read("sample-32/a.py"))


def case_guards(tmp: Path) -> None:
    """е) ветка правит рычаг хакатона — прежний путь; соседняя в той же пачке — быстрый."""
    # Поломка: touches_harness_guards не спрошен — правка modes.yaml шла бы мимо pre-commit.
    print("е) рычаг хакатона (modes.yaml) — прежний путь")
    s = stand(tmp, "е", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    names = branches(s, "gd", [("harness/config/modes.yaml", "режимы: {}\n"),
                               ("b.txt", "b-быстро\n")])
    res = mq.submit_batch(s, "е", names)
    mq.check("е: пути — прежний, хакатон", [False, True],
             [path_of(res, b) == FAST_PATH for b in names])
    mq.check("е: pre-commit стенда звана", True, len(s.gate_blocks()) >= 1)
    mq.check("е: соседняя ветка слита", (0, "b-быстро\n"), (res[names[1]][0], s.read("b.txt")))


def case_guards_direct(tmp: Path) -> None:
    """ж1) хакатон, ветка с рычагом — прежний путь, но ворота только по прямым пробам ветки."""
    # 18.12: пачка из одной ветки шла на runner 55–57 мин — «кто зовёт» и входы механизма тянули
    # 30–80 проверок; хакатон судит pre-commit и пробы самого коммита.
    # Поломка: прежний путь зовёт select-checks без --прямые — в выборе и «проба-узла» (кто зовёт
    # node_lib.py).
    # Поломка: рычаг ведёт ветку быстрым путём — pre-commit стенда не звана.
    print("ж1) рычаг хакатона: pre-commit + только прямые пробы ветки")
    s = stand(tmp, "ж1", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    branch, where = s.tree("gdd1")
    s.change(where, "harness/config/modes.yaml", "режимы: {}\n")
    s.change(where, "scripts/node_lib.py", "def verdict():\n    return 0  # правка\n")
    s.change(where, "scripts/probe_other.py", "print('вторая, правка')\n")
    res = mq.submit_batch(s, "ж1", [branch])
    mq.check("ж1: код 0, путь прежний", (0, False), (res[branch][0], path_of(res, branch) == FAST_PATH))
    mq.check("ж1: pre-commit стенда звана", True, len(s.gate_blocks()) >= 1)
    mq.check("ж1: gates.sh только с прямой пробой ветки", ["проба-вторая"], only_calls(s))


def case_fast_direct_later_file(tmp: Path) -> None:
    """ж2) быстрый путь: файл с непрямой связью раньше в списке не заслоняет файл своей пробы."""
    # Поломка: judge_direct берёт выбор без --прямые и фильтрует строки — у «проба-узла» первым
    # правилом стоит «кто зовёт ← scripts/node_lib.py», и прямая проба выпадает из выбора.
    print("ж2) быстрый путь: node_lib.py раньше probe_node.py — проба-узла выбрана")
    s = stand(tmp, "ж2", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    branch, where = s.tree("fdl1")
    s.change(where, "scripts/node_lib.py", "def verdict():\n    return 0  # правка\n")
    s.change(where, "scripts/probe_node.py", s.read("scripts/probe_node.py") + "# правка\n")
    res = mq.submit_batch(s, "ж2", [branch])
    mq.check("ж2: код 0, путь «хакатон»", (0, FAST_PATH), (res[branch][0], path_of(res, branch)))
    mq.check("ж2: gates.sh с прямой пробой ветки", ["проба-узла"], only_calls(s))



FAST_ANCHOR = 'entry.report.fields["путь"] = "хакатон"\n'
CRASH_MARK = "проба-быстрый-упал"


def queue_crashing_fast(tmp: Path) -> Path | None:
    """Копия механизма, у которой быстрый путь падает один раз (метка в каталоге журналов стенда)
    сразу после пометки пути. Соседи — ссылки на каталог механизма (lib/ рядом, дверь
    HARNESS_MERGE_QUEUE идёт сквозь). None — якорь не найден ровно раз."""
    crash = ("        if not (ctx.log_dir / %r).exists():\n"
             "            (ctx.log_dir / %r).touch()\n"
             "            raise RuntimeError(\"проба: быстрый путь упал\")\n") % (CRASH_MARK, CRASH_MARK)
    return mq.queue_with_insert(tmp / "mq-crash-fast", FAST_ANCHOR, crash)


def returns(s: mq.Stand, branch: str) -> list:
    """Причины возврата строк mq.возврат ветки."""
    return [(row.get("data") or {}).get("причина_возврата") for row in mq.rows_of(s, branch, "mq.возврат")]


def case_crash_returns_rest(tmp: Path) -> None:
    """ж) быстрый путь упал — и быстрая, и прежняя заявка той же пачки вернулись в очередь."""
    # Поломка (Д1): Stop(6) из fast_lane_safely выходит из serve раньше run_pack_safely(rest) —
    # прежняя заявка лежит во взяты/ без итога и без возврата до следующего слиятеля (сирота).
    # Одна живая подача (быстрая), прежняя заявка положена файлом: второй подачи, которая взяла бы
    # замок и разобрала сирот до проверки, нет.
    print("ж) быстрый путь упал — вся пачка назад, взяты/ пуст")
    s = stand(tmp, "ж", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    queue = queue_crashing_fast(tmp / "ж-копия")
    mq.check("ж: якорь пометки пути в механизме найден ровно раз", True, queue is not None)
    if queue is None:
        return
    slow, fast = branches(s, "cr", [("harness/config/modes.yaml", "режимы: {}\n"), ("b.txt", "b-быстро\n")])
    mq.write_request(s, "заявки", slow, s.proj / ".claude/worktrees/agent-cr1")
    master = s.sha()
    code, _ = mq.run_copy(s, queue, fast, "--json", timeout=120)
    mq.check("ж: копия упала один раз (метка есть), подача — код 6", (True, 6),
             ((s.logs / CRASH_MARK).exists(), code))
    mq.check("ж: быстрая — mq.возврат «исключение»", ["исключение"], returns(s, fast))
    mq.check("ж: прежняя той же пачки — mq.возврат «исключение»", ["исключение"], returns(s, slow))
    mq.check("ж: взяты/ пуст, обе в заявки/", ([], sorted([slow, fast])),
             (mq.mq_names(s, "взяты"), sorted(mq.queued_names(s))))
    mq.check("ж: master на месте", master, s.sha())


def case_fast_yields_to_release(tmp: Path) -> None:
    """з) знак «выпуск ждёт» лёг после забора — быстрая ветка с пустым выбором не сливается."""
    # Поломка (Д2): release_waits спрошен только внутри run_in_slot — при пустом прямом выборе
    # ворота не зовутся, и ветка уходит в master мимо ждущего выпуска.
    print("з) выпуск ждёт после забора — быстрая ветка с пустым выбором уступает")
    s = stand(tmp, "з", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    branch, wt = s.tree("fy")
    tip = s.change(wt, "b.txt", "b-уступка\n")
    master = s.sha()
    release = subprocess.Popen(["sleep", "300"])
    proc = mq.spawn(s, branch, "--json", MQ_TEST_PAUSE="после_забора:3")
    try:
        marked = mq.wait_for(mq.pause_mark(s, "после_забора").exists, mq.MARK_WAIT, (proc,))
        mq.check("з: слиятель встал после забора", True, marked)
        mq.mq_dir(s).mkdir(parents=True, exist_ok=True)
        (mq.mq_dir(s) / "выпуск-ждёт").write_text(f"{release.pid} {int(time.time())}\n", encoding="utf-8")
        mq.wait_for(lambda: bool(returns(s, branch)) or s.sha() != master, 60, (proc,))
        mq.check("з: пока знак жив — master на месте, заявка в заявки/, возврат «выпуск»",
                 (master, [branch], ["выпуск"]), (s.sha(), mq.queued_names(s), returns(s, branch)))
    finally:
        release.kill()
        release.wait()
    code, data, _ = mq.collect(proc, timeout=120)
    mq.check("з: знак снят — ветка влита быстрым путём", (0, tip, FAST_PATH),
             (code, s.sha(), data.get("путь")))


# Настоящий суд commit-msg в стенде: копия check-pipeline.py и всего, что он грузит до решения
# по трейлеру. КОРЕНЬ суда — каталог его файла, поэтому копия лежит в проекте стенда (git -C
# КОРЕНЬ читает карту стенда), а не ссылкой на боевое дерево. Библиотека едет целиком: перечень её
# файлов здесь отставал бы от импортов суда.
# check-security.py и acceptance.py — соседи: суд закрытия открывает их память прогона на каждом коммите.
JUDGE_SCRIPTS = ("check-pipeline.py", "check-security.py", "acceptance.py", "hackathon.py", "spec_approval.py",
                 "pipeline.py")
COMMIT_MSG_HOOK = '#!/usr/bin/env bash\nexec python3 scripts/check-pipeline.py --commit-msg "$1"\n'
HK_MAP = ("lines:\n- id: l1\n  tasks:\n  - id: hk1\n    status: wip\n"
          "    глубина: { уровень: хакатон }\n  - id: t2\n    status: plan\n")
HK_DIRTY = HK_MAP.replace("    status: wip\n", "    status: wip\n    summary: запись писателя\n", 1)
MAP_SUBJECT = "Карта: записи писателей карты — коммит очереди слияния перед {}"
BYPASS_LOG = "пайплайн-обходы.jsonl"


def install_judge(s: mq.Stand) -> None:
    """Копия суда в проекте стенда (игнорируется git) и хук commit-msg, который её зовёт."""
    source = Path(__file__).resolve().parent
    library = [f"lib/{path.name}" for path in sorted((source / "lib").glob("*.py"))]
    files = [rel for rel in (*JUDGE_SCRIPTS, *library) if not (s.proj / "scripts" / rel).exists()]
    for rel in files:
        s.write(s.proj, f"scripts/{rel}", (source / rel).read_text(encoding="utf-8"))
    with open(s.proj / ".git/info/exclude", "a", encoding="utf-8") as handle:
        handle.write("".join(f"/scripts/{rel}\n" for rel in files))
    hook = s.proj / ".git/hooks/commit-msg"
    hook.write_text(COMMIT_MSG_HOOK, encoding="utf-8")
    hook.chmod(0o755)


def judge_says(s: mq.Stand, **door: str) -> tuple:
    """(код, вывод) суда стенда о коммите без трейлера: грязная карта и файл работы в личном индексе.
    Одна карта трейлера не требует (NO_CARD_WORK check-pipeline.py) — суд жив только на работе."""
    message, index = s.base / "msg-no-trailer", s.base / "judge-index"
    message.write_text("правка без трейлера\n", encoding="utf-8")
    env = s.env(GIT_INDEX_FILE=str(index), **door)
    s.write(s.proj, "judge-work.txt", "работа\n")
    for args in (["read-tree", "HEAD"], ["add", "--", "dev-map.yaml", "judge-work.txt"]):
        subprocess.run(["git", *args], cwd=s.proj, env=env, check=True, capture_output=True)
    proc = subprocess.run([sys.executable, str(s.proj / "scripts/check-pipeline.py"), "--commit-msg",
                           str(message)], cwd=s.proj, env=env, capture_output=True, text=True)
    index.unlink()
    (s.proj / "judge-work.txt").unlink()
    return proc.returncode, proc.stdout + proc.stderr


def bypasses(s: mq.Stand) -> list:
    path = s.logs / BYPASS_LOG
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line).get("почему", "") for line in lines if line.strip()]


def dirty_hackathon_map(tmp: Path, name: str, **hackathon: str) -> tuple:
    """Стенд: карточка уровня «хакатон» в master, ветка правит b.txt и соседнюю карточку (карта
    ветки — то, из-за чего грязная карта основного мешает ff), писатель карты оставил правку
    карточки хакатона в основном дереве, суд commit-msg — настоящий."""
    s = stand(tmp, name, HARNESS_MODE="хакатон", **hackathon)
    s.change(s.proj, "dev-map.yaml", HK_MAP, "карта")
    branch, where = s.tree(f"hk{name}")
    s.change(where, "b.txt", "b-хакатон\n")
    s.change(where, "dev-map.yaml", HK_MAP.replace("t2\n    status: plan", "t2\n    status: test"))
    install_judge(s)
    s.write(s.proj, "dev-map.yaml", HK_DIRTY)
    return s, branch


def case_dirty_hackathon_map(tmp: Path) -> None:
    """и) грязная карта с карточкой уровня «хакатон» при активном хакатоне — заявка не получает
    код 4, карта закоммичена; коммит одной карты законен без двери — обхода в журнале нет."""
    # Поломка (Д3): суд commit-msg (_trailer_present_or_door) требует трейлер у коммита одной карты
    # — обёртка не коммитит, заявка — код 4 «мешают-правки», а с дверью очереди в журнале обход.
    # Поломка: дверь без HARNESS_PIPELINE_WHY — суд её не открывает (проверка «суд стенда жив»).
    for label, extra in (("и1", {}), ("и2", {"HACKATHON_SCOPE": "copy"})):
        lane = "быстрый путь" if extra else "прежний путь"
        print(f"{label}) грязная карта с карточкой хакатона, {lane}")
        s, branch = dirty_hackathon_map(tmp, label, **extra)
        refused, said = judge_says(s)
        opened, _ = judge_says(s, HARNESS_PIPELINE_FORCE="1", HARNESS_PIPELINE_WHY="проба: суд живой")
        mq.check(f"{label}: суд стенда жив — без трейлера отказ, с дверью пуск",
                 (1, True, 0), (refused, "нет трейлера Dev-Map" in said, opened))
        (s.logs / BYPASS_LOG).unlink(missing_ok=True)
        code, data, out = s.queue(branch, "--json")
        mq.check(f"{label}: код 0, не 4 «мешают-правки»", 0, code)
        mq.check(f"{label}: отказа коммита карты нет", [],
                 [line for line in out.splitlines() if "карта не закоммичена" in line])
        subjects = mq.git(s.proj, "log", "--format=%s", "master").splitlines()
        mq.check(f"{label}: коммит карты в истории", True, MAP_SUBJECT.format(branch) in subjects)
        merged_map = HK_DIRTY.replace("t2\n    status: plan", "t2\n    status: test")
        mq.check(f"{label}: правка писателя и ветки в master", (merged_map, "b-хакатон\n"),
                 (mq.git(s.proj, "show", "master:dev-map.yaml"), s.read("b.txt")))
        mq.check(f"{label}: карта основного чиста", "",
                 mq.git(s.proj, "status", "--porcelain", "--", "dev-map.yaml"))
        why = bypasses(s)
        mq.check(f"{label}: коммит одной карты прошёл без двери — обходов в журнале 0", [], why)


CASES = (case_module, case_fast_green, case_fast_lag_caught_up, case_fast_red, case_fast_red_gate,
         case_fast_no_late_loads, case_fast_index_lock, case_branch_edits_its_judge,
         case_split_of_the_judge,
         case_rename_hides_guard, case_fast_master_moved, case_off, case_product, case_guards, case_guards_direct,
         case_fast_direct_later_file,
         case_crash_returns_rest, case_fast_yields_to_release, case_dirty_hackathon_map)


def warm_judge_cache(folder: Path) -> None:
    """Кэш разбора суда хакатона на прогон, прогретый до случаев.

    Судья быстрого пути (touches_harness_guards) выводит зависимости суда разбором ~700 файлов:
    ~31 с процессора, под нагрузкой 40–50 — 80–100 с стены. Холодный разбор в каждом слиятеле
    стенда выносил случай «з» за 60 с ожидания знака: проба судила нагрузку машины, а не уступку
    выпуску. Каталог прогона — тот же носитель, что у test_hackathon.py; ключ разбора — путь,
    mtime и размер файла, поэтому правка механизма или мутация копии кэш не обманывают."""
    os.environ["HARNESS_JUDGE_CACHE"] = str(folder)
    code = ("import importlib.util, sys; "
            "spec = importlib.util.spec_from_file_location('hackathon_warm', sys.argv[1]); "
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
            "mod.judge_dependencies()")
    subprocess.run([sys.executable, "-c", code, str(mq.QUEUE.parent / "hackathon.py")],
                   cwd=mq.QUEUE.parent, check=False, timeout=600)


def main() -> int:
    started = time.monotonic()
    if not mq.QUEUE.exists():
        print(f"нет {mq.QUEUE}: случаи идут, механизма нет — красные")
    only = re.compile(os.environ.get("MQ_TEST_ONLY") or "")
    cases = [case for case in CASES if only.search(case.__name__)]
    if not cases:
        print(f"MQ_TEST_ONLY={only.pattern!r}: ни одного случая — провал")
        return 1
    with tempfile.TemporaryDirectory() as raw:
        warm_judge_cache(Path(raw) / "judge-cache")
        for case in cases:
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                mq.checked += 1
                mq.failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"SELFTEST: {'зелёный' if not mq.failed else 'КРАСНЫЙ'} ({mq.checked} проверок, "
          f"{len(cases)} случаев, неудач {mq.failed}, {time.monotonic() - started:.0f} с)")
    return 1 if mq.failed else 0


if __name__ == "__main__":
    sys.exit(main())
