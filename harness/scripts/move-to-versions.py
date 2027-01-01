#!/usr/bin/env python3
"""Переезд копии на папку версии: файлы харнеса становятся ссылками, своё копии остаётся на месте.

    move-to-versions.py --посчитать  <версия>    что будет; проект не тронут. Идёт первым всегда
    move-to-versions.py --переехать  <версия>    сам переезд; без свежего счёта — отказ
    move-to-versions.py --вернуть                всё как было до переезда

Имя папки выпуска — его тег: подпись сверяется по нему.
<версия> — имя папки в .harness/versions (кладёт switch-release.py --взять) или путь к папке
выпуска с описью SHA256SUMS: её переезд сперва скопирует. Запускает агент копии под своим пользователем, root не нужен.

Чей файл, решает опись раскладки .layout-manifest, а не git: незакоммиченное дерево не мешает.
В описи нет — файл копии, он не меняется. В описи есть и отличается — правка: оригинал и разница
ложатся в .harness/own-edits. Записи реестров и настройки копии уходят в её слой. Ссылки ложатся в историю
проекта своим коммитом; незакоммиченное копии в него не входит, без него переезд возвращается. Правка файла, который держит
защиту, места в слое не имеет и перестала бы действовать, поэтому переезд с ней не начинается.
Коды: 0 — сделано, 1 — переезд возвращён, 2 — отказ до начала.
"""
from __future__ import annotations

import argparse
import difflib
import fnmatch
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import copy_layer  # noqa: E402
import layout_manifest  # noqa: E402
import live_config  # noqa: E402
import release_commit  # noqa: E402
import release_inventory  # noqa: E402
import release_links as links  # noqa: E402
from release_links import ReleaseRefused  # noqa: E402

_spec = importlib.util.spec_from_file_location("switch_release", HERE / "switch-release.py")
switch_release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(switch_release)
log_line = switch_release.log_line

PLAN_NAME = "move-to-versions-plan.json"
MOVE_STATE = release_commit.MOVE_STATE
# Роль копии: раскладка кладёт её шаблоном один раз, дальше файл принадлежит копии.
COPY_OWNED = ("harness/self/instance.yaml",)
# Кто вернёт оборванный переезд: их ссылки встают первыми, прежние о папке версии могут не знать.
RETURN_DOORS = ("scripts/switch-release.py", "harness/demons/session-warden.sh", "harness/demons/update-watch.sh")
SPACE_RESERVE = 1 << 30


@dataclass
class Plan:
    clean: list = field(default_factory=list)       # файл выпуска, не правлен
    edited: dict = field(default_factory=dict)      # путь → blob прежней сборки
    disk: dict = field(default_factory=dict)        # файл харнеса → blob на диске в миг счёта
    own: dict = field(default_factory=dict)         # свой файл копии → sha256
    absent: list = field(default_factory=list)      # в описи есть, на диске нет
    refusals: list = field(default_factory=list)

    def fingerprint(self, version: str) -> str:
        known = [version, self.disk, sorted(self.own), self.refusals]
        return hashlib.sha256(json.dumps(known, ensure_ascii=False).encode()).hexdigest()


def read_manifest(project: Path):
    try:
        parsed = layout_manifest.parse_bytes((project / layout_manifest.MANIFEST_NAME).read_bytes())
    except OSError as error:
        raise ReleaseRefused(f"описи раскладки нет ({error.strerror}): чьи файлы, не узнать") from error
    if isinstance(parsed, layout_manifest.ManifestBroken):
        raise ReleaseRefused(f"опись раскладки не читается: {parsed.reason}")
    return parsed


def base_text(blob: str) -> str | None:
    """Файл прежней сборки по blob описи — из хранилища пакета; истории нет — None."""
    done = subprocess.run(["git", "-C", str(config.katalog_paketa()), "cat-file", "blob", blob],
                          capture_output=True, stdin=subprocess.DEVNULL)
    try:
        return done.stdout.decode("utf-8") if done.returncode == 0 else None
    except UnicodeDecodeError:
        return None


