#!/usr/bin/env python3
"""Гейт «обещание → носитель» на ДЕРЕВЕ СБОРКИ — том, что уходит копии.

Зачем. Судьи реестров (журналы, отправители, чтение своего текста, паспорта,
переключатели) судили master проекта, а копия получает пакет. У копий краснели
пробы, чей предмет в пакет не попал, и CLAUDE.md обещал носитель, которого в
пакете нет (письма копий sample-34, sample-27, CF, 12.2026). Поэтому дерево здесь —
пакет на коммите HEAD (или --срез), разложенный по местам проекта: в поезде
HARNESS_STARTER указывает на вид пакета на срезе, и гейт судит ровно срез.

Виды:
  a  журнал, в который пишет код → journals.yaml   (судья check-event-writers.py)
  b  отправитель владельцу → owner-senders.yaml     (судья check-owner-senders.py)
  c  чтение своего текста → own-text-reads.yaml     (судья check-own-text-probes.py)
  d  механизм → паспорт mechanisms.yaml              (судья check-registry.py, только сверка)
  e  у пробы есть предмет: файл, к которому проба идёт от своего места, есть в сборке
  f  у переключателя есть читатель                  (судья check-switches.py)
  g  носитель, названный в CLAUDE.md сборки, есть файлом
Чужие судьи идут КОПИЕЙ из дерева сборки, с корнем = деревом: так судит копия.

    python3 scripts/check-promise-carriers.py [--пакет DIR] [--срез REV] [--виды ae] [--предупреждать eg]
Код: 0 — у обещаний есть носители, 1 — дыра или пустое дерево сборки.
"""
from __future__ import annotations

import argparse
import ast
import functools
import importlib.util
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR / "lib"))
from config import katalog_paketa  # noqa: E402

KINDS = "abcdefg"
JUDGE_TIMEOUT_SEC = 900
CODE_EXT = (".py", ".sh")


@functools.cache
def _compare_module():
    """Соответствие мест проекта и пакета — одно, у сверки с пакетом: своя таблица разошлась бы."""
    spec = importlib.util.spec_from_file_location("compare_with_package", SCRIPT_DIR / "compare-with-package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_tree(package: Path, rev: str, dest: Path) -> tuple[list[str], list[str]]:
    """Раскладывает пакет на rev в dest по местам проекта; возвращает (проектные пути, все
    пути пакета). Опись — `git archive` самого пакета: то же, из чего собирается выпуск."""
    to_project = _compare_module().место_в_проекте
    packaged = []
    archive = subprocess.run(["git", "-C", str(package), "archive", "--format=tar", rev],
                             capture_output=True, stdin=subprocess.DEVNULL)
    if archive.returncode != 0:
        raise RuntimeError(f"git archive {rev} в {package}: {archive.stderr.decode(errors='replace')[:300]}")
    placed = []
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        for member in tar:
            packaged += [member.name] if member.isfile() else []
            target = to_project(member.name) if member.isfile() else None
            if target is None:
                continue
            path = dest / target
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(tar.extractfile(member).read())
            path.chmod(member.mode & 0o777)
            placed.append(target)
    # Судьи берут опись из git ls-files: у копии дерево — репозиторий, без индекса им «судить нечем».
    for command in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", "-C", str(dest), *command], check=True, capture_output=True,
                       stdin=subprocess.DEVNULL)
    return sorted(placed), packaged


# ───────────────────────── чужие судьи в дереве сборки ─────────────────────────

# Из check-registry берётся только сверка «механизм ↔ паспорт»: документ устройства (docs/)
# копии не едет, а журналы на диске — свойство машины, а не сборки.
REGISTRY_DRIVER = r"""
import importlib.util, sys
from pathlib import Path
root = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("registry", root / "scripts" / "check-registry.py")
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
records = m.прочитать_реестр(root)
claims = m.проверить(records + m.свои_паспорта(), m.механизмы_репозитория(root), root)
holes = [c for c in claims if c.endswith(m.ДЫРА)]
claims = [c for c in claims if not c.endswith(m.ДЫРА)]
if len(holes) > m.потолок(m.КЛЮЧ_ПОТОЛКА):
    claims += holes
print("\n".join(claims) or f"паспортов {len(records)}, расхождений нет")
sys.exit(1 if claims else 0)
"""

