"""Папка выпуска у копии: выпуск судится до того, как тронет проект.

Выпуск раскладывается своим же раскладчиком в стенд внутри <проект>/.harness. Там судятся права на
запись всего, что укладка тронет, и главные проверки, со сторожем копии, если укладка его удержит.
Прошёл — папка версии встаёт в .harness/versions/<v>, только для чтения; нет — от стенда не остаётся
ничего, проект не тронут. Договор папок: docs/specs/2026-12-31-release-dir.md.

Приговор и сбой суда — разное. Стенд беднее живой копии, поэтому красная стенда виновна, только когда
прежний выпуск на таком же стенде зелёный. Всё, чего суд не смог, — trouble: обновление идёт прежней
дорогой, где те же проверки судят живой проект и умеют откатить.
"""
import contextlib
import importlib.util
import os
import pwd
import shutil
import signal
import stat
import subprocess
import tempfile
import sys
from collections import namedtuple
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_inventory  # noqa: E402
import release_links  # noqa: E402

KEY = "RELEASE_DIR"
FOLDER = ".harness"
STAND_PREFIX = "release-judge-"
DRAFT_SUFFIX = ".part"
KEEP_VERSIONS = 3
LAYOUT_LIMIT_SEC = 900

# refusal — приговор; trouble — чего суд не смог; reds — виновные главные и их причины.
Verdict = namedtuple("Verdict", "refusal trouble reds folder", defaults=("", "", {}, None))


class JudgeBroken(Exception):
    """Суд не состоялся: о выпуске это не говорит ничего."""


def _run(command: list, limit: int = LAYOUT_LIMIT_SEC, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, timeout=limit, stdin=subprocess.DEVNULL, **kwargs)


def _last_line(done) -> str:
    lines = (done.stderr or b"").decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else "без текста"


def drop(path: Path) -> None:
    """Снять свою папку: версия лежит только для чтения, а закрытый каталог rmtree не берёт."""
    for folder, _, _ in os.walk(path):
        os.chmod(folder, 0o700)
    shutil.rmtree(path, ignore_errors=True)


def open_root(project: Path) -> Path:
    """<проект>/.harness, невидимый git копии: .gitignore копии выпуск не везёт, поэтому свой внутри."""
    root = Path(project) / FOLDER
    root.mkdir(exist_ok=True)
    ignore = root / ".gitignore"
    if not ignore.is_file():
        ignore.write_text("*\n", encoding="utf-8")
    return root


def clean(root: Path) -> None:
    """Стенды и черновики, свои и убитого прогона; постановка держит замок, чужого живого здесь нет."""
    for path in [*root.glob(f"{STAND_PREFIX}*"), *root.glob(f"versions/*{DRAFT_SUFFIX}")]:
        drop(path)
    with contextlib.suppress(OSError):   # не пуст или его нет
        (root / "versions").rmdir()
    if {path.name for path in root.iterdir()} == {".gitignore"}:
        shutil.rmtree(root)


def _held(folder: Path) -> bool:
    """Папку держит живой процесс; чужие процессы не видны — считаем, что держит."""
    try:
        return bool(release_links.holders(folder.parents[2], folder.name))
    except release_links.ReleaseRefused:
        return True


def sweep_versions(root: Path, keep: int = KEEP_VERSIONS) -> list:
    """Старые версии сверх keep → снятые имена. Текущую и ту, из которой идёт процесс, не снимаем никогда."""
    current = os.path.realpath(root / "current")
    versions = sorted((path for path in (root / "versions").iterdir() if path.is_dir()
                       and not path.name.endswith(DRAFT_SUFFIX)), key=lambda path: path.stat().st_mtime, reverse=True)
    old = [path for path in versions[keep:] if os.path.realpath(path) != current and not _held(path)]
    for path in old:
        drop(path)
    return [path.name for path in old]


