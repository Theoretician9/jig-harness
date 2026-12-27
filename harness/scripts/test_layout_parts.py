#!/usr/bin/env python3
"""Раскладчик пакета, разрезанный на части, не остаётся без них ни на одном пути доставки.

Точка входа razlozhit-harnes.sh живёт в пакете, части — scripts/lib/layout_*.sh, читает их layout_parts.sh. Копия, получившая
точку входа без части, обязана отказать до первого действия: полуразложенный проект хуже прежнего.

Случаи:
  Д1 части на диске и в загрузчике одни и те же, меньше десяти, точка входа зовёт его до настроек и доводов;
  Д2 части нет, она обрезана посередине или между функциями, пуста — код 3 («не начата»: обновлятор не кладёт
     прежнюю версию поверх), часть названа в строке отказа, проект и каталоги стенда прежние;
  Д3 публичная сборка держит каждую часть обязательной: без неё сборка падает;
  Д4 обновление с выпуска, где раскладчик был одним файлом: git приносит части вместе с точкой входа,
     раскладка проходит; откат на прежний выпуск раскладывает прежним одним файлом;
  Д6 подставной дом с настоящей командой crontab впереди: судья расписания отказывает и называет причину; свой
     дом и своя подстава — писать можно. За системную выдана подстава стенда, живая не зовётся;
  Д5 обе двери установки без части отказывают до первого действия и называют её.

Пока заплата точки входа в пакет не уложена, стенд прикладывает её сам (.tasks/*/razlozhit-parts.patch).
Дверь: LAYOUT_PARTS_PATCH — заплата. Живой пакет и живой проект не трогаются.
Команды машины (crontab, службы, tmux, sudo) подменены у каждого зова: crontab живёт по пользователю, а не по HOME.
Живое расписание читается до и после, разница — красная.
    python3 scripts/test_layout_parts.py     # 0 — падений нет, 1 — красная, 77 — в пакете прежний раскладчик
"""
import getpass
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import demon_parts  # noqa: E402
import machine_stubs  # noqa: E402
from selftest_cases import Cases  # noqa: E402
from stand import git_with  # noqa: E402

ENTRY = "razlozhit-harnes.sh"
MASK = demon_parts.PACKAGE_PARTS[ENTRY]
REFUSAL = "РАСКЛАДКА НЕ НАЧАТА: "
REFUSAL_LIMIT_SEC = 60   # отказ приходит за доли секунды; раскладчик, прошедший мимо него, идёт минуты
LOADER = f"scripts/lib/{demon_parts.PACKAGE_LOADER}"
NAMED = re.compile(r'^ +"\$HERE/(scripts/lib/layout_\w+\.sh)"', re.M)
LOADING = re.compile(rf'^if ! source "\$HERE/{re.escape(LOADER)}".*?^fi\n', re.M | re.S)
cases = Cases()
git = git_with(config=("user.name=проба", "user.email=proba@stand"))


def package_root() -> Path:
    beside = HERE.parent.parent
    return beside if (beside / "harness" / ENTRY).is_file() else config.katalog_paketa()


def parts_patch() -> Path | None:
    named = os.environ.get("LAYOUT_PARTS_PATCH")
    found = [Path(named)] if named else sorted(HERE.parent.glob(".tasks/*/razlozhit-parts.patch"))
    return found[0] if found else None


