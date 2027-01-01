#!/usr/bin/env python3
"""Проба судьи «данные проекта от своего места»: что считает случаем и как это держит гейт коммита.

Гейт судит настоящий коммит во временном репозитории. Двери мутаций: OWN_PLACE_LIB, OWN_PLACE_GATE.
Прогон: python3 scripts/test_own_place.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import Judge, git_with, host_isolated_env  # noqa: E402

ROOT_PY = "from pathlib import Path\nROOT = Path(__file__).resolve().parent.parent\n"
MOVED_PY = "from pathlib import Path\nROOT = project_root(Path(__file__).resolve().parent.parent)\n"
ROOT_SH = 'ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"\n'
MOVED_SH = 'ROOT="$(project_root "$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)")"\n'
FILE = "scripts/tool.py"

# (что, путь, текст, сколько случаев)
SAMPLES = (
    ("карта от корня", FILE, ROOT_PY + 'open(ROOT / "dev-map.yaml")\n', 1),
    ("корень отдан дальше", FILE, ROOT_PY + "run(cwd=ROOT)\n", 1),
    ("корень умолчанием функции", FILE, ROOT_PY + "def f(root=ROOT):\n    return root\n", 1),
    ("окружение или своё место", FILE,
     'import os\nopen(os.environ.get("X") or os.path.dirname(os.path.dirname(__file__)))\n', 1),
    ("parents[N] и joinpath", "scripts/lib/tool.py",
     'from pathlib import Path\nopen(Path(__file__).parents[2].joinpath("docs", "a.md"))\n', 1),
    ("корень_дерева", FILE, 'import config\nopen(config.корень_дерева(__file__) / "docs")\n', 1),
    ("корень внутри функции", FILE,
     "from pathlib import Path\ndef f():\n    root = Path(__file__).parent.parent\n    return root\n", 1),
    ("код харнеса рядом", FILE,
     ROOT_PY + 'open(ROOT / "harness/config/a.yaml")\nopen(ROOT / "scripts" / "b.py")\n', 0),
    ("через project_root", FILE, MOVED_PY + 'open(ROOT / "dev-map.yaml")\n', 0),
    ("корень сравнён, данных по нему не ищут", FILE,
     ROOT_PY + "def f(path):\n    return path.relative_to(ROOT) if project_root(ROOT) != ROOT else path\n", 0),
    ("сравнён путь к данным от корня", FILE, ROOT_PY + 'def f(path):\n    return path == ROOT / "docs"\n', 1),
    ("одноимённый довод функции", FILE, ROOT_PY + 'def f(ROOT):\n    return ROOT / "docs"\n', 0),
    ("проба", "scripts/test_tool.py", ROOT_PY + 'open(ROOT / "dev-map.yaml")\n', 0),
    ("код самой копии", "tools/tool.py", ROOT_PY + 'open(ROOT / "dev-map.yaml")\n', 0),
    ("каталог над корнем — не данные проекта", FILE,
     "from pathlib import Path\ndrop(Path(__file__).resolve().parents[2])\n", 0),
    ("bash: git от корня", "scripts/tool.sh", ROOT_SH + 'git -C "$ROOT" status\n', 1),
    ("bash: данные через свою папку", "harness/demons/tool.sh",
     'HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\ncat "$HERE/../../docs/a.md"\n', 1),
    ("bash: умолчание ключа", "scripts/tool.sh",
     ROOT_SH + 'PROJECT_DIR="${PROJECT_DIR:-$ROOT}"\ncat "$PROJECT_DIR/docs"\n', 1),
    ("bash: код рядом", "harness/demons/tool.sh",
     'LIB="$(dirname "$(readlink -f "$0")")/../../scripts/lib"\n. "$LIB/say.sh"\n', 0),
    ("bash: через project_root", "scripts/tool.sh", MOVED_SH + 'git -C "$ROOT" status\n', 0),
)


PARTED_PY = ROOT_PY + """PARTS = ("a",)
for _part in PARTS:
    exec(compile((ROOT / "scripts" / "lib" / f"tool_{_part}.py").read_text(), "", "exec"), globals())
