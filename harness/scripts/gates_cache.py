#!/usr/bin/env python3
"""Помощник кэша ворот: хеши входов механизмов, список последовательных проверок, сжатие кэша.

Зовёт его только scripts/lib/gates_check.sh (один раз за прогон на каждую из команд):

    gates_cache.py inputs --mechanisms <mechanisms.yaml> --root <корень>
        строки «<файл>\\t<хеш входов>» | «<файл>\\tNOINPUTS» | «<файл>\\tMISSING <шаблон>»
    gates_cache.py serial --file <gates-serial.yaml>
        строки «<проверка>\\t<группа>»
    gates_cache.py run-vars
        имена переменных хода (GATES_RUN_VARS): в ключ только проверкам, чей код их называет
    gates_cache.py compact <gates-cache.tsv>
        оставляет по последней строке на ключ не старше 14 суток
    gates_cache.py auto --root <корень>
        строки «<проверка>\\t<файл>\\tAUTO <хеш>» | «<проверка>\\t<файл>\\tNOAUTO <причина>»
    gates_cache.py durations --journal <gates-timing.jsonl>
        строки «<проверка>\\t<секунды>»: среднее трёх последних ходов в пуле (порядок запуска)

Вход механизма — путь или шаблон от корня проекта (`**` рекурсивно; абсолютный путь и
`$ПЕРЕМЕННАЯ` допустимы — пакет лежит вне проекта). Сам скрипт механизма входит всегда:
правка пробы сбрасывает её кэш. Шаблон без единого файла — MISSING: опечатка в шаблоне
иначе молча выбросила бы настоящий вход из ключа, и проба получила бы ложный зелёный.

Автовходы (`auto`, ключ GATES_AUTO_INPUTS) — для проверки без `входы:`. Хеш берёт: файл
проверки и вызываемые им (граф check-who-calls глубины не меньше выбора), файлы, чьё имя
стоит строковым литералом в этом коде, самотест test_<имя> и `входы_проб:`, плюс судью
(файлы ворот и ключа), версии инструментов, паспорт установки, вид пакета и проект по
PROJECT_DIR. Код, который обходит каталоги, зовёт git или строит путь из переменной,
читает не названные файлы — ему в хеш идёт всё дерево. Не кэшируются: «живое» из
gates-live.yaml (судит машину), проверка без файла, имя, объявленное дважды. Ложный
зелёный хуже медленного: где разбор не уверен, ключ шире или кэша нет.

Ключ общий для очереди, поезда и постоянного прогона: пути корня и пакета входят меткой
<ROOT>/<ПАКЕТ>, а не абсолютным путём (у каждого хода свой срез); v1 подмешивает судью и
окружение среза; тождество дерева — индекс (`ls-files -s`) и `diff --binary`.

    python3 scripts/gates_cache.py --selftest
"""
from __future__ import annotations

import fcntl
import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

import yaml

KEEP_DAYS = 14
SKIP_PARTS = ("__pycache__", ".harness")


def load_yaml(path: str):
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    with open(path, encoding="utf-8") as fh:
        return yaml.load(fh, Loader=loader)  # noqa: S506 — безопасный загрузчик выбран выше


def starter_dir() -> str:
    """Каталог пакета: $HARNESS_STARTER, иначе тот, что знает конфиг харнеса."""
    env = os.environ.get("HARNESS_STARTER")
    if env:
        return env
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    import config  # noqa: PLC0415 — нужен только шаблонам с этой переменной
    return str(config.katalog_paketa())


def expand(pattern: str, root: str) -> list[str]:
    if "HARNESS_STARTER" in pattern:
        os.environ["HARNESS_STARTER"] = starter_dir()
    pattern = os.path.expandvars(pattern)
    found = glob.glob(os.path.join(root, pattern), recursive=True)
    return sorted(p for p in found if os.path.isfile(p)
                  and not any(part in SKIP_PARTS for part in Path(p).parts)
                  and not p.endswith(".pyc"))