def code_files(project: Path) -> list:
    """Файлы проекта в каталогах харнеса; байткод не свой и не наш: его соберёт любой запуск."""
    return [f"{root}/{path}" for root in links.CODE_ROOTS if (project / root).is_dir()
            for path in links.files_under(project / root) if links.BYTECODE not in path.split("/")]


def _digest(path: Path) -> str:
    return f"-> {os.readlink(path)}" if path.is_symlink() else links.sha256_of(path)


def own_files(project: Path, ours: set) -> dict:
    return {path: _digest(project / path) for path in code_files(project)
            if path not in ours and not links.is_our_link(project, project / path)}


def _registry_moves(project: Path, rel: str, blob: str) -> bool:
    """Реестр, где копия только дописала свои записи: у них есть место — слой копии."""
    name = Path(rel).stem
    if not fnmatch.fnmatchcase(rel, "harness/config/*.yaml") or name not in copy_layer.registry_names():
        return False
    base = base_text(blob)
    if base is None:
        return False
    try:
        return _only_own_records(name, (project / rel).read_text(encoding="utf-8"), base)
    except (copy_layer.CopyLayerError, *copy_layer.LAYER_FAULTS):
        return False


def _only_own_records(name: str, own_text: str, base: str) -> bool:
    """То же, что «целиком» у copy_layer.carry, но без записи в слой: счёт ничего не пишет."""
    import yaml
    own, old = yaml.safe_load(own_text) or {}, yaml.safe_load(base) or {}
    sections = copy_layer._entry(name)["разделы"]
    for section in sections:
        here, there = (copy_layer._by_id(doc.get(section["ключ"]), section) for doc in (own, old))
        if {key: record for key, record in here.items() if key in there} != there:
            return False
    declared = {section["ключ"] for section in sections}
    rest = [{key: value for key, value in doc.items() if key not in declared} for doc in (own, old)]
    return rest[0] == rest[1]


def make_plan(project: Path, release: Path) -> Plan:
    manifest, plan = read_manifest(project), Plan()
    root = os.path.realpath(project)
    rows = {path: row[0] for path, row in {**manifest.kept, **manifest.body}.items()
            if path.split("/", 1)[0] in links.CODE_ROOTS and path not in COPY_OWNED}
    for path, blob in sorted(rows.items()):
        disk = layout_manifest.project_blob(str(project), root, path)
        if disk is None:
            plan.absent.append(path)
            continue
        if disk == layout_manifest.NOT_A_FILE:
            continue    # место занято ссылкой или каталогом копии: это её, свои файлы посчитают его
        plan.disk[path] = disk
        if disk == blob:
            plan.clean.append(path)
        else:
            plan.edited[path] = blob
        if not os.access((project / path).parent, os.W_OK):
            plan.refusals.append(f"{path}: каталог закрыт на запись, нужен root")
    plan.own = own_files(project, set(plan.disk))
    plan.refusals += [f"{path}: его зовёт расписание или хук, а в новом выпуске его нет"
                      for path in switch_release.called_paths(project)
                      if path in plan.disk and not (release / path).is_file()]
    for path, blob in plan.edited.items():
        if links.is_protection(path) and not _same_as_release(project, release, path) \
                and not _registry_moves(project, path, blob):
            plan.refusals.append(f"{path}: правка файла защиты, места в слое копии у неё нет")
    for path in plan.own:
        if links.is_protection(path) and (release / path).is_file() \
                and not _same_as_release(project, release, path):
            plan.refusals.append(f"{path}: свой файл копии на месте файла защиты выпуска")
    return plan


def _same_as_release(project: Path, release: Path, path: str) -> bool:
    return (release / path).is_file() and links.sha256_of(project / path) == links.sha256_of(release / path)