class Stand:
    """Один выпуск, разложенный своим раскладчиком: пакет, проект, паспорт и журналы — свои."""

    def __init__(self, base: Path, package: Path, commit: str) -> None:
        self.base, self.package, self.project = base, base / "package", base / "project"
        self.home, self.plan = base / "home", base / "plan"
        for folder in (self.package, self.project, self.home, base / "log"):
            folder.mkdir(parents=True)
        self._unpack(package, commit)
        self._write_config()
        self._lay_out()

    def _unpack(self, package: Path, commit: str) -> None:
        archive = self.base / "package.tar"
        for command in (["git", "-C", str(package), "archive", "--format=tar", "-o", str(archive), commit],
                        ["tar", "-xf", str(archive), "-C", str(self.package)]):
            done = _run(command)
            if done.returncode != 0:
                raise JudgeBroken(f"выпуск {commit[:7]} не извлечён: {_last_line(done)}")
        archive.unlink()

    def _write_config(self) -> None:
        user = pwd.getpwuid(os.getuid()).pw_name
        (self.base / "install.conf").write_text(
            f'PROJECT_DIR="{self.project}"\nPROJECT_NAME="стенд"\nAGENT_USER="{user}"\n'
            f'LOG_DIR="{self.base / "log"}"\nHEARTBEAT_DIR="{self.base / "heartbeat"}"\n', encoding="utf-8")
        sample = (self.package / "harness" / "config" / "harness.conf").read_text(encoding="utf-8").splitlines()
        rows = [f'BACKUP_DIR="{self.base / "backups"}"' if row.startswith("BACKUP_DIR=") else row for row in sample]
        (self.base / "harness.conf").write_text("\n".join(rows) + "\n", encoding="utf-8")
        (self.home / ".gitconfig").write_text("[user]\n\tname = stand\n\temail = stand@localhost\n", encoding="utf-8")

    def env(self) -> dict:
        """С нуля: ключ живой копии увёл бы и раскладку, и проверки мимо стенда. Канал закрыт.
        TMPDIR не задан: пробы сторожа ждут двор в /tmp, как у живой копии."""
        return {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(self.home), "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8", "HARNESS_HOME": str(self.base / "machine"),
                "HARNESS_INSTALL_CONF": str(self.base / "install.conf"),
                "HARNESS_CONF": str(self.base / "harness.conf"), "HARNESS_STARTER": str(self.package),
                "HARNESS_PROCESS_LIBRARY_LOCAL": str(self.base / "process-layer.json"), "HARNESS_TG_SEND": ""}

    def _lay_out(self) -> None:
        done = _run(["bash", str(self.package / "harness" / "razlozhit-harnes.sh")],
                    env={**self.env(), "HARNESS_SELFTEST": "1", "HARNESS_LAYOUT_PLAN_OUT": str(self.plan)})
        if done.returncode != 0:
            raise JudgeBroken(f"выпуск не лёг на стенд (код {done.returncode}): {_last_line(done)}")
        for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--no-verify", "-m", "stand"]):
            done = _run(["git", "-C", str(self.project), *command], env=self.env())
            if done.returncode != 0:
                raise JudgeBroken(f"git стенда ({command[0]}): {_last_line(done)}")

    def overlay(self, project: Path, paths: list) -> None:
        for rel in paths:
            target = self.project / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(project / rel, target)


def run_gates(stand: Stand, names: frozenset, limit: int) -> str:
    """Проверки names на стенде → вывод ворот. По пределу снимается вся группа: внук жёг бы процессор."""
    output = stand.base / "gates.log"
    with open(output, "wb") as sink, subprocess.Popen(
            ["bash", str(stand.project / "scripts" / "gates.sh"), "--только", "|".join(sorted(names))],
            stdout=sink, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
            cwd=stand.project, env={**stand.env(), "GATES_RUN_TIMEOUT_SEC": str(limit)}) as proc:
        try:
            proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            raise JudgeBroken(f"проверки на стенде не уложились в {limit} с") from None
    return output.read_text(encoding="utf-8", errors="replace")


def _load_door(stand: Stand):
    """Дверь укладки самого выпуска: что тронуть и что удержать, решает она, а не второй судья здесь."""
    spec = importlib.util.spec_from_file_location("release_layout_door", stand.project / "scripts" / "layout-door.py")
    door = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(door)
    return door


def _no_write(path: Path) -> str:
    """Почему дверь не заменит и не снимет файл; пусто — сможет. Замена идёт записью рядом и
    переименованием: решают права каталога, а владелец файла — только в каталоге с липким битом."""
    folder = path.parent
    while not os.path.lexists(folder):
        folder = folder.parent
    info = os.stat(folder)
    if not os.access(folder, os.W_OK | os.X_OK):
        return f"{folder} (владелец {_owner(info)})"
    if (info.st_mode & stat.S_ISVTX and os.path.lexists(path)
            and os.getuid() not in (0, info.st_uid, os.lstat(path).st_uid)):
        return f"{path} (владелец {_owner(os.lstat(path))})"
    return ""


def _owner(info: os.stat_result) -> str:
    try:
        return pwd.getpwuid(info.st_uid).pw_name
    except KeyError:
        return str(info.st_uid)


def foresee(stand: Stand, project: Path, package: Path) -> tuple:
    """Что сделает дверь с проектом → (беды словами, удержанные части сторожа). В проект не пишет."""
    door = _load_door(stand)
    records = []
    for record in door.parse_plan(stand.plan.read_bytes()):
        group, source, rel = record.split("\t")
        # Слитое раскладчиком лежало в его временном каталоге; тот же файл лёг на стенд.
        if source != "-" and not os.path.isfile(source):
            source = stand.project / rel
            if not source.is_file():
                raise JudgeBroken(f"на стенде нет файла из плана укладки: {rel}")
        records.append(f"{group}\t{source}\t{rel}")
    troubles, absent = [], []
    real = os.path.realpath(project)
    entries = [entry for entry in (door.classify(row, str(project), real, troubles, absent, []) for row in records)
               if entry is not None]
    history, prior, replaced = door.PackageHistory(str(package)), door.read_prior(str(project)), []
    held = door.hold_copy_edits(prior, entries, history, replaced)
    own = history.own() if prior.parsed is not None else frozenset()
    _, removals = door.judge_prior(prior, entries, absent, str(project), "", door.history_ours(history, str(project)),
                                   own if isinstance(own, (set, frozenset)) else frozenset())
    touched = [entry.rel for entry in entries if entry.writes] + [rel for rel, _ in removals.rows]
    closed = sorted(set(filter(None, (_no_write(Path(project) / rel) for rel in touched))))
    words = [trouble.short for trouble in troubles] + ([f"нет права записи: {', '.join(closed[:5])}"
             + (f" и ещё {len(closed) - 5}" if len(closed) > 5 else "")] if closed else [])
    return words, sorted(rel for rel in held if rel.startswith(door.GUARD_PARTS))


