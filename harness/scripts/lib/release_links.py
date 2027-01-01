"""Папка версии харнеса и ссылки на неё: общее для switch-release.py и move-to-versions.py.

    <проект>/.harness/versions/<версия>/{scripts,harness,UNIFIED}   только чтение, рядом SHA256SUMS
    <проект>/.harness/current -> versions/<версия>
    <проект>/.harness/before-move/          файлы проекта, какими их застал переезд
    <проект>/scripts/x.py -> <проект>/.harness/current/scripts/x.py

Ссылки проекта абсолютные: в рабочих папках помощников каталога .harness нет. Свои файлы копии
лежат рядом со ссылками обычными файлами, и ни одна функция модуля их не меняет.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import panel_writer  # noqa: E402

INVENTORY = "SHA256SUMS"
CODE_ROOTS = ("scripts", "harness", "UNIFIED")
BEFORE_MOVE = "before-move"
STATE_NAME = "switch.json"
LAYER_BEFORE = "layer-before-move.json"
RETURNING = "returning"
BYTECODE = "__pycache__"


# Правка здесь — это добавленный или изменённый запрет: потерять её молча значит снять защиту копии.
PROTECTION = ("scripts/hooks/*", "scripts/lib/guard_*", "scripts/pre-commit-*", "scripts/commit-msg-gate.sh",
              "scripts/gates.sh", "scripts/deploy.sh", "scripts/lib/door_*", "scripts/deploy_guard.py", "scripts/protected-delete.py",
              "scripts/drop-database.sh", "scripts/check-secret*", "scripts/check-security.py",
              "scripts/lib/*secret*", "scripts/lib/*consent*", "scripts/ask-consent.py",
              "harness/demons/backup.sh", "harness/config/invariants.yaml",
              "harness/config/consent-kinds.yaml", "harness/config/secret-*.yaml",
              "harness/config/retention.yaml", "harness/config/demon-read-deny.yaml")


class ReleaseRefused(Exception):
    """Отказ с причиной словами: её читают владелец и письмо сети."""


def harness_dir(project: Path) -> Path:
    return project / ".harness"


def open_harness_dir(project: Path) -> None:
    """Папка версий у копии; git проекта её не видит, даже если .gitignore копии о ней не знает."""
    versions_dir(project).mkdir(parents=True, exist_ok=True)
    (harness_dir(project) / ".gitignore").write_text("*\n", encoding="utf-8")


def versions_dir(project: Path) -> Path:
    return harness_dir(project) / "versions"


def current_link(project: Path) -> Path:
    return harness_dir(project) / "current"


def before_move(project: Path) -> Path:
    """Рядом с versions, а не внутри: уборка старых версий снимает оттуда лишние папки."""
    return harness_dir(project) / BEFORE_MOVE


def current_version(project: Path) -> str | None:
    """Имя стоящей версии; None — папки версии нет. Ссылка мимо versions — не версия, а чужой код."""
    try:
        target = os.readlink(current_link(project))
    except OSError:
        return None
    if os.path.realpath(current_link(project)) != str(versions_dir(project) / Path(target).name):
        raise ReleaseRefused(f"{current_link(project)} ведёт мимо versions: {target}")
    return Path(target).name


def version_path(project: Path, version: str) -> Path:
    """Папка версии по имени; имя с каталогом внутри увело бы переключение мимо versions."""
    folder = versions_dir(project) / version
    if version in ("", ".", "..") or "/" in version or folder.is_symlink() or not folder.is_dir():
        raise ReleaseRefused(f"папки версии «{version}» нет в {versions_dir(project)}")
    return folder


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def files_under(folder: Path) -> list:
    """Пути файлов и ссылок от folder; в каталоги по ссылке не заходит. Нечитаемый каталог — ошибка,
    а не пустота: молча пропущенный файл сошёл бы за отсутствующий."""
    def fail(error: OSError):
        raise error

    found = []
    for base, folders, names in os.walk(folder, onerror=fail):
        links = [name for name in folders if os.path.islink(os.path.join(base, name))]
        found += [os.path.relpath(os.path.join(base, name), folder) for name in [*names, *links]]
    return sorted(found)


def read_inventory(folder: Path) -> dict:
    """{путь: sha256} описи версии."""
    try:
        lines = (folder / INVENTORY).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise ReleaseRefused(f"опись {INVENTORY} не прочитана: {error}") from error
    rows = {}
    for line in lines:
        digest, separator, path = line.partition("  ")
        if not separator or len(digest) != 64 or path.startswith("/") or ".." in path.split("/"):
            raise ReleaseRefused(f"строка описи не по форме: {line[:120]!r}")
        rows[path] = digest
    if not rows:
        raise ReleaseRefused("опись пуста")
    return rows


def inventory_text(folder: Path) -> str:
    return "".join(f"{sha256_of(folder / path)}  {path}\n" for path in files_under(folder) if path != INVENTORY)


def inventory_faults(folder: Path) -> list:
    """Чем папка расходится со своей описью: пропавшее, изменённое, лишнее."""
    rows = read_inventory(folder)
    present = {path for path in files_under(folder) if not is_stopper(folder / path)} - {INVENTORY}
    faults = [f"нет файла {path}" for path in sorted(set(rows) - present)]
    faults += [f"лишний файл {path}" for path in sorted(present - set(rows))]
    for path in sorted(present & set(rows)):
        full = folder / path
        if full.is_symlink():
            faults.append(f"ссылка в папке версии: {path}")
        elif not full.is_file() or sha256_of(full) != rows[path]:
            faults.append(f"файл не тот, что в описи: {path}")
    return faults


def is_stopper(path: Path) -> bool:
    return path.name == BYTECODE and path.is_file() and not path.is_symlink() and not path.stat().st_size


def seal(folder: Path) -> None:
    """Только чтение: запись в папку версии отказывает и владельцу файлов. Python от root права не держат,
    поэтому место кэша байткода занято пустым файлом: лишний .pyc сорвал бы подпись, а подложенный исполнился бы."""
    for base, _folders, names in os.walk(folder, topdown=False):
        stopper = Path(base, BYTECODE)
        if any(name.endswith(".py") for name in names) and not os.path.lexists(stopper):
            os.chmod(base, 0o755)
            stopper.touch()
            names.append(BYTECODE)
        for name in names:
            full = os.path.join(base, name)
            if not os.path.islink(full):
                os.chmod(full, os.stat(full).st_mode & 0o555)
        os.chmod(base, 0o555)


def replace_link(link: Path, target: str) -> None:
    """Ссылка меняется одной операцией: читатель видит прежнюю или новую, но не пустоту."""
    draft = link.with_name(f".{link.name}.{os.getpid()}.tmp")
    draft.unlink(missing_ok=True)
    os.symlink(target, draft)
    os.replace(draft, link)


def point_current(project: Path, version: str) -> None:
    version_path(project, version)
    replace_link(current_link(project), f"versions/{version}")


def link_target(project: Path, rel: str) -> str:
    return str(current_link(project) / rel)


def is_our_link(project: Path, path: Path) -> bool:
    return path.is_symlink() and os.readlink(path).startswith(f"{current_link(project)}{os.sep}")


def project_links(project: Path) -> list:
    """Пути проекта, которые стоят ссылками на текущую версию."""
    return [f"{root}/{path}" for root in CODE_ROOTS if (project / root).is_dir()
            for path in files_under(project / root) if is_our_link(project, project / root / path)]


def is_protection(path: str) -> bool:
    return any(fnmatch.fnmatchcase(path, mask) for mask in PROTECTION)


def displaced(project: Path, folder: Path) -> list:
    """Файлы защиты, на месте которых стоит не ссылка на этот же файл версии: копия работает с подменой, а
    переключение, которое своё копии не трогает, оставило бы её навсегда."""
    return [path for path in files_under(folder) if is_protection(path) and os.path.lexists(project / path)
            and not ((project / path).is_symlink() and os.readlink(project / path) == link_target(project, path))]


def sync_links(project: Path, folder: Path) -> None:
    """Ссылки проекта — ровно файлы версии folder: новые добавить, ведущие в никуда убрать.
    Путь, занятый файлом копии, остаётся за копией."""
    wanted = {path for path in files_under(folder) if path.split("/", 1)[0] in CODE_ROOTS
              and not is_stopper(folder / path)}
    for rel in sorted(wanted):
        place = project / rel
        if not os.path.lexists(place):
            place.parent.mkdir(parents=True, exist_ok=True)
            replace_link(place, link_target(project, rel))
    for rel in project_links(project):
        if rel not in wanted:
            (project / rel).unlink()


def read_state(project: Path) -> dict:
    try:
        return json.loads((harness_dir(project) / STATE_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def write_json(path: Path, value) -> None:
    draft = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    draft.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(draft, path)


def write_state(project: Path, state: dict) -> None:
    write_json(harness_dir(project) / STATE_NAME, state)


def _started_at(process: Path) -> float:
    ticks = int((process / "stat").read_text().rsplit(")", 1)[1].split()[19])
    boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                if line.startswith("btime"))
    return boot + ticks / os.sysconf("SC_CLK_TCK")


def _process_holds(process: Path, folder: Path, project: Path, left_at: float) -> bool:
    """Открытый файл, каталог или отображение внутри folder. Python свой файл открытым не держит:
    процесс проекта, запущенный до ухода с этой версии, тоже считается её держателем."""
    inside = f"{folder}{os.sep}"
    try:
        command = (process / "cmdline").read_bytes().decode("utf-8", "replace")
        if inside in command or (str(project) in command and _started_at(process) <= left_at):
            return True
        targets = [process / "cwd", process / "exe", *(process / "fd").iterdir()]
        if any(f"{os.readlink(target)}{os.sep}".startswith(inside) for target in targets if target.is_symlink()):
            return True
        return inside in (process / "maps").read_text(errors="replace")
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return False    # процесс кончился или чужой: чужого уже рассудила его командная строка


def holders(project: Path, version: str) -> list:
    folder = versions_dir(project) / version
    history = read_state(project).get("history", [])
    left = [after["since"] for entry, after in zip(history, history[1:]) if entry["version"] == version]
    if not os.access("/proc/1/cmdline", os.R_OK):
        raise ReleaseRefused("чужие процессы не видны: кто держит старую папку, не узнать")
    return [int(p.name) for p in Path("/proc").iterdir()
            if p.name.isdigit() and int(p.name) != os.getpid()
            and _process_holds(p, folder, project, max(left, default=0))]


def remove_version(folder: Path) -> None:
    """Папка версии закрыта на запись, а из закрытого каталога файлы не снять."""
    for base, _folders, _names in os.walk(folder):
        os.chmod(base, 0o755)
    shutil.rmtree(folder)


def keep_layer(project: Path, files: list) -> None:
    """Слой копии, каким его застал переезд. Слой старше файлов проекта: без возврата слоя второй
    переезд взял бы настройки первого."""
    write_json(harness_dir(project) / LAYER_BEFORE, {
        str(path): path.read_text(encoding="utf-8") if path.is_file() else None for path in files})


def keep_layer_changed(project: Path) -> None:
    """Перенос кончен: помнить только то, что он изменил, и чем кончил. Прочее в слое — дело копии."""
    before = json.loads((harness_dir(project) / LAYER_BEFORE).read_text(encoding="utf-8"))
    after = {name: Path(name).read_text(encoding="utf-8") if Path(name).is_file() else None for name in before}
    write_json(harness_dir(project) / LAYER_BEFORE, {
        name: {"до": text, "после": after[name]} for name, text in before.items() if text != after[name]})


def torn_layer(project: Path) -> bool:
    """Переезд погиб после записи в слой, но до первого файла: слой уже новый, проект прежний."""
    return (harness_dir(project) / LAYER_BEFORE).is_file() and not before_move(project).is_dir()


def torn_files(project: Path, state: dict) -> bool:
    """Замена файлов оборвана: переезд ещё не записал историю или возврат уже начат и не кончен."""
    return before_move(project).is_dir() and (RETURNING in state or not (state.get("watch") or state.get("history")))


def restore_layer(project: Path) -> list:
    """Слой — как до переезда. Файл, который копия правила уже на папке версии, сперва сохраняется;
    отдаёт места сохранённого. Повторный зов доводит оборванный возврат."""
    record = harness_dir(project) / LAYER_BEFORE
    if not record.is_file():
        return []
    folder, saved = harness_dir(project) / f"returned-layer-{time.strftime('%Y%m%d-%H%M%S')}", []
    for name, row in json.loads(record.read_text(encoding="utf-8")).items():
        path = Path(name)
        text, moved = (row["до"], row["после"]) if isinstance(row, dict) else (row, None)
        now = path.read_text(encoding="utf-8") if path.is_file() else None
        if now == text:
            continue
        if now is not None and now != moved:
            folder.mkdir(mode=0o700, exist_ok=True)
            shutil.copy2(path, folder / path.name)
            saved.append(str(folder / path.name))
        if text is None:
            path.unlink()
        else:
            panel_writer.записать_атомарно(path, text)
    record.unlink()
    return saved


def files_to_return(project: Path) -> list:
    """Пути файлов из before-move; место занято файлом копии — отказ до первого шага возврата."""
    before = before_move(project)
    if not before.is_dir():
        raise ReleaseRefused("возвращать нечего: переезда не было")
    kept = files_under(before)
    taken = [path for path in kept if os.path.lexists(project / path) and not is_our_link(project, project / path)
             and sha256_of(project / path) != sha256_of(before / path)]
    if taken:
        raise ReleaseRefused(f"место {taken[0]} занято файлом копии: возврат не начат, разберите его")
    return kept


def return_files(project: Path) -> int:
    """Файлы из before-move — на свои места, ссылки долой; сколько возвращено. Повторный зов
    доводит оборванный возврат."""
    before, kept = before_move(project), files_to_return(project)
    for path in kept:
        place = project / path
        place.parent.mkdir(parents=True, exist_ok=True)
        draft = place.with_name(f".{place.name}.{os.getpid()}.tmp")
        shutil.copy2(before / path, draft)
        os.replace(draft, place)
    for path in project_links(project):
        (project / path).unlink()
    current_link(project).unlink(missing_ok=True)
    before.rename(harness_dir(project) / f"returned-{time.strftime('%Y%m%d-%H%M%S')}")
    # Состояние последним: по его отметке досмотр узнаёт возврат, погибший раньше этой строки.
    (harness_dir(project) / STATE_NAME).unlink(missing_ok=True)
    return len(kept)
