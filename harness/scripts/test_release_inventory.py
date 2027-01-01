#!/usr/bin/env python3
"""Проба: папка версии у всех копий побайтно одна, и подпись выпуска её покрывает.

Стенд — свой репозиторий выпуска, свои ключи и паспорт. Опись пишет release_inventory.py, тег ставит
настоящий release_tag.py --подписать, две копии кладут папку сами и сверяют её до переключения.
Каждая порча папки, описи и подписи — отказ со своей причиной.

--раскладка — ещё и пакет машины: папка по описи равна тому, что кладёт его раскладчик (минуты).

    python3 scripts/test_release_inventory.py [--раскладка]     # 0 — неудач нет, 1 — есть
"""
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import release_inventory as inventory  # noqa: E402
from stand import git_with  # noqa: E402

TOOL = HERE / "lib" / "release_inventory.py"
TAGGER = HERE / "lib" / "release_tag.py"
TAG = "v1.0.0"
FILES = {
    "VERSION": "1.0.0\n",
    "harness/scripts/a.py": "print('a')\n",
    "harness/scripts/run.sh": "#!/bin/sh\n",
    "harness/hooks/guard.py": "guard\n",
    "harness/config/x.yaml": "x: 1\n",
    "harness/STATE.md": "заготовка\n",
    "harness/razlozhit-harnes.sh": "раскладчик\n",
    "sluzhebnoe/UNIFIED/00.md": "глава\n",
}
FOLDER = {"scripts/a.py", "scripts/run.sh", "scripts/hooks/guard.py", "harness/config/x.yaml", "UNIFIED/00.md"}
failed = 0


def case(name: str, expected, got) -> None:
    global failed
    good = expected == got
    failed += not good
    print(f"  ок    {name}" if good else f"  ПЛОХО {name}: ждали {expected!r}, вышло {got!r}")


class Release:
    """Репозиторий сборки со своими ключами и паспортом."""

    def __init__(self, root: Path) -> None:
        self.root, self.repo = root, root / "build"
        self.env = {**os.environ, "HOME": str(root), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "PYTHONDONTWRITEBYTECODE": "1", "HARNESS_INSTALL_CONF": str(root / "install.conf"),
                    "PUBLIC_COMMIT_NAME": "stand", "PUBLIC_COMMIT_EMAIL": "stand@example.invalid"}
        self.env.pop("SSH_AUTH_SOCK", None)
        self.git = git_with(env=self.env, config=("user.name=stand", "user.email=stand@example.invalid"))
        self.signers = self._key("release")
        self.alien = self._key("alien")
        (root / "install.conf").write_text(
            f'RELEASE_SIGNERS_FILE="{self.signers}"\nRELEASE_SIGNING_KEY_FILE="{root / "release"}"\n')
        for rel, text in FILES.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.git(self.repo, "init", "-q", "-b", "master")

    def _key(self, name: str) -> Path:
        path = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "stand", "-f", str(path)], check=True)
        kind, body = Path(f"{path}.pub").read_text().split()[:2]
        signers = self.root / f"{name}-signers"
        signers.write_text(f'harness-release namespaces="git" {kind} {body}\n')
        return signers

    def tool(self, *args) -> tuple:
        done = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True,
                              env=self.env)
        return done.returncode, done.stdout.strip()

    def commit(self) -> str:
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-q", "-m", "выпуск")
        return self.git(self.repo, "rev-parse", "HEAD")

    def sign(self) -> tuple:
        done = subprocess.run([sys.executable, str(TAGGER), "--подписать", str(self.repo), TAG],
                              capture_output=True, text=True, env=self.env)
        return done.returncode, done.stdout + done.stderr


def released(base: Path, name: str, spoil=None, with_inventory: bool = True) -> tuple:
    """(выпуск, коммит, код подписи, слова подписи); spoil правит сборку после описи."""
    root = base / name
    root.mkdir()
    release = Release(root)
    if with_inventory:
        code, words = release.tool("--write", release.repo)
        if code:
            raise RuntimeError(f"стенд: опись не написана: {words}")
    if spoil:
        spoil(release.repo)
    commit = release.commit()
    return release, commit, *release.sign()


def bytes_of(folder: Path) -> dict:
    return {path.relative_to(folder).as_posix(): (path.read_bytes(), path.stat().st_mode & 0o777)
            for path in folder.rglob("*") if path.is_file()}