"""
PARTED_SH = ROOT_SH + 'HARNESS_SCRIPTS="$ROOT/scripts"\nsource "$HARNESS_SCRIPTS/lib/shell_tool_a.sh"\n'


def parted_tree(base: Path) -> Path:
    """Точка входа чиста сама, данные от корня ищет её часть: место файла и имя корня у части от входа."""
    tree = base / "tree"
    for path, text in ((FILE, PARTED_PY), ("scripts/lib/tool_a.py", 'open(ROOT / "dev-map.yaml")\n'),
                       ("scripts/shell-tool.sh", PARTED_SH), ("scripts/lib/shell_tool_a.sh", 'cat "$ROOT/docs/a.md"\n')):
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text(text, encoding="utf-8")
    return tree


def scripts_dir(base: Path) -> Path:
    """Свои копии судьи и гейта: испорченная ищет соседей от своего места."""
    scripts = base / "scripts"
    shutil.copytree(HERE / "lib", scripts / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(HERE / "check-file-names.py", scripts)
    shutil.copy(os.environ.get("OWN_PLACE_GATE") or HERE / "check-code-debt.py", scripts / "check-code-debt.py")
    if os.environ.get("OWN_PLACE_LIB"):
        shutil.copy(os.environ["OWN_PLACE_LIB"], scripts / "lib" / "own_place.py")
    return scripts


def commits(judge: Judge, scripts: Path, base: Path) -> None:
    (base / "harness.conf").write_text("", encoding="utf-8")
    env = {**host_isolated_env(), "HARNESS_CONF": str(base / "harness.conf")}
    env.pop("GIT_INDEX_FILE", None)
    git, repo = git_with(env=env, config=("user.name=t", "user.email=t@t")), base / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")

    def verdict(text: str) -> tuple[int, str]:
        (repo / FILE).parent.mkdir(exist_ok=True)
        (repo / FILE).write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        done = subprocess.run([sys.executable, str(scripts / "check-code-debt.py")], cwd=repo, env=env,
                              capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    one = ROOT_PY + 'open(ROOT / "dev-map.yaml")\n'
    (repo / "README").write_text("a", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    code, said = verdict(one)
    judge.check("новый файл со случаем — отказ с местом и советом",
                code == 1 and f"{FILE}:3" in said and "project_root" in said, said[-400:])
    git(repo, "commit", "-qm", "прежний долг")
    code, said = verdict(one + "x = 1\n")
    judge.check("прежний случай правке файла не мешает", code == 0, said[-400:])
    code, said = verdict(one + 'open(ROOT / "docs/a")\n')
    judge.check("второй случай в том же файле — отказ, назван новый", code == 1 and "docs/a" in said, said[-400:])
    code, said = verdict(MOVED_PY + 'open(ROOT / "docs/a")\n')
    judge.check("перевод на project_root проходит", code == 0, said[-400:])


def main() -> int:
    judge = Judge()
    with tempfile.TemporaryDirectory(prefix="proba-own-place-") as raw:
        base = Path(raw).resolve()
        scripts = scripts_dir(base)
        sys.path.insert(0, str(scripts / "lib"))
        from own_place import own_places, untranslated
        for name, path, text, want in SAMPLES:
            got = own_places(path, text)
            judge.check(name, len(got) == want, f"ждали {want}, вышло {got}")
        found = untranslated(parted_tree(base))
        judge.check("часть судится вместе со своей точкой входа", found == ["scripts/lib/shell_tool_a.sh", "scripts/lib/tool_a.py"], found)
        found = untranslated(HERE.parent)
        judge.check("у копии непереведённых файлов нет", not found, found)
        commits(judge, scripts, base)
    print(f"{'САМОТЕСТ ПРОВАЛЕН' if judge.failures else 'САМОТЕСТ ПРОЙДЕН'}: "
          f"проверок {judge.paths}, неудач {judge.failures}")
    return 1 if judge.failures else 0


if __name__ == "__main__":
    sys.exit(main())
