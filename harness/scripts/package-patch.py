#!/usr/bin/env python3
"""Дверь «положить заплату в пакет»: проверка до укладки, замок очереди слияния, один коммит.

    package-patch.py <заплата> --сообщение <файл> [--ждать-мин N] [--сухо [--ветка <имя>]] [--на-сменившийся]

Зачем. Файлы пакета без пары в проекте (USTANOVIT.sh, раскладчик) очередь слияния не несёт, их клали
скриптами смены. 26.12 такая заплата дала тексту мутации второе место, и поезд выпусков стоял час; другой
скрипт держал замок хода, пока ждал замок очереди, и сорвал заход поезда.

Порядок: коммит «HEAD пакета + заплата» собирается объектами git, рабочая копия не тронута; в нём судятся
разбор файлов и тексты мутаций, чей предмет — файлы заплаты; потом ждут замок очереди; HEAD пакета за это
время сдвинулся — проверка заново уже под замком. Замок хода выпуска не нужен: срез поезда — sha пакета, а
укладка — один коммит, идущий ход её не видит, следующий увезёт целиком.

--сухо — только проверка, без замка и укладки.
--ветка — только с --сухо: таблицы мутаций берутся из неё, а не из master. Уложить заплату, которая без
своей ветки ломает тексты, дверь не умеет: следующий срез увёз бы её одну.
--на-сменившийся — уложить и тогда, когда файл уже не тот, с которого снята заплата.
Код: 0 — уложена (или проверка чиста); 1 — заплата не годится, пакет не тронут; 2 — зов или среда;
3 — замок не освободился за срок, пакет не тронут.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import queue_lock  # noqa: E402

# Имя корня пакета в таблицах мутаций; каталог с этим именем в стенде сверки даёт строки отказа,
# одинаковые до и после заплаты, — иначе прежняя беда читалась бы как новая.
PACKAGE_ROOT = "${STARTER_DIR}"
TABLES = (("harness/config/invariants.yaml", "инварианты", "HARNESS_INVARIANTS"),
          ("harness/config/probe-mutations.yaml", "пробы", "HARNESS_PROBE_MUTATIONS"))
TEXTS_DONE = "=== сверка текстов: мутаций "


class Refusal(Exception):
    """Отказ двери: code — код возврата."""

    def __init__(self, text: str, code: int = 1):
        super().__init__(text)
        self.code = code


def git(repo: Path, *args: str, env: dict | None = None) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=off", *args], capture_output=True,
                          stdin=subprocess.DEVNULL, env={**os.environ, **(env or {})})
    if done.returncode:
        raise Refusal(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout


def head_of(repo: Path, ref: str = "HEAD") -> str:
    return git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def candidate(package: Path, head: str, patch: Path, message: Path) -> str:
    """Коммит «head + заплата»; пишутся только объекты, индекс свой."""
    with tempfile.TemporaryDirectory(prefix="package-patch-") as tmp:
        env = {"GIT_INDEX_FILE": f"{tmp}/index"}
        git(package, "read-tree", head, env=env)
        git(package, "apply", "--cached", str(patch), env=env)
        tree = git(package, "write-tree", env=env).decode().strip()
    if tree == git(package, "rev-parse", f"{head}^{{tree}}").decode().strip():
        raise Refusal("заплата ничего не меняет")
    return git(package, "commit-tree", tree, "-p", head, "-F", str(message)).decode().strip()


def changed_files(package: Path, head: str, commit: str) -> list[str]:
    raw = git(package, "diff", "--name-only", "--no-renames", "-z", head, commit)
    return [path for path in raw.decode().split("\0") if path]


def blob_of(package: Path, commit: str, path: str) -> str:
    """Имя содержимого файла в коммите; пусто — файла нет."""
    listed = git(package, "ls-tree", "-z", commit, "--", path).decode()
    return listed.split()[2] if listed else ""


def changed_since(package: Path, head: str, patch: Path) -> list[str]:
    """Файлы, которые в head уже не те, с которых снята заплата (строки index). git apply терпит сдвиг
    строк и молча лёг бы на другую версию."""
    with tempfile.TemporaryDirectory(prefix="package-patch-") as tmp:
        env = {"GIT_INDEX_FILE": f"{tmp}/index"}
        try:
            git(package, "apply", f"--build-fake-ancestor={tmp}/index", str(patch))
        except Refusal as refusal:
            raise Refusal("прежняя версия файлов заплаты не известна: нужна заплата из git diff со строкой index "
                          f"от версии, лежащей в пакете ({refusal})") from refusal
        listed = git(package, "ls-files", "-s", "-z", env=env).decode()
    seen = [entry.split("\t", 1) for entry in listed.split("\0") if entry]
    return [path for meta, path in seen if blob_of(package, head, path) != meta.split()[1]]


def torn_files(package: Path, commit: str, paths: list[str]) -> list[str]:
    """Файлы заплаты, уже лежащие в рабочей копии новыми: след оборванной укладки. Иная правка — Refusal."""
    listed = git(package, "status", "--porcelain", "--no-renames", "-z", "--untracked-files=all", "--", *paths).decode()
    dirty = [entry[3:] for entry in listed.split("\0") if entry]
    alien = []
    for path in dirty:
        target = package / path
        lying = git(package, "hash-object", f"--path={path}", str(target)).decode().strip() if target.is_file() else ""
        if lying != blob_of(package, commit, path):
            alien.append(path)
    if alien:
        raise Refusal(f"файл заплаты в рабочей копии пакета правят: {', '.join(alien)}")
    return dirty


def carried_by_queue(paths: list[str]) -> list[str]:
    """Файлы с парой в проекте: их несёт очередь слияния, заплата мимо неё развела бы пакет с проектом."""
    spec = importlib.util.spec_from_file_location("compare_with_package", HERE / "compare-with-package.py")
    compare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare)
    twins = {path: compare.место_в_проекте(path) for path in paths}
    return [path for path, twin in twins.items() if twin and not compare.живой(twin)]


def export(repo: Path, ref: str, paths: list[str], where: Path) -> None:
    """Файлы ref под where; которых в ref нет — пропускаются, о них скажет судья."""
    known = [p for p in git(repo, "ls-tree", "-r", "-z", "--name-only", ref, "--", *paths).decode().split("\0") if p]
    if known:
        with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", ref, "--", *known))) as packed:
            packed.extractall(where, filter="tar")


def broken_files(root: Path, paths: list[str]) -> list[str]:
    """«путь: причина» файлов, которые не разбираются своим языком."""
    found = []
    for path in paths:
        target = root / path
        if not target.is_file():
            continue
        try:
            if path.endswith(".sh"):
                done = subprocess.run(["bash", "-n", str(target)], capture_output=True, text=True)
                if done.returncode:
                    found.append(f"{path}: {done.stderr.strip()}")
            elif path.endswith(".py"):
                compile(target.read_bytes(), path, "exec")
            elif path.endswith((".yaml", ".yml")):
                yaml.safe_load(target.read_bytes())
            elif path.endswith(".json"):
                json.loads(target.read_bytes())
        except (SyntaxError, ValueError, yaml.YAMLError) as error:
            found.append(f"{path}: {error}")
    return found


def as_list(value) -> list:
    return value if isinstance(value, list) else [] if value is None else [value]


def subjects(entry: dict) -> list[str]:
    """Файлы, в которых ищется текст мутации записи (оба реестра)."""
    return [str(name) for key in ("механизм", "мутация_файл", "файл") for name in as_list(entry.get(key))]


def touched_records(project: Path, ref: str, paths: list[str]) -> dict[str, tuple[str, object, list[str]]]:
    """{переменная судьи: (ключ таблицы, записи, их файлы)} — только записи о файлах заплаты."""
    ours = {f"{PACKAGE_ROOT}/{path}" for path in paths}
    found = {}
    for table, key, variable in TABLES:
        records = (yaml.safe_load(git(project, "show", f"{ref}:{table}")) or {}).get(key) or {}
        named = records.items() if isinstance(records, dict) else enumerate(records)
        picked = {name: entry for name, entry in named
                  if isinstance(entry, dict) and entry.get("мутация") and ours & set(subjects(entry))}
        files = sorted({name for entry in picked.values() for name in subjects(entry)})
        found[variable] = (key, picked if isinstance(records, dict) else list(picked.values()), files)
    return found


def text_failures(project: Path, ref: str, package: Path, commit: str, records: dict, where: Path) -> set[str]:
    """Беды сверки текстов на файлах пакета из commit. Судья — mutation-probe.sh из ref."""
    names = [name for _, _, files in records.values() for name in files]
    prefix = PACKAGE_ROOT + "/"
    where.mkdir()
    export(project, ref, ["scripts/mutation-probe.sh", "scripts/lib",
                          *(n for n in names if not n.startswith(prefix))], where)
    packaged = [name.removeprefix(prefix) for name in names if name.startswith(prefix)]
    (where / PACKAGE_ROOT).mkdir()
    export(package, commit, packaged, where / PACKAGE_ROOT)
    env = {**os.environ, "MECH_STARTER": PACKAGE_ROOT}
    for variable, (key, picked, _) in records.items():
        table = where / f"{variable}.yaml"
        table.write_text(yaml.safe_dump({key: picked}, allow_unicode=True), encoding="utf-8")
        env[variable] = str(table)
    done = subprocess.run(["bash", "scripts/mutation-probe.sh", "--сверить-тексты"], cwd=where, env=env,
                          capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL)
    if TEXTS_DONE not in done.stdout:
        raise Refusal(f"сверка текстов мутаций не дала итога: {(done.stderr or done.stdout).strip()[-400:]}", 2)
    lines = (line.strip() for line in done.stdout.splitlines())
    return {line.removeprefix("ПЛОХО ") for line in lines if line.startswith("ПЛОХО ")}


def judge(project: Path, package: Path, ref: str, head: str, commit: str) -> list[str]:
    """Судит заплату на коммите commit; её файлы. Негодная — Refusal."""
    paths = changed_files(package, head, commit)
    if queued := carried_by_queue(paths):
        raise Refusal("у файлов есть пара в проекте, их несёт очередь слияния (правка — веткой, "
                      f"python3 scripts/merge-queue.py <ветка>): {', '.join(queued)}")
    with tempfile.TemporaryDirectory(prefix="package-patch-") as raw:
        tmp = Path(raw)
        (tmp / "files").mkdir()
        export(package, commit, paths, tmp / "files")
        if broken := broken_files(tmp / "files", paths):
            raise Refusal("файл после заплаты не разбирается:\n  " + "\n  ".join(broken))
        records = touched_records(project, ref, paths)
        if any(picked for _, picked, _ in records.values()):
            before = text_failures(project, ref, package, head, records, tmp / "before")
            after = text_failures(project, ref, package, commit, records, tmp / "after")
            if fresh := sorted(after - before):
                raise Refusal("заплата ломает тексты мутаций — сперва слить ветку, которая их чинит (проверить "
                              "вместе с ней: --сухо --ветка <имя>):\n  " + "\n  ".join(fresh))
            for line in sorted(after):
                print(f"беда текста мутации была и до заплаты: {line}")
    return paths


def judged(project: Path, package: Path, args: argparse.Namespace) -> tuple[str, str, list[str]]:
    """(HEAD пакета, проверенный коммит поверх него, файлы заплаты)."""
    index_lock = Path(git(package, "rev-parse", "--path-format=absolute", "--git-path", "index.lock").decode().strip())
    if index_lock.exists():
        raise Refusal(f"индекс пакета занят: {index_lock} — git пакета работает или был оборван; "
                      "процесса git нет — убрать этот файл и повторить")
    head = head_of(package)
    if not args.moved and (stale := changed_since(package, head, args.patch)):
        raise Refusal("файл сменился с тех пор, как снята заплата; снять её заново или --на-сменившийся: "
                      + ", ".join(stale))
    commit = candidate(package, head, args.patch, args.message)
    paths = judge(project, package, head_of(project, args.branch), head, commit)
    torn_files(package, commit, paths)
    print(f"проверено на пакете {head[:9]}: {', '.join(paths)}")
    return head, commit, paths


def land(project: Path, package: Path, args: argparse.Namespace, log_dir: Path) -> str:
    head, commit, paths = judged(project, package, args)
    if args.dry:
        return ""
    try:
        lock = queue_lock.take_blocking(log_dir, args.wait * 60)
    except queue_lock.Busy as busy:
        raise Refusal("замок очереди слияния не освободился за срок, пакет не тронут", 3) from busy
    with lock:
        if head_of(package) != head:
            print("пакет сдвинулся, пока ждали замок: проверка заново под замком")
            head, commit, paths = judged(project, package, args)
        if torn := torn_files(package, commit, paths):
            print(f"прошлая укладка оборвана, докладываю: {', '.join(torn)}")
            git(package, "add", "--", *torn)
        git(package, "merge", "--ff-only", "-q", commit)
    return commit


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("patch", type=Path)
    parser.add_argument("--сообщение", dest="message", type=Path, required=True)
    parser.add_argument("--ветка", dest="branch", default="master")
    parser.add_argument("--ждать-мин", dest="wait", type=float, default=120)
    parser.add_argument("--сухо", dest="dry", action="store_true")
    parser.add_argument("--на-сменившийся", dest="moved", action="store_true")
    args = parser.parse_args(argv)
    # Ожидание замка длится часами: строка о проверке нужна сразу, а не когда буфер уйдёт с концом.
    sys.stdout.reconfigure(line_buffering=True)
    args.patch, args.message = args.patch.resolve(), args.message.resolve()
    for given in (args.patch, args.message):
        if not given.is_file():
            print(f"ОТКАЗ: нет файла {given}")
            return 2
    if args.branch != "master" and not args.dry:
        print("ОТКАЗ: заплата и ветка едут вместе, дверь этого не умеет: --ветка — только с --сухо. "
              "Слить ветку первой или положить пару руками под замками")
        return 2
    project, package = Path(config.конфиг()["PROJECT_DIR"]), Path(config.katalog_paketa())
    try:
        commit = land(project, package, args, Path(config.log_dir()))
    except Refusal as refusal:
        print(f"ОТКАЗ: {refusal}")
        return refusal.code
    print(f"уложена: пакет {commit[:9]}" if commit else "годится, пакет не тронут")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