def forge(folder: Path) -> None:
    """Подменён файл, и SHA256SUMS папки переписан под него: выдаёт только подписанная опись."""
    target, listing = folder / "scripts/a.py", folder / inventory.SUMS
    before = hashlib.sha256(target.read_bytes()).hexdigest()
    target.write_text("зло\n")
    listing.write_text(listing.read_text().replace(before, hashlib.sha256(target.read_bytes()).hexdigest()))


def stand_cases(base: Path) -> None:
    release, commit, code, _ = released(base, "good")
    case("выпуск с описью подписан", 0, code)
    first, second = base / "copy-1", base / "copy-2"
    for folder in (first, second):
        case(f"{folder.name}: папка легла", (0, f"папка версии: файлов {len(FOLDER)}"),
             release.tool("--lay", release.repo, commit, folder))
    case("папка двух копий побайтно одна", bytes_of(first), bytes_of(second))
    case("в папке ровно файлы выпуска и SHA256SUMS", FOLDER | {inventory.SUMS}, set(bytes_of(first)))
    case("сценарий исполняемый, хотя в git нет", 0o755, (first / "scripts/run.sh").stat().st_mode & 0o777)
    listed = subprocess.run(["sha256sum", "-c", "--quiet", inventory.SUMS], cwd=first, capture_output=True)
    case("SHA256SUMS принимает sha256sum", 0, listed.returncode)

    def verify(folder: Path) -> tuple:
        return release.tool("--verify", release.repo, TAG, commit, folder)
    case("целая папка сошлась", (0, "сошлось"), verify(first))
    case("чужой ключ — отказ", (1, "отказ: подпись не сошлась"),
         release.tool("--verify", release.repo, TAG, commit, first, release.alien))
    case("тега нет — отказ", (1, "отказ: нет тега"), release.tool("--verify", release.repo, "v9", commit, first))

    apart, damage = "папка разошлась с описью: ", {
        "изменён": lambda f: (f / "scripts/a.py").write_text("зло\n"),
        "пропал": lambda f: (f / "UNIFIED/00.md").unlink(),
        "лишний": lambda f: (f / "scripts/z.py").write_text("z"),
        "право": lambda f: (f / "scripts/run.sh").chmod(0o644),
        "ссылка": lambda f: (f / "scripts/l").symlink_to("a.py"),
        "SHA256SUMS": lambda f: (f / inventory.SUMS).write_text("x\n"),
        "подмена вместе с SHA256SUMS": forge,
    }
    reasons = {
        "изменён": apart + "изменён файл scripts/a.py",
        "пропал": apart + "нет файла UNIFIED/00.md",
        "лишний": apart + "лишний файл scripts/z.py",
        "право": apart + "право исполнения не то: scripts/run.sh",
        "ссылка": "ссылка в папке версии: scripts/l",
        "SHA256SUMS": apart + f"изменён файл {inventory.SUMS}",
        "подмена вместе с SHA256SUMS": apart + f"изменён файл {inventory.SUMS}",
    }
    for number, (name, spoil) in enumerate(damage.items()):
        folder = base / f"spoiled-{number}"
        release.tool("--lay", release.repo, commit, folder)
        spoil(folder)
        case(f"{name} — отказ с именем файла", (1, f"отказ: {reasons[name]}"), verify(folder))

    bare, bare_commit, code, _ = released(base, "bare", with_inventory=False)
    case("выпуск без описи подписывается, как прежде", 0, code)
    bare.tool("--lay", bare.repo, bare_commit, base / "bare-copy")
    case("папку такого выпуска копия не включает", (1, "отказ: выпуск не везёт описи папки"),
         bare.tool("--verify", bare.repo, TAG, bare_commit, base / "bare-copy"))

    stale, _, code, words = released(
        base, "stale", spoil=lambda repo: (repo / "harness/scripts/a.py").write_text("правка после описи\n"))
    case("опись отстала от файлов — тег не ставится", (1, True, ""),
         (code, "изменён файл scripts/a.py" in words, stale.git(stale.repo, "tag", "-l")))