def report(plan: Plan, release: Path) -> str:
    edits = [f"  правка: {path}" for path in sorted(plan.edited)]
    shadow = [f"  место файла выпуска занято файлом копии: {path}" for path in sorted(plan.own)
              if (release / path).is_file()]
    lines = [f"файлов харнеса без правок {len(plan.clean)}, с правками {len(plan.edited)}, "
             f"своих файлов копии {len(plan.own)}, удалено копией {len(plan.absent)}",
             *edits, *shadow, *[f"  ОТКАЗ: {why}" for why in plan.refusals]]
    if any("защиты" in why for why in plan.refusals):
        lines.append("правку защиты перенесите в законное место копии, а файл верните к выпуску — и посчитайте снова")
    return "\n".join(lines)


def plan_file() -> Path:
    return Path(config.log_dir()) / PLAN_NAME


def release_folder(project: Path, named: str) -> Path:
    folder = Path(named).resolve() if "/" in named else links.version_path(project, named)
    if not (folder / links.INVENTORY).is_file():
        raise ReleaseRefused(f"в папке {folder} нет описи {links.INVENTORY}")
    return folder


# ── полная копия проекта ──

class _Hashed:
    """Файл, который считает sha256 прочитанного: сверять архив с диском, пока проект живёт, нельзя."""

    def __init__(self, handle) -> None:
        self.handle, self.digest = handle, hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        chunk = self.handle.read(size)
        self.digest.update(chunk)
        return chunk