def expand_inputs(patterns, root: str) -> set[str]:
    """Пути от корня по списку входов (имена и шаблоны) — один разбор у выбора и у ключа кэша."""
    return {os.path.relpath(p, root) for pattern in patterns or () for p in expand(str(pattern), root)}


class Hasher:
    """Хеш содержимого файла считается раз за прогон: входы механизмов пересекаются."""

    def __init__(self) -> None:
        self.memo: dict[str, str] = {}

    def file(self, path: str) -> str:
        if path not in self.memo:
            try:
                self.memo[path] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
            except OSError:
                self.memo[path] = "unreadable"
        return self.memo[path]


def label(p: str, root: str) -> str:
    for base, mark in ((root, "<ROOT>"), (os.environ.get("HARNESS_STARTER", ""), "<ПАКЕТ>")):
        if base and (p + "/").startswith(base.rstrip("/") + "/"):
            return mark + p[len(base.rstrip("/")):]
    return p


RUN_VARS = "HARNESS_GATE_RANGE HARNESS_PIPELINE_DEV_MAP"


def run_vars() -> list[str]:
    """Переменные хода: GATES_RUN_VARS из harness.conf, нет ключа — вшитые. В ключ идут только
    тем проверкам, чей код их называет."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    from config import из_файла, путь_harness_conf  # noqa: PLC0415
    return (из_файла(путь_harness_conf()).get("GATES_RUN_VARS") or RUN_VARS).split()


def run_vars_read(text: str) -> str:
    return "".join(f"{v}={os.environ.get(v, '')}\n" for v in run_vars() if v in text)


def inputs_digest(files: list[str], hasher: Hasher, root: str = "") -> str:
    text = "".join(f"{label(p, root)}\0{hasher.file(p)}\n" for p in files)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def mechanism_line(mech: dict, root: str, hasher: Hasher) -> str:
    script = mech["файл"]
    patterns = mech.get("входы") or []
    if not patterns:
        return f"{script}\tNOINPUTS"
    files = {os.path.join(root, script)}
    for pattern in patterns:
        matched = expand(str(pattern), root)
        if not matched:
            return f"{script}\tMISSING {pattern}"
        files.update(matched)
    # Переменную хода может читать не сам скрипт, а его вход (вызываемый помощник).
    code = "".join(Path(p).read_text(encoding="utf-8", errors="replace") for p in sorted(files) if Path(p).is_file())
    return f"{script}\t{inputs_digest(sorted(files), hasher, root)}{run_vars_read(code)}"


def cmd_inputs(mechanisms: str, root: str) -> int:
    hasher = Hasher()
    env, reason = slice_digest(root, hasher)
    env = f"{judge_digest(root, hasher)}{env}"
    for mech in load_yaml(mechanisms)["механизмы"]:
        if mech.get("файл"):
            line = mechanism_line(mech, root, hasher)
            name, _, digest = line.partition("\t")
            if digest == "NOINPUTS" or digest.startswith("MISSING"):
                print(line)
            elif reason:
                print(f"{name}\tMISSING окружение среза: {reason}")
            else:
                print(f"{name}\t" + hashlib.sha256((digest + env).encode()).hexdigest())
    return 0


def cmd_serial(path: str) -> int:
    for group, body in (load_yaml(path).get("группы") or {}).items():
        for check in body.get("проверки") or []:
            print(f"{check}\t{group}")
    return 0


def compact_rows(rows: list[str], now: float) -> list[str]:
    """Последняя строка каждого ключа, не старше KEEP_DAYS. Порядок — по первому появлению."""
    last: dict[str, str] = {}
    for row in rows:
        parts = row.split("\t")
        if len(parts) >= 2 and parts[1].isdigit():
            last[parts[0]] = row
    limit = now - KEEP_DAYS * 86400
    return [r for r in last.values() if int(r.split("\t")[1]) >= limit]


def cmd_compact(path: str) -> int:
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = Path(path).read_text(encoding="utf-8").splitlines()
        kept = compact_rows(rows, time.time())
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".gates-cache-")
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write("".join(r + "\n" for r in kept))
        os.replace(tmp, path)
    return 0


# ── автовходы ────────────────────────────────────────────────────────────────

# Глубина графа ключа — не меньше глубины выбора (release-train.yaml): выбор, раскрывший
# файл глубже ключа, назвал бы проверку, а ключ отдал бы её прежний зелёный.
AUTO_DEPTH = 2
# Судья: ворота, обёртка, помощник ключа, разбор дерева и данные ворот — их правка меняет
# смысл любого вердикта.
JUDGE = ("scripts/gates.sh", "scripts/lib/gates_check.sh", "scripts/lib/events.sh", "scripts/lib/config.sh",
         "scripts/lib/stand_sweep.sh", "scripts/heavy-slot.sh", "scripts/gates_cache.py",
         "scripts/select-checks.py", "scripts/check-who-calls.py", "harness/config/gates-live.yaml",
         "harness/config/release-train.yaml", "harness/config/gates-serial.yaml",
         "harness/config/gates-harness-dev.yaml", "harness/config/mechanisms.yaml")
TOOLS = ("bash", "git", "shellcheck", "jq", "node")
# Код читает не названные литералом файлы: обходит каталог или зовёт git.
WIDE_READ = re.compile(r"\bgit\b|\brglob\b|\bglob\b|os\.walk|listdir|iterdir|scandir|\bfind\s|\*\*")
PLACEHOLDER = re.compile(r"[{$%*]")
EXTENSION = re.compile(r"\.\w{1,6}$")
LIVE = "harness/config/gates-live.yaml"
TRAIN = "harness/config/release-train.yaml"


def skipped(rel: str) -> bool:
    return rel.endswith(".pyc") or any(part in SKIP_PARTS for part in Path(rel).parts)


def git_out(path: str, *args: str) -> bytes | None:
    # Личный индекс помощника иначе менял бы состояние того же дерева.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE")}
    done = subprocess.run(["git", "-C", path, *args], capture_output=True, env=env)
    return done.stdout if done.returncode == 0 else None


def tree_identity(path: str, hasher: Hasher) -> str | None:
    """HEAD, правки и неотслеживаемые файлы дерева; не git — None (состояние не опознать)."""
    head = git_out(path, "ls-files", "-s", "-z")
    diff = git_out(path, "diff", "--binary")
    untracked = git_out(path, "ls-files", "-o", "--exclude-standard", "-z")
    if head is None or diff is None or untracked is None:
        return None
    digest = hashlib.sha256(head + b"\0" + diff + b"\0")
    for rel in sorted(p for p in untracked.decode("utf-8", "replace").split("\0") if p and not skipped(p)):
        digest.update(f"{rel}\0{hasher.file(os.path.join(path, rel))}\n".encode("utf-8"))
    return digest.hexdigest()


def tree_files(root: str) -> list[str]:
    listed = git_out(root, "-c", "core.quotepath=false", "ls-files", "-co", "--exclude-standard", "-z")
    if listed is not None:
        return [p for p in listed.decode("utf-8", "replace").split("\0") if p and not skipped(p)]
    found = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git" and d not in SKIP_PARTS]
        found += [os.path.relpath(os.path.join(folder, n), root) for n in names]
    return [p for p in found if not skipped(p)]


def place_identity(path: str, root: str, hasher: Hasher) -> str | None:
    """Каталог из среды: сам корень ворот — «<ROOT>» (срез по любому пути равен себе)."""
    if not path:
        return "unset"
    if os.path.realpath(path) == os.path.realpath(root):
        return "<ROOT>"
    if not os.path.exists(path):
        return "absent"
    return tree_identity(path, hasher)


def passport_files() -> list[str]:
    """Паспорт установки — тот же искатель, что у прочих питоновских скриптов (lib/config.py)."""
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    from config import путь_harness_conf, путь_install_conf  # noqa: PLC0415
    return [путь_install_conf(), путь_harness_conf()]


def tool_versions() -> list[str]:
    import yaml as _yaml  # noqa: PLC0415 — версия загрузчика данных, им судят проверки
    lines = [f"python {sys.version}", f"yaml {getattr(_yaml, '__version__', '?')}"]
    for tool in TOOLS:
        path = shutil.which(tool)
        if not path:
            lines.append(f"{tool} absent")
            continue
        done = subprocess.run([path, "--version"], capture_output=True, text=True)
        lines.append(f"{tool} {path} {(done.stdout or done.stderr).strip().splitlines()[:1]}")
    return lines


def judge_digest(root: str, hasher: Hasher) -> str:
    text = "".join(f"{rel}\0{hasher.file(os.path.join(root, rel))}\n" for rel in JUDGE)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slice_digest(root: str, hasher: Hasher) -> tuple[str | None, str]:
    """Окружение среза: инструменты, паспорт, вид пакета, проект. (хеш, "") | (None, причина)."""
    parts = tool_versions()
    parts += [f"passport {p} {hasher.file(p)}" for p in passport_files()]
    for label, path in (("пакет", starter_dir()), ("проект", os.environ.get("PROJECT_DIR", ""))):
        ident = place_identity(path, root, hasher)
        if ident is None:
            return None, f"{label} {path} не под git — его состояние не опознать"
        parts.append(f"{label} {ident}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest(), ""


def select_module():
    path = Path(__file__).resolve().parent / "select-checks.py"
    spec = importlib.util.spec_from_file_location("select_checks", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["select_checks"] = module
    spec.loader.exec_module(module)
    return module


class CodeIndex:
    """Текст кода без комментариев, его литералы-хвосты и признак «читает не названное»."""

    def __init__(self, root: Path, sc) -> None:
        self.root, self.sc, self.who = root, sc, sc.who_module()
        self.memo: dict[str, tuple[set, bool]] = {}

    def scan(self, rel: str) -> tuple[set, bool]:
        if rel not in self.memo:
            path = self.root / rel
            text = (self.who.без_слов(path.read_text(encoding="utf-8", errors="replace"), path.suffix)
                    if path.is_file() else "")
            self.memo[rel] = (self.sc.literal_tails(text), bool(WIDE_READ.search(text)) or self.dynamic(text))
        return self.memo[rel]

    def dynamic(self, text: str) -> bool:
        """Путь, чей последний сегмент собран из переменной: файл не назван литералом."""
        for match in self.sc.STRING_LITERAL.finditer(text):
            literal = match.group(1) if match.group(1) is not None else match.group(2)
            last = literal.rsplit("/", 1)[-1]
            if PLACEHOLDER.search(last) and ("/" in literal or EXTENSION.search(last)):
                return True
        return False


class Reads(NamedTuple):
    """Что читает проверка, по разбору её кода: closure — её код (она сама, вызываемые, их части), files — все
    названные файлы, unnamed — closure читает и не названное (обход каталога, git, путь из переменной)."""
    closure: list
    files: set
    unnamed: bool


def input_reader(root: Path, sc, own_files: set, hubs: frozenset = frozenset()):
    """Функция «файл проверки → Reads» по дереву root: один разбор у ключа кэша и у зачёта поезда.

    hubs — общие узлы, чей код не раскрывается: gates.sh называет все проверки, и назвавший его читал бы всё.
    Даёт их тот, кто правку самих узлов судит отдельно."""
    train = load_yaml(str(root / TRAIN)) if (root / TRAIN).is_file() else {}
    depth = max(AUTO_DEPTH, train.get("выбор_глубина_вызовов", sc.DEFAULT_CALL_DEPTH))
    probes = train.get("входы_проб") or {}
    graph = sc.call_graph(root, own_files, depth, set(hubs))
    index = CodeIndex(root, sc)
    by_base: dict[str, list] = {}
    for rel in tree_files(str(root)):
        by_base.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)

    def reads(own: str) -> Reads:
        closure = [own, *sorted(set(graph.get(own, ())) - hubs)]
        # Часть точки входа — её код: что часть называет литералом, то читает и проверка.
        closure += [p for f in closure for p in (str(q.relative_to(root)) for q in sc.demon_parts.parts_of(root, f))
                    if p not in closure]
        files = set(closure) | {s for s in sc.selftest_names(own) if (root / s).is_file()}
        files |= expand_inputs(probes.get(own), str(root))
        unnamed = False
        for rel in closure:
            tails, reads_unnamed = index.scan(rel)
            unnamed = unnamed or reads_unnamed
            for tail in tails:
                files |= {f for f in by_base.get(tail.rsplit("/", 1)[-1], ()) if f == tail or f.endswith("/" + tail)}
        # Проба называет точку входа демона, а исполняет и его части: их правка меняет ключ.
        files |= {str(p.relative_to(root)) for f in list(files) for p in sc.demon_parts.parts_of(root, f)}
        return Reads(closure, files, unnamed)

    return reads


def auto_lines(root: Path, sc, checks: list):
    """(имя, файл, вердикт) на каждую разобранную проверку gates.sh."""
    hasher = Hasher()
    names = [c.name for c in checks]
    try:
        live = sc.live_names(root, set(names))
    except LookupError as err:
        for check in checks:
            yield check.name, sc.check_file(check.words), f"NOAUTO {err}"
        return
    judge = judge_digest(str(root), hasher)
    slice_env, reason = slice_digest(str(root), hasher)
    reads = input_reader(root, sc, {sc.check_file(c.words) for c in checks} - {None})
    tree: list = []
    for check in checks:
        own = sc.check_file(check.words)
        if names.count(check.name) > 1:
            verdict = f"NOAUTO имя объявлено {names.count(check.name)} раза"
        elif check.name in live:
            verdict = f"NOAUTO судит машину ({LIVE})"
        elif own is None:
            verdict = "NOAUTO нет файла проверки в команде"
        elif not (root / own).is_file():
            verdict = f"NOAUTO файл проверки не найден: {own}"
        elif slice_env is None:
            verdict = f"NOAUTO {reason}"
        else:
            closure, files, wide = reads(own)
            if wide and not tree:
                tree.append(tree_identity(str(root), hasher))
            if wide and tree[0] is None:
                verdict = "NOAUTO обходит дерево, а дерево не под git"
            else:
                content = "".join(f"{rel}\0{hasher.file(f'{root}/{rel}')}\n" for rel in sorted(files))
                code = "".join((root / r).read_text(encoding="utf-8", errors="replace") for r in closure if (root / r).is_file())
                text = f"auto1\n{judge}\n{slice_env}\n{own}\n{content}\n{tree[0] if wide else '-'}\n{run_vars_read(code)}"
                verdict = "AUTO " + hashlib.sha256(text.encode("utf-8")).hexdigest()
        yield check.name, own, verdict


def cmd_auto(root: str) -> int:
    gates = Path(root, "scripts/gates.sh")
    if not gates.is_file():
        return 0
    sc = select_module()
    for name, own, verdict in auto_lines(Path(root), sc, sc.parse_checks(gates.read_text(encoding="utf-8"))):
        print(f"{name}\t{own or '-'}\t{verdict}")
    return 0


# Хвост журнала, а не весь: журнал секунд — десятки мегабайт, а порядку пула хватает
# последних прогонов (полный прогон — сотни строк, ~150 КБ).
DURATIONS_TAIL_BYTES = 4 * 1024 * 1024
DURATIONS_LAST = 3


def pool_seconds(lines) -> dict[str, list[float]]:
    """Проверка → секунды её ходов по порядку журнала; строки из кэша и соло — не ход в общем пуле."""
    seen: dict[str, list[float]] = {}
    for line in lines:
        if '"gate.check"' not in line:
            continue
        try:
            data = json.loads(line).get("data") or {}
            name, secs = data["name"], float(data["secs"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if data.get("cached") or data.get("solo"):
            continue
        seen.setdefault(name, []).append(secs)
    return seen


def durations(lines) -> dict[str, float]:
    """Секунды проверки — среднее последних ходов."""
    seen = pool_seconds(lines)
    return {name: sum(v[-DURATIONS_LAST:]) / len(v[-DURATIONS_LAST:]) for name, v in seen.items()}


def cmd_durations(journal: str) -> int:
    try:
        with open(journal, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - DURATIONS_TAIL_BYTES))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return 0
    for name, secs in durations(text.splitlines()).items():
        if "\t" not in name and "\n" not in name:
            print(f"{name}\t{secs:.3f}")
    return 0


def selftest() -> int:
    ok = True

    def case(name: str, cond: bool) -> None:
        nonlocal ok
        ok = ok and cond
        print(f"  {'ок' if cond else 'ПЛОХО'} · {name}")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "d").mkdir()
        (root / "d/a.txt").write_text("1", encoding="utf-8")
        (root / "s.sh").write_text("x", encoding="utf-8")
        hasher = Hasher()
        described = {"файл": "s.sh", "входы": ["d/*.txt"]}
        first = mechanism_line(described, str(root), hasher)
        (root / "d/a.txt").write_text("2", encoding="utf-8")
        second = mechanism_line(described, str(root), Hasher())
        case("правка входа меняет хеш", first != second and "\t" in first and "MISSING" not in first)
        case("нет входов — NOINPUTS", mechanism_line({"файл": "s.sh"}, str(root), hasher).endswith("NOINPUTS"))
        case("шаблон без файлов — MISSING",
             "MISSING nope/*" in mechanism_line({"файл": "s.sh", "входы": ["nope/*"]}, str(root), hasher))
        (root / "s.sh").write_text("y", encoding="utf-8")
        case("правка самого скрипта меняет хеш", mechanism_line(described, str(root), Hasher()) != second)
    now = 2_000_000_000.0
    rows = [f"k1\t{int(now) - 10}\tn\t0\ta", f"k1\t{int(now) - 5}\tn\t3\tb", f"k2\t{int(now) - 99 * 86400}\tn\t0\tc"]
    kept = compact_rows(rows, now)
    case("сжатие: последняя строка ключа, старое уходит", kept == [rows[1]])
    log = [json.dumps({"event": "gate.check", "data": {"name": "a", "secs": s, **extra}})
           for s, extra in ((1, {}), (2, {}), (3, {}), (4, {}), (900, {"solo": True}), (0, {"cached": True}))]
    case("секунды: среднее трёх последних ходов пула, соло и кэш не в счёт", durations(log) == {"a": 3.0})
    print("итог:", "зелёно" if ok else "КРАСНО")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if argv[:1] == ["--selftest"]:
        return selftest()
    if argv[:1] == ["inputs"] and len(argv) == 5 and argv[1] == "--mechanisms" and argv[3] == "--root":
        return cmd_inputs(argv[2], argv[4])
    if argv[:1] == ["serial"] and len(argv) == 3 and argv[1] == "--file":
        return cmd_serial(argv[2])
    if argv == ["run-vars"]:
        print("\n".join(run_vars()))
        return 0
    if argv[:1] == ["compact"] and len(argv) == 2:
        return cmd_compact(argv[1])
    if argv[:1] == ["durations"] and len(argv) == 3 and argv[1] == "--journal":
        return cmd_durations(argv[2])
    if argv[:1] == ["auto"] and len(argv) == 3 and argv[1] == "--root":
        return cmd_auto(argv[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