def _draft_version(root: Path, package: Path, commit: str, tag: str) -> tuple:
    """(черновик папки версии | None, почему его нет). Файлы берутся из выпуска, а не со стенда:
    стенд дописан раскладкой, и папка разошлась бы с подписанной описью."""
    draft = root / "versions" / f"{release_inventory.version_name(tag, commit)}{DRAFT_SUFFIX}"
    draft.mkdir(parents=True)
    try:
        release_inventory.lay_verified(package, tag, commit, draft)
    except (release_inventory.Broken, OSError) as why:
        drop(draft)
        return None, f"папка версии не положена: {why}"
    return draft, ""


def publish(draft: Path) -> Path:
    """Черновик → versions/<v>, только для чтения. Стоящую под этим именем меняет, только если она ничья."""
    final = draft.with_name(draft.name.removesuffix(DRAFT_SUFFIX))
    if final.exists():
        if os.path.realpath(final) == os.path.realpath(draft.parent.parent / "current") or _held(final):
            drop(draft)
            return final
        drop(final)
    draft.rename(final)   # до закрытия: каталог без права записи не переименовать
    release_links.seal(final)
    os.utime(final)
    return final


def _guilty(root: Path, package: Path, previous: str, reds: dict, guard: list, project: Path, gates) -> tuple:
    """Красные стенда → (виновные, неподсудные). Виновна та, что на стенде прежнего выпуска зелёная."""
    base = Path(tempfile.mkdtemp(prefix=STAND_PREFIX, dir=root))
    try:
        control = Stand(base, package, previous)
        control.overlay(project, guard)
        before = gates(control, frozenset(reds))
    except (JudgeBroken, OSError, subprocess.SubprocessError) as trouble:
        raise JudgeBroken(f"красные {', '.join(sorted(reds))} не с чем сверить: {trouble}") from trouble
    finally:
        drop(base)
    unjudged = {name for name in reds if before[name] or name in before.не_прогнаны}
    return {name: why for name, why in reds.items() if name not in unjudged}, sorted(unjudged)


def judge(project: Path, package: Path, commit: str, previous: str, *, main_checks, read_reds, limit: int,
          tag: str = "") -> Verdict:
    """Суд выпуска commit над копией project. main_checks(корень) → имена главных; read_reds(вывод, имена) →
    счёт красных с .причины и .не_прогнаны или None; пустые главные — судятся только права."""
    project, package = Path(project), Path(package)

    def gates(stand: Stand, names: frozenset):
        found = read_reds(run_gates(stand, names, limit), names)
        if found is None:
            raise JudgeBroken("проверки на стенде не дали итога")
        return found
    root = None
    try:
        root = open_root(project)
        clean(root)
        root = open_root(project)
        base = Path(tempfile.mkdtemp(prefix=STAND_PREFIX, dir=root))
        stand = Stand(base, package, commit)
        words, guard = foresee(stand, project, package)
        if words:
            return Verdict(refusal="; ".join(words))
        draft, not_laid = _draft_version(root, package, commit, tag)
        names = frozenset(main_checks(stand.project) or ())
        trouble = ""
        if names:
            stand.overlay(project, guard)
            found = gates(stand, names)
            if found:   # моргнувшая под нагрузкой не приговор: судится только красная и при повторе
                again = gates(stand, frozenset(found))
                found = again if not again.не_прогнаны else found
            reds = {name: found.причины.get(name, []) for name in sorted(found)}
            drop(base)   # второй стенд — на место первого: диск копии мал
            guilty, unjudged = (_guilty(root, package, previous, reds, guard, project, gates) if reds else ({}, []))
            if guilty:
                kept = f"; удержан сторож команд копии: {', '.join(guard)}" if guard else ""
                return Verdict(refusal=f"новые красные: {', '.join(guilty)}{kept}", reds=guilty)
            unjudged = sorted({*unjudged, *found.не_прогнаны})
            trouble = f"на стенде не судятся: {', '.join(unjudged)}" if unjudged else ""
        folder = publish(draft) if draft else None
        if folder:
            sweep_versions(root)
        return Verdict(trouble="; ".join(filter(None, (trouble, not_laid))), folder=folder)
    except Exception as broken:  # noqa: BLE001 — любой сбой суда не приговор выпуску
        kind = "" if isinstance(broken, JudgeBroken) else f"{type(broken).__name__}: "
        return Verdict(trouble=f"{kind}{broken}")
    finally:
        if root is not None and root.is_dir():
            with contextlib.suppress(OSError):
                clean(root)