def full_copy(project: Path) -> tuple:
    """Архив всего проекта, перечитанный и сверенный: (путь, файлов). Не вошёл файл — отказ."""
    folder = Path(config.backup_dir()) / "move-to-versions"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths = [path for path in links.files_under(project) if not path.startswith(".harness/versions/")]
    size = sum((project / path).lstat().st_size for path in paths if os.path.lexists(project / path))
    if shutil.disk_usage(folder).free < size + SPACE_RESERVE:
        raise ReleaseRefused(f"под полную копию проекта нужно {size >> 20} МБ и запас, в {folder} места нет")
    archive = folder / f"{project.name}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    wrote, vanished = {}, 0
    with open(os.open(archive, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as raw, \
            tarfile.open(fileobj=raw, mode="w:gz", compresslevel=1) as tar:
        for path in paths:
            try:
                entry = tar.gettarinfo(str(project / path), arcname=path)
            except FileNotFoundError:
                vanished += 1       # временный файл живого процесса
                continue
            if entry is None:       # сокет: содержимого у него нет
                continue
            if not entry.isreg():
                tar.addfile(entry)
                continue
            # Жёсткая ссылка внутри архива не несёт байтов: каждый файл кладётся целиком.
            entry.type, entry.linkname = tarfile.REGTYPE, ""
            with open(project / path, "rb") as handle:
                entry.size = os.fstat(handle.fileno()).st_size
                hashed = _Hashed(handle)
                tar.addfile(entry, hashed)
            wrote[path] = hashed.digest.hexdigest()
    _verify_copy(archive, wrote)
    log_line(f"полная копия проекта проверена: {archive}, файлов {len(wrote)}, исчезло по ходу {vanished}")
    return archive, len(wrote)


def _verify_copy(archive: Path, wrote: dict) -> None:
    read = {}
    with tarfile.open(archive, "r:gz") as tar:
        for entry in tar:
            if entry.isreg():
                digest, handle = hashlib.sha256(), tar.extractfile(entry)
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
                read[entry.name] = digest.hexdigest()
    if read != wrote:
        raise ReleaseRefused(f"полная копия {archive} не сошлась с прочитанным: переезд не начат")


# ── переезд ──

def save_edits(project: Path, release: Path, plan: Plan) -> Path | None:
    if not plan.edited:
        return None
    folder = links.harness_dir(project) / "own-edits" / time.strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, mode=0o700)
    listed = []
    for path, blob in sorted(plan.edited.items()):
        original = folder / path
        original.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(project / path, original)
        base, against = base_text(blob), "прежняя сборка"
        if base is None and (release / path).is_file():
            base, against = (release / path).read_text(encoding="utf-8", errors="replace"), "новый выпуск"
        text = original.read_text(encoding="utf-8", errors="replace")
        diff = difflib.unified_diff((base or "").splitlines(True), text.splitlines(True), against, path)
        original.with_name(original.name + ".diff").write_text("".join(diff), encoding="utf-8")
        listed.append({"путь": path, "sha256": links.sha256_of(original), "разница с": against})
        if layout_manifest.git_blob(str(original)) != plan.disk[path]:
            raise ReleaseRefused(f"правка {path} меняется прямо сейчас: переезд не начат")
    links.write_json(folder / "list.json", listed)
    return folder


def carry_records(project: Path, plan: Plan) -> list:
    """Свои записи реестров — в слой копии; названы пути, где кроме них правок не было."""
    placed = []
    for path, blob in sorted(plan.edited.items()):
        if _registry_moves(project, path, blob):
            try:
                copy_layer.carry(Path(path).stem, (project / path).read_text(encoding="utf-8"), base_text(blob))
            except copy_layer.CopyLayerError as why:
                raise ReleaseRefused(f"записи {path} в слой не перенесены: {why}") from why
            placed.append(path)
    return placed


def carry_settings(project: Path, plan: Plan) -> tuple:
    """Настройки и записи копии — в слой: (файлы, перенесённые целиком; ключи без места в слое)."""
    config_dir = live_config.CONFIG
    with tempfile.TemporaryDirectory(prefix="move-settings-") as folder:
        previous = Path(folder)
        for name in live_config._entries("настройки"):
            path = f"{config_dir}/{name}.yaml"
            base = base_text(plan.edited[path]) if path in plan.edited else None
            if path in plan.edited and base is None:
                raise ReleaseRefused(f"{path}: прежней сборки файла нет, свои настройки от неё не отделить")
            if (project / path).is_file():
                (previous / f"{name}.yaml").write_text(
                    base if base is not None else (project / path).read_text(encoding="utf-8"), encoding="utf-8")
        try:
            moved, homeless = live_config.adopt(project / config_dir, previous)
        except ValueError as why:
            raise ReleaseRefused(f"настройки копии в слой не перенесены: {why}") from why
    lost = {line.split(":")[0] for line in homeless}
    named = {line.split(":")[0] for line in moved}
    return [f"{config_dir}/{name}.yaml" for name in sorted(named - lost)
            if f"{config_dir}/{name}.yaml" in plan.edited], homeless


def stage(project: Path, release: Path) -> Path:
    """Папка выпуска в .harness/versions: чужая копируется, своя остаётся."""
    folder = links.versions_dir(project) / release.name
    if folder != release and not folder.exists():
        draft = folder.with_name(f".{folder.name}.{os.getpid()}.tmp")
        shutil.copytree(release, draft, symlinks=True)
        os.rename(draft, folder)
    refusal = release_inventory.signature_refusal(folder)
    if refusal:
        raise ReleaseRefused(f"папка {folder.name} в versions не из подписанного выпуска: {refusal}")
    # Проверку выпуска прошла названная папка, а не та, что уже лежит под её именем.
    if links.read_inventory(folder) != links.read_inventory(release):
        raise ReleaseRefused(f"под именем {folder.name} в versions лежит другая папка: проверен был {release}")
    faults = links.inventory_faults(folder)
    if faults:
        raise ReleaseRefused(f"папка выпуска не сошлась с описью: {faults[0]}")
    links.seal(folder)
    return folder


def replace_files(project: Path, folder: Path, plan: Plan) -> None:
    """Каждый файл сперва лежит в before-move, потом заменяется одной операцией: сторожа и хуки
    не остаются без файла ни на миг, а оборванный переезд возвращает --досмотреть или --вернуть."""
    before, draft = links.before_move(project), links.harness_dir(project) / ".before-move.tmp"
    for path in sorted(plan.disk, key=lambda path: (path not in RETURN_DOORS, path)):
        kept, place = before / path, project / path
        kept.parent.mkdir(parents=True, exist_ok=True)
        # Недописанная копия в before-move сошла бы при возврате за чужой файл на месте нашего.
        shutil.copy2(place, draft)
        if layout_manifest.git_blob(str(draft)) != plan.disk[path]:
            raise ReleaseRefused(f"{path} изменился после счёта")
        os.replace(draft, kept)
        if (folder / path).is_file():
            links.replace_link(place, links.link_target(project, path))
        else:
            place.unlink()      # в новом выпуске файла нет; прежний лежит в before-move
    links.sync_links(project, folder)


def move(project: Path, named: str, seconds: float) -> int:
    switch_release.require_key()
    if links.current_version(project):
        raise ReleaseRefused(f"проект уже на версии {links.current_version(project)}")
    if links.before_move(project).exists():
        raise ReleaseRefused("прошлый переезд не закончен: сперва --вернуть")
    release = release_folder(project, named)
    if not (project / ".git").exists():
        raise ReleaseRefused("проект не под git: переезд нечем закоммитить и вернуть")
    if not (release / "scripts/lib/roots.py").is_file():
        raise ReleaseRefused("выпуск не различает папку кода и папку проекта (нет scripts/lib/roots.py)")
    plan = make_plan(project, release)
    try:
        counted = json.loads(plan_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        counted = {}
    if counted.get("отпечаток") != plan.fingerprint(release.name) or counted.get("проект") != str(project):
        raise ReleaseRefused("свежего счёта нет: сперва --посчитать, после него проект менялся или счёта не было")
    if plan.refusals:
        raise ReleaseRefused("переезд отказан\n" + report(plan, release))
    faults = switch_release.check_version(project, release)
    if faults:
        raise ReleaseRefused("проверка выпуска не пройдена: " + "; ".join(faults[:5]))

    archive, _count = full_copy(project)
    links.open_harness_dir(project)
    with switch_release.locked(project, "switch.lock", wait=False):
        for path in links.restore_layer(project):       # прошлый переезд погиб до замены файлов
            log_line(f"слой копии возвращён, правка после прошлого переезда сохранена: {path}")
        folder = stage(project, release)
        edits = save_edits(project, release, plan)
        links.keep_layer(project, live_config.layer_files())
        try:
            placed = carry_records(project, plan)
            settings, homeless = carry_settings(project, plan)
        except (ReleaseRefused, OSError):
            links.restore_layer(project)
            raise
        links.keep_layer_changed(project)
        placed += settings
        for line in homeless:
            log_line(f"ключ настройки места в слое не имеет и больше не действует: {line}")
        foreign = release_commit.uncommitted(switch_release.updater(), project)
        not_judged = switch_release.live_faults(project, seconds / 5)
        links.write_json(links.harness_dir(project) / MOVE_STATE, {
            "версия": folder.name, "начат": time.strftime("%F %T"), "до переезда": release_commit.head(
                switch_release.updater(), project), "полная копия": str(archive),
            "правки": str(edits) if edits else None, "в слое": placed, "своих файлов": len(plan.own)})
        now = time.time()
        record = {"from": links.BEFORE_MOVE, "to": folder.name, "started": now, "not_judged": sorted(not_judged)}
        # Под тем же замком возвращают руками: вдвоём они меняли бы одни и те же места.
        with switch_release.locked(project, "link.lock", wait=True):
            links.before_move(project).mkdir()
            links.point_current(project, folder.name)
            trouble = _replace_and_judge(project, folder, plan) or _commit_move(project, folder, foreign, plan)
            if not trouble:
                # Присмотр записан до перезапуска служб: он гасит и этот процесс, доведёт --досмотреть.
                commits = {**links.read_state(project).get("commits", {}),
                           links.BEFORE_MOVE: switch_release.updater().версия_установки().get("коммит")}
                links.write_state(project, {"history": [{"version": folder.name, "since": now}], "watch": record,
                                            "commits": commits})
        if trouble:
            return switch_release.give_back(project, record, trouble)
        _report_move(project, folder, plan, edits, placed)
        lost = [*sorted(set(plan.edited) - set(placed)), *homeless]
        if lost:
            switch_release.tell_lost_edits(lost, folder.name, edits)
        switch_release.restart_services()
        return switch_release.finish_watch(project, record, seconds)


def _report_move(project: Path, folder: Path, plan: Plan, edits: Path | None, placed: list) -> None:
    after = own_files(project, set())
    log_line(f"файлы заменены: версия {folder.name}, своих файлов до {len(plan.own)}, после {len(after)}")
    # Переезд своих файлов не пишет: разница — работа живых процессов копии, её называем, а не судим.
    moved = sorted(path for path in {*plan.own, *after} if plan.own.get(path) != after.get(path))
    if moved:
        log_line(f"за время переезда копия сама изменила: {', '.join(moved[:10])}")
    for path in sorted(set(plan.edited) - set(placed)):
        log_line(f"правка больше не действует, лежит в {edits}: {path}")
    for path in placed:
        log_line(f"записи копии перенесены в слой: {path}")


def _commit_move(project: Path, folder: Path, foreign: list, plan: Plan) -> str | None:
    """Без ссылок в истории переезд не закончен: помощники брали бы из неё прежние файлы."""
    try:
        done = release_commit.commit_links(switch_release.updater(), project,
                                           f"Переезд харнеса на папку версии {folder.name}")
    except (release_commit.CommitFailed, OSError, subprocess.SubprocessError) as why:
        return f"переезд не закоммичен: {why}"
    log_line(f"переезд закоммичен: {(done or 'ссылки уже в истории')[:12]}")
    own = [path for path in foreign if path not in plan.disk]
    if own:
        log_line(f"незакоммиченное копии в коммит не вошло, файлов {len(own)}: {', '.join(own[:10])}")
    return None


def _replace_and_judge(project: Path, folder: Path, plan: Plan) -> str | None:
    try:
        replace_files(project, folder, plan)
    except (ReleaseRefused, OSError) as error:
        return f"файлы не заменены: {error}"
    lost = sorted(set(plan.own) - set(own_files(project, set())))
    if lost:
        return f"пропали свои файлы копии: {', '.join(lost[:5])}"
    return next(iter(switch_release.guard_faults(project, project)), None)


def count(project: Path, named: str) -> int:
    release = release_folder(project, named)
    plan = make_plan(project, release)
    links.write_json(plan_file(), {"проект": str(project), "версия": release.name,
                                   "когда": time.strftime("%F %T"), "отпечаток": plan.fingerprint(release.name)})
    print(report(plan, release))
    return 2 if plan.refusals else 0


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--посчитать", metavar="ВЕРСИЯ", dest="count")
    mode.add_argument("--переехать", metavar="ВЕРСИЯ", dest="move")
    mode.add_argument("--вернуть", action="store_true", dest="back")
    parser.add_argument("--присмотр", type=float, default=switch_release.WATCH_SECONDS, metavar="СЕКУНД",
                        dest="seconds")
    args = parser.parse_args(argv)
    try:
        project = switch_release.project_dir()
        if args.count:
            return count(project, args.count)
        if args.move:
            return move(project, args.move, args.seconds)
        links.files_to_return(project)      # отказ сразу: замку нужна папка .harness
        with switch_release.locked(project, "link.lock", wait=True):     # живой переезд меняет те же места
            commits = links.read_state(project).get("commits", {})
            returned, trouble = switch_release.return_to_files(project)
        log_line(f"возвращено файлов {returned}: проект как до переезда.{trouble}")
        switch_release.record_installed(project, commits)
        switch_release.restart_services()
        return 0
    except (ReleaseRefused, OSError) as error:
        print(f"move-to-versions: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