FOREIGN_JUDGES = {
    "a": [["scripts/check-event-writers.py", "--root", "{tree}"],
          ["scripts/check-event-writers.py", "--root", "{tree}", "--registry"]],
    "b": [["scripts/check-owner-senders.py"]],
    "c": [["scripts/check-own-text-probes.py"]],
    "d": [["-c", REGISTRY_DRIVER, "{tree}"]],
    "f": [["scripts/check-switches.py"]],
}


def run_foreign(kind: str, tree: Path) -> list[str]:
    findings = []
    for argv in FOREIGN_JUDGES[kind]:
        args = [a.replace("{tree}", str(tree)) for a in argv]
        name = "check-registry.py" if args[0] == "-c" else args[0]
        try:
            done = subprocess.run([sys.executable, *args], cwd=tree, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=JUDGE_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            findings.append(f"{name}: не дошёл за {JUDGE_TIMEOUT_SEC} с")
            continue
        if done.returncode != 0:
            tail = (done.stdout + done.stderr).strip().splitlines()[-8:]
            findings.append(f"{name} (код {done.returncode}): " + " | ".join(tail))
    return findings


# ───────────────────────── e: у пробы есть предмет ─────────────────────────

SH_SELF_DIR = r"\$\(dirname\s+\"?\$(?:0|\{BASH_SOURCE\[0\]\})\"?\)"
SH_ANCHOR = re.compile(r"^\s*(?:local\s+|readonly\s+)?([A-Za-z_]\w*)=\"?\$\((?:cd\s+\"?)?"
                       + SH_SELF_DIR + r"(/[\w./]*)?", re.M)


def _parents_of_file(node: ast.AST) -> int | None:
    """Path(__file__)[.resolve()][.parent…] → число .parent; иное выражение — None."""
    parents = 0
    while True:
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            parents, node = parents + 1, node.value
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in ("resolve", "absolute")):
            node = node.func.value
        else:
            break
    is_path = isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "Path"
    from_file = is_path and node.args and getattr(node.args[0], "id", "") == "__file__"
    return parents if from_file else None


