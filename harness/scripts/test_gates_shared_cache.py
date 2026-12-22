#!/usr/bin/env python3
"""Проба: кэш ворот общий для очереди, поезда и постоянного прогона (Ф2.2 плана
«поезд каждый час») — зелёный вердикт лежит под ключом содержимого, а не пути дерева.

    python3 scripts/test_gates_shared_cache.py

Стенд повторяет то, как ворота зовут на деле. Дерево очереди (mq-*): worktree с HEAD на
базе, ветка развёрнута `read-tree --reset -u` (как merge-queue.py), в среде
HARNESS_GATE_RANGE и HARNESS_PIPELINE_DEV_MAP пачки. Срез поезда (release-train-*):
worktree на коммите слияния — другой sha, то же дерево. Пакет в обоих — «вид пакета»
(свой .git с alternates на объекты пакета, как train_package_view) по своему пути. LOG_DIR
и паспорт — общие. Что проверка ЗАПУСКАЛАСЬ, судит метка-файл $MARKS/<имя>.

Ложный зелёный хуже медленного: проба судит и попадание (то же содержимое — из кэша), и
промах (иное содержимое, иной пакет, иная переменная, которую проверка читает — пересуд).

Двери для мутаций (мутировать КОПИЮ) — те же, что у test_gates_auto_inputs.py:
  GATES_AUTO_CACHE_PY — путь помощника кэша (gates_cache.py), он строит ключ;
  GATES_CHECK_LIB     — путь обёртки проверки (gates_check.sh), она решает «из кэша».
Код возврата: 0 — все случаи зелёные, 1 — есть красный.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gates_auto_inputs import (CACHE_PY, CHECK_LIB, COPIED, MARK_PY, ROOT, Run,  # noqa: E402
                                    git, make_repo, write)

STAND_GATES = r"""#!/usr/bin/env bash
set -uo pipefail
export LC_ALL=C.UTF-8
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export ROOT
cd "$ROOT" || exit 99
. "$ROOT/scripts/lib/gates_check.sh"
проверка "альфа" python3 scripts/check-alpha.py
проверка "обход" python3 scripts/check-scan.py
проверка "корень" python3 scripts/check-root.py --repo "$ROOT"
проверка "механизм" python3 scripts/check-mech.py
проверка "пакет" python3 scripts/check-package.py
проверка "конвейер" python3 scripts/check-range.py
проверка "глубокий диапазон" python3 scripts/check-range-deep.py
проверка "диапазон механизма" python3 scripts/check-range-mech.py
проверка "красная" python3 scripts/check-red.py
gates_wait_all
echo "=== итог: зелёных $GREEN, красных $RED"
exit "$RED"
"""

FILES = {
    "scripts/gates.sh": STAND_GATES,
    # Читает файл литералом и красна, если он не «{}»: правка входа обязана дать пересуд.
    "scripts/check-alpha.py": ("from pathlib import Path\n\n" + MARK_PY.format(name="альфа")
                               + 'data = Path("data/alpha.json").read_text().strip()\n'
                               'print("альфа", data)\nraise SystemExit(0 if data == "{}" else 1)\n'),
    "data/alpha.json": "{}\n",
    # Обходит каталог — в ключ идёт состояние всего дерева.
    "scripts/check-scan.py": ("from pathlib import Path\n\n" + MARK_PY.format(name="обход")
                              + 'print("обход ок", len(sorted(Path("scripts").glob("*.py"))))\n'),
    # Корень дерева — доводом команды, как «секреты», «гигиена» в боевом gates.sh.
    "scripts/check-root.py": MARK_PY.format(name="корень") + 'print("корень ок")\n',
    # Механизм с полем `входы:` — ключ v1 (mechanisms.yaml), не автовходы.
    "scripts/check-mech.py": ("from pathlib import Path\n\n" + MARK_PY.format(name="механизм")
                              + 'print("механизм", Path("data/mech.txt").read_text().strip())\n'),
    "data/mech.txt": "м\n",
    # Судит пакет (HARNESS_STARTER): другой sha пакета обязан дать пересуд, а VERSION 2 — красный.
    "scripts/check-package.py": ("import os\nfrom pathlib import Path\n\n" + MARK_PY.format(name="пакет")
                                 + 'v = Path(os.environ["HARNESS_STARTER"], "VERSION").read_text().strip()\n'
                                 'print("пакет", v)\nraise SystemExit(0 if v == "1" else 1)\n'),
    # Читает диапазон пачки из среды: его вердикт годен только при том же диапазоне.
    "scripts/check-range.py": ("import os\n\n" + MARK_PY.format(name="конвейер")
                               + 'print("конвейер", os.environ.get("HARNESS_GATE_RANGE", "-"))\n'),
    # Диапазон читает вызываемый помощник, не сам файл проверки: автовходы видят его по графу
    # вызовов, механизм с `входы:` — по своим входам.
    "scripts/range-helper.py": 'import os\nprint("диапазон", os.environ.get("HARNESS_GATE_RANGE", "-"))\n',
    "scripts/check-range-deep.py": ("import subprocess\n\n" + MARK_PY.format(name="глубокий диапазон")
                                    + 'subprocess.run(["python3", "scripts/range-helper.py"], check=True)\n'),
    "scripts/check-range-mech.py": ("import subprocess\n\n" + MARK_PY.format(name="диапазон механизма")
                                    + 'subprocess.run(["python3", "scripts/range-helper.py"], check=True)\n'),
    "scripts/check-red.py": MARK_PY.format(name="красная") + 'print("красная падает")\nraise SystemExit(1)\n',
    "harness/config/gates-live.yaml": "живое: []\n",
    "harness/config/release-train.yaml": "выбор_глубина_вызовов: 1\nвсегда_всё: []\nвходы_проб: {}\n",
    "harness/config/mechanisms.yaml": ("механизмы:\n- файл: scripts/check-mech.py\n"
                                       "  входы:\n  - data/mech.txt\n"
                                       "- файл: scripts/check-range-mech.py\n"
                                       "  входы:\n  - scripts/range-helper.py\n"),
    "заметка.txt": "база\n",
}
GREEN = ["альфа", "обход", "корень", "механизм", "пакет", "конвейер", "глубокий диапазон", "диапазон механизма"]
RANGE_READERS = {"конвейер", "глубокий диапазон", "диапазон механизма"}
# Не читают ни диапазона пачки, ни пакета, ни правленного в (б) файла.
NEUTRAL = ["корень", "механизм"]


def out_of(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def package_view(package: Path, sha: str, where: Path) -> Path:
    """Как train_package_view: пустой .git, alternates на объекты пакета, отрыв на sha."""
    git(where.parent, "init", "-q", str(where))
    objects = out_of(package, "rev-parse", "--path-format=absolute", "--git-common-dir") + "/objects"
    (where / ".git/objects/info/alternates").write_text(objects + "\n", encoding="utf-8")
    git(where, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", sha)
    return where


class Stand:
    """Репозиторий стенда, дерево очереди, срез поезда, пакет и общий LOG_DIR."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.repo = base / "проект"
        write(self.repo, FILES)
        (self.repo / "scripts/lib").mkdir(parents=True, exist_ok=True)
        shutil.copy(CACHE_PY, self.repo / "scripts/gates_cache.py")
        shutil.copy(CHECK_LIB, self.repo / "scripts/lib/gates_check.sh")
        for rel in COPIED:
            shutil.copy(ROOT / rel, self.repo / rel)
        git(self.repo, "init", "-q")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "база")
        self.base_sha = out_of(self.repo, "rev-parse", "HEAD")
        write(self.repo, {"заметка.txt": "пачка\n"})
        git(self.repo, "commit", "-qam", "пачка")
        self.tip = out_of(self.repo, "rev-parse", "HEAD")
        # Слияние поезда: то же дерево, что у ветки пачки, но другой коммит.
        tree = out_of(self.repo, "rev-parse", "HEAD^{tree}")
        self.merge = out_of(self.repo, "-c", "user.name=t", "-c", "user.email=t@t",
                            "commit-tree", tree, "-p", self.tip, "-m", "слияние")
        self.logs, self.marks, self.home = base / "журналы", base / "метки", base / "паспорт"
        for d in (self.logs, self.marks, self.home):
            d.mkdir()
        (self.home / "install.conf").write_text(f'LOG_DIR="{self.logs}"\n', encoding="utf-8")
        (self.home / "harness.conf").write_text('GATES_CHECK_TIMEOUT_SEC="60"\n', encoding="utf-8")
        self.package = base / "пакет"
        make_repo(self.package, {"VERSION": "1\n"})
        self.package_sha = out_of(self.package, "rev-parse", "HEAD")

    def queue_tree(self, name: str) -> Path:
        where = self.base / name
        git(self.repo, "worktree", "add", "-q", "--detach", str(where), self.base_sha)
        git(where, "read-tree", "--reset", "-u", self.tip)
        return where

    def train_tree(self, name: str) -> Path:
        where = self.base / name
        git(self.repo, "worktree", "add", "-q", "--detach", str(where), self.merge)
        return where

    def view(self, name: str, sha: str | None = None) -> Path:
        return package_view(self.package, sha or self.package_sha, self.base / name)

    def run(self, tree: Path, view: Path, **extra: str) -> Run:
        for f in self.marks.iterdir():
            f.unlink()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GATES_", "HARNESS_", "MQ_"))}
        env.update(LOG_DIR=str(self.logs), MARKS=str(self.marks), HARNESS_HOME=str(self.home),
                   HARNESS_STARTER=str(view), PROJECT_DIR=str(tree),
                   GATES_TIMING_DIR=str(self.logs), GATES_JOBS="1", GATES_AUTO_INPUTS="1",
                   HARNESS_EVENTS_LIB=str(ROOT / "scripts/lib/events.py"))
        env.update(extra)
        done = subprocess.run(["bash", str(tree / "scripts/gates.sh")], cwd=tree, env=env,
                              capture_output=True, text=True, timeout=300)
        marks = {name: 0 for name in [*GREEN, "красная"]}
        for f in self.marks.iterdir():
            marks[f.name] = len(f.read_text().splitlines())
        return Run(done.stdout + done.stderr, done.returncode, marks)