def split_package(work: Path) -> tuple[Path, str] | None:
    """(копия пакета с разрезанным раскладчиком, его текст одним файлом); None — резать нечем."""
    package = work / "пакет"
    shutil.copytree(package_root(), package, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    harness = package / "harness"
    # Дерево ветки новее пакета: части и двери установки судятся его.
    for rel in [*(p.relative_to(HERE).as_posix() for p in HERE.glob("lib/layout_*.sh")),
                "lib/demon_parts.py", "lib/schedule_guard.py", "install-user.sh"]:
        shutil.copy2(HERE / rel, harness / "scripts" / rel)
    if not LOADING.search((harness / ENTRY).read_text(encoding="utf-8")):
        patch = parts_patch()
        if patch is None:
            return None
        done = subprocess.run(["git", "apply", str(patch.resolve())], cwd=package, capture_output=True, text=True,
                              env={**os.environ, "GIT_CEILING_DIRECTORIES": str(work)})
        cases.check("заплата точки входа ложится на пакет", (0, ""), (done.returncode, done.stderr.strip()[-300:]))
    return package, LOADING.sub("", demon_parts.text_at(harness / ENTRY))


def stub_path(folder: Path) -> str:
    return f"{machine_stubs.place(folder, 'curl')}:{os.environ['PATH']}"


class Stand:
    """Проект и паспорт одной установки; окружение вызывающего её ключей не перебивает."""

    def __init__(self, home: Path, package: Path):
        self.home, self.package, self.project = home, package, home / "proj"
        (home / "tmp").mkdir(parents=True)
        (home / "install.conf").write_text(
            f'PROJECT_DIR="{self.project}"\nPROJECT_NAME="стенд"\nAGENT_USER="{getpass.getuser()}"\n'
            f'LOG_DIR="{home}/log"\nHEARTBEAT_DIR="{home}/hb"\n', encoding="utf-8")
        sample = (package / "harness/config/harness.conf").read_text(encoding="utf-8")
        (home / "harness.conf").write_text(
            re.sub(r"(?m)^BACKUP_DIR=.*$", f'BACKUP_DIR="{home}/копии"', sample), encoding="utf-8")
        self.env = {"PATH": stub_path(home / "подставы"), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": str(home),
                    "TMPDIR": str(home / "tmp"), "HARNESS_HOME": str(home / "дом"), "HARNESS_SELFTEST": "1",
                    "HARNESS_LAYOUT_DERIVED": "0", "HARNESS_INSTALL_CONF": str(home / "install.conf"),
                    "HARNESS_CONF": str(home / "harness.conf"), "PYTHONDONTWRITEBYTECODE": "1",
                    "HARNESS_PROCESS_LIBRARY_LOCAL": str(home / "слой.json")}

    def lay(self, *words: str, limit: int = 1200) -> subprocess.CompletedProcess:
        # timeout шлёт TERM всей группе: самотест раскладчика, ушедший мимо отказа, уберёт свой стенд сам.
        return subprocess.run(["timeout", "-k", "30", str(limit), "bash", str(self.package / "harness" / ENTRY), *words],
                              env=self.env, capture_output=True, text=True)

    def picture(self) -> dict:
        return {p.relative_to(self.home).as_posix(): (p.stat().st_mtime_ns, p.is_file() and p.read_bytes())
                for p in sorted(self.home.rglob("*"))}


def verdict(done: subprocess.CompletedProcess) -> tuple:
    return done.returncode, "раскладка завершена" in done.stdout or (done.stdout + done.stderr).strip()[-400:]


def case_d1(harness: Path) -> list[str]:
    text = (harness / ENTRY).read_text(encoding="utf-8")
    named = [LOADER, *NAMED.findall((harness / LOADER).read_text(encoding="utf-8"))]
    on_disk = [p.relative_to(harness).as_posix() for p in demon_parts.parts_of(harness, ENTRY)]
    cases.check("Д1 части есть (пусто — судить нечего) и их меньше десяти", True, 1 < len(named) < 10)
    cases.check("Д1 части на диске и в загрузчике одни и те же", on_disk, sorted(named))
    called = LOADING.search(text)
    cases.check("Д1 точка входа зовёт загрузчик раньше настроек, доводов и замка", True,
                called is not None and called.start() < text.index("\nCONF="))
    return named


def missed_refusal(stand: Stand, parts: list[str]) -> str:
    """Первый случай, где раскладчик без части не отказал как должен; пусто — отказал везде."""
    for rel in parts:
        part = stand.package / "harness" / rel
        whole = part.read_text(encoding="utf-8")
        stage = re.search(rf"^{part.stem}(_load)?\(\) {{", whole, re.M).start()
        for how, text in (("нет", None), ("пуста", ""), ("обрезана посередине", whole[:len(whole) - 40]),
                          ("обрезана до этапа", whole[:stage])):
            part.unlink() if text is None else part.write_text(text, encoding="utf-8")
            for words in ([], ["--selftest"], ["--откат", "/нет"]):
                done = stand.lay(*words, limit=REFUSAL_LIMIT_SEC)
                line = next((l for l in done.stderr.splitlines() if l.startswith(REFUSAL)), "")
                if done.returncode != 3 or part.name not in line or done.stdout:
                    part.write_text(whole, encoding="utf-8")
                    return f"{part.name} {how} {words}: код {done.returncode}, {done.stderr[-200:]!r}"
            part.write_text(whole, encoding="utf-8")
    return ""


def case_d2(stand: Stand, parts: list[str]) -> None:
    stand.project.mkdir()
    (stand.project / "свой.txt").write_text("проект копии\n", encoding="utf-8")
    before = stand.picture()
    cases.check("Д2 без части, с пустой и с обрезанной — код 3 и её имя в строке отказа", "", missed_refusal(stand, parts))
    cases.check("Д2 проект и каталоги стенда прежние", True, stand.picture() == before)


def case_d3(parts: list[str]) -> None:
    table = next(p for p in (HERE.parent / "harness/config", HERE.parent / "config") if p.is_dir()) / "public-build.yaml"
    kept = yaml.safe_load(table.read_text(encoding="utf-8"))["оставить"]
    cases.check("Д3 каждая часть обязательна в публичной сборке, лишних нет", sorted(f"harness/{p}" for p in parts),
                sorted(name for name in kept if Path(name).match(MASK)))


def commit(public: Path, message: str) -> str:
    git(public, "add", "-A")
    git(public, "commit", "-q", "-m", message)
    return git(public, "rev-parse", "HEAD").strip()


def case_d4(work: Path, package: Path, monolith: str) -> None:
    """Публичная история стенда: выпуск с раскладчиком одним файлом, за ним — разрезанный."""
    public = work / "публичный"
    shutil.copytree(package, public, symlinks=True)
    entry = public / "harness" / ENTRY
    split = entry.read_text(encoding="utf-8")
    parts = {p: p.read_text(encoding="utf-8") for p in demon_parts.parts_of(public / "harness", ENTRY)}
    git(public, "init", "-q", "-b", "master")
    entry.write_text(monolith, encoding="utf-8")
    for part in parts:
        part.unlink()
    old = commit(public, "одним файлом")
    for path, text in {entry: split, **parts}.items():
        path.write_text(text, encoding="utf-8")
    new = commit(public, "частями")

    git(None, "clone", "-q", str(public), str(work / "пакет-копии"))
    stand = Stand(work / "копия", work / "пакет-копии")
    git(stand.package, "reset", "-q", "--hard", old)
    laid = stand.project / "scripts/lib"
    cases.check("Д4 прежний выпуск, раскладчик одним файлом: раскладка прошла", (0, True), verdict(stand.lay()))
    cases.check("Д4 частей у копии до обновления нет", [], sorted(p.name for p in laid.glob("layout_*.sh")))
    git(stand.package, "merge", "-q", "--ff-only", new)
    cases.check("Д4 обновление: раскладка частями прошла", (0, True), verdict(stand.lay()))
    cases.check("Д4 части легли и в проект", sorted(p.name for p in parts), sorted(p.name for p in laid.glob("layout_*.sh")))
    git(stand.package, "reset", "-q", "--hard", old)
    cases.check("Д4 откат пакета: прежний раскладчик раскладывает без частей", (0, True), verdict(stand.lay()))


def case_d5(work: Path, package: Path, parts: list[str]) -> None:
    home = work / "дом-установки"
    home.mkdir()
    env = {"PATH": stub_path(work / "подставы-установки"), "HARNESS_SELFTEST": "1", "LANG": "C.UTF-8", "HOME": str(home), "TMPDIR": str(home)}
    doors = {"USTANOVIT.sh": ["bash", str(package / "USTANOVIT.sh"), "--dry-run"],
             "install-user.sh": ["bash", str(package / "harness/scripts/install-user.sh")]}
    judge = f'source "{package}/harness/{LOADER}" && layout_parts_load "{package}/harness"'
    whole = subprocess.run(["bash", "-c", judge], env=env, capture_output=True, text=True, timeout=60)
    cases.check("Д5 целый пакет: загрузчик читает все части молча", (0, ""), (whole.returncode, whole.stdout + whole.stderr))
    part = package / "harness" / parts[-1]
    kept = part.read_text(encoding="utf-8")
    for how, text in (("нет", None), ("пуста", "")):
        part.unlink() if text is None else part.write_text(text, encoding="utf-8")
        for name, command in doors.items():
            done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
            cases.check(f"Д5 {name}, часть {how}: код 1, часть названа", (1, True),
                        (done.returncode, part.name in done.stderr or (done.stdout + done.stderr)[-300:]))
        part.write_text(kept, encoding="utf-8")
    cases.check("Д5 двери установки в домашнем каталоге ничего не завели", [], [p.name for p in home.iterdir()])


def case_d6(work: Path) -> None:
    """Живой crontab судится по каталогу команды: SYSTEM_DIRS стенда указывает на его подставу."""
    calls = work / "дверь"
    folder = machine_stubs.place(calls)
    judge = (f"import sys; sys.path.insert(0, {str(HERE / 'lib')!r}); import schedule_guard as d; "
             "d.SYSTEM_DIRS = (sys.argv[1],) if sys.argv[1] else d.SYSTEM_DIRS; "
             "real = d.pwd.getpwuid; d.pwd.getpwuid = lambda uid: d.pwd.struct_passwd("
             "[*real(uid)[:5], sys.argv[2] or real(uid)[5], *real(uid)[6:]]); print(d.refusal())")
    me = pwd.getpwuid(os.getuid())
    own, unit = me.pw_dir, f"/home/{me.pw_name}"
    for name, system, extra, word, passwd in (
            ("чужой дом, команда системная", str(folder), {"HOME": str(work)}, "не дом пользователя", ""),
            ("самотест, команда системная", str(folder), {"HOME": own, "HARNESS_SELFTEST": "1"}, "идёт самотест", ""),
            ("свой дом — чистая установка", str(folder), {"HOME": own}, "", ""),
            ("HOME юнита, дом в passwd другой", str(folder), {"HOME": unit}, "", "/srv/agent-home"),
            ("чужой дом, дом в passwd другой", str(folder), {"HOME": str(work)}, "не дом пользователя", "/srv/agent-home"),
            ("чужой дом, своя подстава", "", {"HOME": str(work)}, "", "")):
        done = subprocess.run([sys.executable, "-B", "-c", judge, system, passwd], capture_output=True, text=True, timeout=60,
                              env={"PATH": f"{folder}:{os.environ['PATH']}", "LANG": "C.UTF-8", **extra})
        cases.check(f"Д6 {name}: {'отказ со словами' if word else 'писать можно'}", (0, True),
                    (done.returncode, word in done.stdout and bool(word) == bool(done.stdout.strip()) or done.stdout + done.stderr))


def main() -> int:
    before = machine_stubs.live_crontab()
    code = judged()
    if machine_stubs.live_crontab() != before:
        print("  ПЛОХО живой crontab пользователя изменился за время пробы — сверьте его с копией")
        return 1
    return code


def judged() -> int:
    with tempfile.TemporaryDirectory(prefix="dc-layout-parts-") as name:
        work = Path(name)
        built = split_package(work)
        if built is None:
            print(f"ЧАСТИ РАСКЛАДЧИКА: в пакете {package_root()} раскладчик одним файлом, заплаты нет — судить нечего")
            return 77
        package, monolith = built
        parts = case_d1(package / "harness")
        case_d2(Stand(work / "отказ", package), parts)
        case_d3(parts)
        case_d4(work, package, monolith)
        case_d6(work)
        case_d5(work, package, parts)
    print(f"ЧАСТИ РАСКЛАДЧИКА: путей {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