def _py_subjects(text: str) -> list[str]:
    """Дерево разбора, а не текст: путь от __file__ внутри строки — код стенда, который проба
    пишет во временный каталог, а не её предмет."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    anchors = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            parents = _parents_of_file(node.value)
            if parents:
                anchors[node.targets[0].id] = parents
    found = []
    for node in ast.walk(tree):
        parts = []
        while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and isinstance(node.right, ast.Constant):
            parts.insert(0, str(node.right.value))
            node = node.left
        parents = anchors.get(node.id) if isinstance(node, ast.Name) else _parents_of_file(node)
        if parts and parents:
            found.append("/".join([".."] * (parents - 1) + parts))
    return found


def _sh_subjects(text: str) -> list[str]:
    found = []
    for var, suffix in set(SH_ANCHOR.findall(text)):
        found += [os.path.join(suffix.strip("/"), p) for p in re.findall(r"\$\{?" + var + r"\}?/([\w./-]+)", text)]
    return found + re.findall(SH_SELF_DIR + r"/([\w./-]+)", text)


def probe_subjects(rel: str, text: str) -> list[str]:
    """Пути от каталога пробы, которыми она идёт к своему предмету (__file__, dirname $0)."""
    found = _py_subjects(text) if rel.endswith(".py") else _sh_subjects(text)
    return [p for p in found if p.endswith(CODE_EXT)]


def judge_subjects(tree: Path, placed: list[str], packaged: list[str]) -> list[str]:
    """Пробу пишут под две раскладки (проект копии и пакет) и часто с запасным путём: предмет
    есть, если хоть один путь к файлу этого имени ведёт в сборку в любой из раскладок."""
    in_project, in_package = set(placed), set(packaged)
    to_package = _compare_module().место_в_пакете
    findings = []
    for rel in placed:
        if not (Path(rel).name.startswith("test_") and rel.endswith(CODE_EXT)):
            continue
        package_dir = os.path.dirname(to_package(rel) or rel)
        by_name: dict[str, list[tuple[str, str]]] = {}
        for subject in probe_subjects(rel, (tree / rel).read_text(encoding="utf-8", errors="replace")):
            by_name.setdefault(Path(subject).name, []).append(
                (_join(os.path.dirname(rel), subject), _join(package_dir, subject)))
        for name, ways in sorted(by_name.items()):
            if not any(p in in_project or k in in_package for p, k in ways):
                findings.append(f"{rel}: предмет {name} в сборку не попал (искали {ways[0][0]})")
    return findings


def _join(base: str, relative: str) -> str:
    return os.path.normpath(os.path.join(base, relative)).replace(os.sep, "/")


# ───────────────────────── g: носитель из CLAUDE.md ─────────────────────────

# Путь от корня проекта; «src/scripts/…» — путь чужого репозитория, не носитель харнеса.
CARRIER = re.compile(r"(?<![\w./-])((?:scripts|harness)/[\w./-]*[\w-]\.(?:py|sh|yaml|json))(?![\w/-])")


def judge_claude_md(tree: Path, placed: list[str], packaged: list[str]) -> list[str]:
    present = set(placed)
    findings = []
    for rel in placed:
        if Path(rel).name != "CLAUDE.md":
            continue
        text = (tree / rel).read_text(encoding="utf-8", errors="replace")
        findings += [f"{rel}: обещан носитель {carrier}, файла в сборке нет"
                     for carrier in sorted(set(CARRIER.findall(text))) if carrier not in present]
    return findings


JUDGES = {"e": judge_subjects, "g": judge_claude_md}


def judge(package: Path, rev: str, kinds: str, warn: str) -> int:
    with tempfile.TemporaryDirectory(prefix="promise-carriers-") as tmp:
        tree = Path(tmp) / "tree"
        try:
            placed, packaged = build_tree(package, rev, tree)
        except (RuntimeError, subprocess.CalledProcessError, tarfile.TarError) as refusal:
            print(f"[носители] дерево сборки не собрано: {refusal}")
            return 1
        if not placed:
            print(f"[носители] дерево сборки пусто: в пакете {package} на {rev} нет файлов с местом в проекте")
            return 1
        print(f"[носители] дерево сборки: {package} на {rev}, файлов {len(placed)}")
        red = 0
        for kind in kinds:
            findings = JUDGES[kind](tree, placed, packaged) if kind in JUDGES else run_foreign(kind, tree)
            mark = "зелёный" if not findings else ("ПРЕДУПРЕЖДЕНИЕ" if kind in warn else "КРАСНЫЙ")
            print(f"  вид {kind}: {mark}" + (f", находок {len(findings)}" if findings else ""))
            for line in findings:
                print(f"    {line}")
            red += bool(findings) and kind not in warn
    print("[носители] " + ("КРАСНЫЙ" if red else "зелёный"))
    return 1 if red else 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Обещание → носитель на дереве сборки пакета.")
    parser.add_argument("--пакет", dest="package", default=None)
    parser.add_argument("--срез", dest="rev", default="HEAD")
    parser.add_argument("--виды", dest="kinds", default=KINDS)
    parser.add_argument("--предупреждать", dest="warn", default="")
    args = parser.parse_args(argv)
    kinds, warn = args.kinds.replace(",", ""), args.warn.replace(",", "")
    unknown = set(kinds + warn) - set(KINDS)
    if unknown or not kinds:
        print(f"[носители] неизвестные виды: {''.join(sorted(unknown)) or 'пусто'}; есть {KINDS}")
        return 2
    package = Path(args.package) if args.package else katalog_paketa()
    return judge(package, args.rev, kinds, warn)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
