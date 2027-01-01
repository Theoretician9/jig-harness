"""Два корня харнеса: где лежит код и где данные проекта.

Код харнеса стоит в <проект>/.harness/versions/<версия>, а scripts, harness и UNIFIED проекта —
ссылки туда. Путь от места файла поэтому ведёт в папку версии: она только для чтения, и данных
проекта в ней нет. Нет .harness/current — папок версий нет, оба корня прежние.

    code_root()          корень кода: scripts/, harness/, UNIFIED/
    project_root()       корень данных: dev-map.yaml, docs/, память/, .git
    project_root(старый) то же для файла, который считает прежний корень сам

    versions_folder(код) папка версий, где стоит код, или None

Данные бывают и не у главного дерева: у рабочей папки помощника и у снимка индекса, который судит хук
коммита. Дерево узнаётся по пути, которым позвали сценарий, и передаётся соседям в HARNESS_CALLED_TREE:
их зовут по настоящему пути, где дерева уже не видно. Снимок называет сам хук, HARNESS_INDEX_SNAPSHOT.

Первые две — и в roots.sh; сверяет их scripts/test_roots.py.
"""
import os
import sys
from pathlib import Path


def code_root() -> Path:
    return Path(__file__).resolve().parents[2]


CALLED_TREE, SNAPSHOT = "HARNESS_CALLED_TREE", "HARNESS_INDEX_SNAPSHOT"


def _worktree_link(folder: Path) -> str:
    """Чья это рабочая папка git; пусто — не рабочая папка."""
    try:
        return (folder / ".git").read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def _called_tree(project: Path) -> Path | None:
    """Дерево со своими данными, из которого позвали сценарий; None — главное."""
    called, ours = Path(os.path.abspath(sys.argv[0])), f"gitdir: {project}/.git/worktrees/"
    snapshot, named = os.environ.get(SNAPSHOT), os.environ.get(CALLED_TREE)
    for folder in called.parents:
        if folder == project:       # выше проекта его данных нет, каким бы снимком каталог ни назвали
            break
        if str(folder) == snapshot:
            return folder
        link = _worktree_link(folder)
        if link:
            return folder if link.startswith(ours) else None
    if called.is_relative_to(project) and not called.is_relative_to(project / ".harness"):
        return None
    # Каким кодом заполнено само дерево, не спрашивается: снимок без roots и папка от времени до переезда
    # увели бы гейты коммита на главное дерево, и чужие правки прошли бы без суда.
    return Path(named) if named and (named == snapshot or _worktree_link(Path(named)).startswith(ours)) else None


def versions_folder(code: Path) -> Path | None:
    """Папка версий, где стоит корень кода code; None — код лежит в самом проекте."""
    harness_dir = code.parent.parent
    if (code.parent.name, harness_dir.name) != ("versions", ".harness") or not (harness_dir / "current").exists():
        return None
    return code.parent


def project_root(old_root=None) -> Path:
    code = Path(old_root) if old_root else code_root()
    versions = versions_folder(code)
    if versions is None:
        return code
    project = versions.parent.parent
    tree = _called_tree(project) or project
    os.environ[CALLED_TREE] = str(tree)
    return tree


project_root()      # соседи сценария узнают его дерево, даже если сам он своего корня не спросит