def queue_env(stand: Stand) -> dict:
    """Среда, которую merge-queue.py:run_in_slot кладёт воротам пачки."""
    return {"HARNESS_GATE_RANGE": f"{stand.base_sha}..{stand.tip}",
            "HARNESS_PIPELINE_DEV_MAP": "hr.проба-общего-кэша"}


def cases(tmp: Path) -> list:
    stand = Stand(tmp)
    queue = stand.queue_tree("mq-1-1")
    train = stand.train_tree("release-train-1")
    view_q, view_t = stand.view("вид-очереди"), stand.view("вид-поезда")
    first = stand.run(queue, view_q, **queue_env(stand))
    out = [("стенд: в дереве очереди шли все проверки, зелёные зелены, «красная» красна",
            first.ran() == {*GREEN, "красная"} and all(f"ок · {n}" in first.line(n) for n in GREEN)
            and "ПЛОХО · красная" in first.line("красная"))]
    shared = stand.run(train, view_t)
    out.append(("(а) БОЛЬНОЙ: срез поезда (другой путь, другой коммит, то же дерево, другой путь вида "
                "пакета, без диапазона пачки) берёт из кэша пять зелёных очереди; читатели диапазона "
                "(сам файл, вызываемый помощник, вход механизма) пересужены",
                shared.ran() == RANGE_READERS | {"красная"} and shared.hits() == 5))
    for name in ("корень", "механизм", "обход"):
        out.append((f"(а) «{name}» в срезе поезда — из кэша очереди", "из кэша" in shared.line(name)))
    out.append(("(г) красный вердикт очереди не взят зелёным: «красная» в срезе шла и красна",
                "красная" in shared.ran() and "ПЛОХО · красная" in shared.line("красная")))
    # (б) Другое содержимое входа во втором срезе: читатель пересужен и красен, прочие — из кэша.
    edited = stand.train_tree("release-train-2")
    write(edited, {"data/alpha.json": '{"a": 1}\n'})
    stand.run(train, view_t)   # прогрев: кэш среза поезда без диапазона
    changed = stand.run(edited, view_t)
    out.append(("(б) правка входа «альфы»: «альфа» пересужена и красна, ложного зелёного нет",
                "альфа" in changed.ran() and "ПЛОХО · альфа" in changed.line("альфа")))
    out.append(("(б) правка входа «альфы»: не читающие его «корень» и «механизм» — из кэша",
                not set(NEUTRAL) & changed.ran()))
    # (в) Окружение среза — вид пакета по sha, а не по пути.
    other_path = stand.run(train, stand.view("вид-поезда-2"))
    out.append(("(в) тот же sha пакета по другому пути вида: все зелёные — из кэша",
                not set(GREEN) & other_path.ran() and other_path.hits() == len(GREEN)))
    # Вид пакета очереди — свой коммит, а не HEAD пакета: решает дерево, не sha коммита.
    twin = out_of(stand.package, "-c", "user.name=t", "-c", "user.email=t@t", "commit-tree",
                  f"{stand.package_sha}^{{tree}}", "-p", stand.package_sha, "-m", "то же дерево")
    same_tree = stand.run(train, stand.view("вид-поезда-2б", twin))
    out.append(("(в) другой коммит пакета с тем же деревом: все зелёные — из кэша",
                not set(GREEN) & same_tree.ran() and same_tree.hits() == len(GREEN)))
    write(stand.package, {"VERSION": "2\n"})
    git(stand.package, "commit", "-qam", "два")
    new_sha = stand.run(train, stand.view("вид-поезда-3", out_of(stand.package, "rev-parse", "HEAD")))
    out.append(("(в) другой sha пакета: все зелёные пересужены (ключ несёт окружение среза), "
                "включая механизм с `входы:`", set(GREEN) <= new_sha.ran() and new_sha.hits() == 0))
    out.append(("(в) другой sha пакета: «пакет» красен — зелёный прошлого пакета не взят",
                "ПЛОХО · пакет" in new_sha.line("пакет")))
    # (д) Окружение среза не опознано (PROJECT_DIR не под git): ни автовходы, ни механизм с
    # `входы:` не берут кэш — иначе ключ без окружения годился бы любому срезу.
    blind = tmp / "проект-не-под-git"
    blind.mkdir()
    stand.run(train, view_t, PROJECT_DIR=str(blind))
    unknown = stand.run(train, view_t, PROJECT_DIR=str(blind))
    out.append(("(д) окружение среза не опознано: повтор не берёт кэш, механизм с `входы:` пересужен",
                "механизм" in unknown.ran() and unknown.hits() == 0))
    return out


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="gates-shared-") as tmp:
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