def build_cases(base: Path) -> None:
    """Сборщик пишет опись только по ключу двери и ровно по тому, что собрал."""
    package = base / "package"
    (base / "project").mkdir()
    for rel in ("harness/scripts/a.py", "harness/config/x.yaml", "UNIFIED/00.md"):
        path = package / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"проект {base / 'project'}\n", encoding="utf-8")
    git = git_with(config=("user.name=stand", "user.email=stand@example.invalid"))
    git(package, "init", "-q", "-b", "master")
    git(package, "add", "-A")
    git(package, "commit", "-q", "-m", "пакет")
    (base / "install.conf").write_text(f"PROJECT_DIR={base / 'project'}\n", encoding="utf-8")
    (base / "harness.conf").write_text("", encoding="utf-8")
    (base / "public-build.yaml").write_text("обезличить_ключи:\n  - PROJECT_DIR\n", encoding="utf-8")
    found = {}
    for name, keys in (("plain", []), ("listed", ["--опись-папки"])):
        build = base / name
        build.mkdir()
        done = subprocess.run([sys.executable, str(HERE / "build-public.py"), "--пакет", str(package), "--куда",
                               str(build), "--паспорт", str(base / "install.conf"), "--конфиг",
                               str(base / "harness.conf"), "--данные", str(base / "public-build.yaml"),
                               "--коммит", "HEAD", *keys], capture_output=True, text=True)
        case(f"сборка {name} прошла", (0, ""), (done.returncode, done.stderr[-300:] if done.returncode else ""))
        found[name] = build / inventory.INVENTORY
    case("без ключа описи нет", False, found["plain"].exists())
    declared = inventory.parse(found["listed"].read_text(encoding="utf-8")) if found["listed"].exists() else {}
    built = inventory.parse(inventory.render(inventory.tree_files(base / "listed")))
    case("опись сборки равна обезличенным файлам", (True, built), ("UNIFIED/00.md" in declared, declared))


def layout_stand(base: Path, package: Path, commit: str) -> Path:
    """Проект, разложенный раскладчиком самого пакета; живых настроек машины стенд не видит."""
    git, source, project = git_with(), base / "package", base / "project"
    for folder in (source, project, base / "home", base / "log", base / "tmp"):
        folder.mkdir()
    archive = base / "package.tar"
    git(package, "archive", "--format=tar", "-o", str(archive), commit)
    subprocess.run(["tar", "-xf", str(archive), "-C", str(source)], check=True)
    user = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    (base / "install.conf").write_text(f'PROJECT_DIR="{project}"\nPROJECT_NAME="стенд"\nAGENT_USER="{user}"\n'
                                       f'LOG_DIR="{base / "log"}"\nHEARTBEAT_DIR="{base / "heartbeat"}"\n')
    sample = (source / "harness/config/harness.conf").read_text(encoding="utf-8")
    (base / "harness.conf").write_text(f'{sample}\nBACKUP_DIR="{base / "backups"}"\n', encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "HOME": str(base / "home"), "LC_ALL": "C.UTF-8", "TMPDIR": str(base / "tmp"),
           "HARNESS_HOME": str(base / "machine"), "HARNESS_INSTALL_CONF": str(base / "install.conf"),
           "HARNESS_CONF": str(base / "harness.conf"), "HARNESS_STARTER": str(source), "HARNESS_SELFTEST": "1",
           "HARNESS_PROCESS_LIBRARY_LOCAL": str(base / "process-layer.json"), "HARNESS_TG_SEND": ""}
    done = subprocess.run(["bash", str(source / "harness/razlozhit-harnes.sh")], env=env,
                          capture_output=True, text=True, stdin=subprocess.DEVNULL)
    case("раскладка пакета прошла", (0, ""), (done.returncode, done.stderr[-300:] if done.returncode else ""))
    return project


def layout_cases(base: Path) -> None:
    package = Path(os.environ.get("PACKAGE_DIR") or "/home/user/starter/STARTER-PACKAGE")
    commit = git_with()(package, "rev-parse", "HEAD")
    project = layout_stand(base, package, commit)
    inventory.lay(package, commit, base / "folder")
    rows = inventory.folder_rows(base / "folder")
    del rows[inventory.SUMS]
    laid = {}
    for part in ("scripts", "harness", "UNIFIED"):
        for path in (project / part).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                laid[path.relative_to(project).as_posix()] = (
                    hashlib.sha256(path.read_bytes()).hexdigest(), "755" if path.stat().st_mode & 0o100 else "644")
    apart = sorted(path for path in set(rows) | set(laid) if rows.get(path) != laid.get(path))
    case(f"папка равна раскладке ({len(laid)} файлов)", ([], True), (apart[:20], len(laid) > 1000))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="release-inventory-") as scratch:
        stand_cases(Path(scratch))
        (Path(scratch) / "building").mkdir()
        build_cases(Path(scratch) / "building")
    if "--раскладка" in sys.argv[1:]:
        with tempfile.TemporaryDirectory(prefix="release-inventory-") as scratch:
            layout_cases(Path(scratch))
    print(f"неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
