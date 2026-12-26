#!/usr/bin/env python3
"""Писатель стоп-линии: каждая красная ночных ворот — своя карточка `master-red:`.

Итог прогона (журнал вердиктов, sha, признак «чисто») превращается в карточки
через `alert-task.py` — писатель сам карту не пишет. Позеленевшая проверка
гасит свой ключ, красная заводит его (повтор к открытой — строка журнала
тревог). Виновник — коммит из диапазона «последний зелёный итог..этот».
Массовое покраснение (переходов больше MASTER_RED_MAX) — одна карточка.

    stop-line.py --источник ночной --sha S --чисто true|false --журнал J
                 [--живой-журнал L]

Вывод — одна строка «стоп-линия: красных N, переходов T, заведено A,
повторов P, снято R, массовое M». Код 0; 1 — писатель тревог отказал;
2 — кривой вызов или немой разбор (нет ни одной строки вердикта).
История итогов — $LOG_DIR/стоп-линия.jsonl, по строке на итог.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from config import из_файла, конфиг, путь_harness_conf  # noqa: E402

JOURNAL_NAME = "стоп-линия.jsonl"
MASTER_RED_MAX_DEFAULT = 8
CEILING_KEY = "ALERT_TASKS_PER_WATCHER_MASTER_RED"
GREEN_MARKS = ("ок", "флейк")
# Вердикт — строка с отступом РОВНО в два пробела: вложенный вывод пробы с тем
# же словом глубже и вердиктом ворот не является.
VERDICT = re.compile(r"^  (ок|ПЛОХО|флейк|карантин) · (.+?)(?: \(код | — |$)")
# Имя проверки само бывает с « — » («тень моста — поезд пишет…»): разделитель хвоста
# вердикта его срезал, и карточка несла имя, которого `gates.sh --только` не знает.
# Поэтому объявленные имена gates.sh сверяются первыми, длинные раньше коротких.
DECLARED = re.compile(r'^\s*(?:[A-Z_]+=\S+\s+)*проверка\s+"([^"$`]+)"', re.M)
SUSPECTS_SHOWN = 5
SELECT_TIMEOUT_SEC = 600


def setting(name: str, default: str) -> str:
    return os.environ.get(name) or из_файла(путь_harness_conf()).get(name) or default


def key_of(name: str) -> str:
    """Ключ тревоги — ASCII: имя проверки русское и с пробелами в ключ не ляжет."""
    return "master-red:" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


def declared_names(project: Path) -> list:
    try:
        text = (project / "scripts" / "gates.sh").read_text(encoding="utf-8")
    except OSError:
        return []
    return sorted(set(DECLARED.findall(text)), key=len, reverse=True)


def parse_verdicts(text: str, names: list = ()) -> dict:
    """Одна функция разбора вердиктов; карантинные красные вычитаются из красных."""
    found = {"красные": [], "зелёные": [], "карантин": []}
    for line in text.splitlines():
        match = VERDICT.match(line)
        if not match:
            continue
        mark, name = match.groups()
        rest = line[match.start(2):]
        name = next((n for n in names if rest == n or rest.startswith((n + " — ", n + " (код "))),
                    name)
        group = ("зелёные" if mark in GREEN_MARKS
                 else "карантин" if mark == "карантин" else "красные")
        if name not in found[group]:
            found[group].append(name)
    found["красные"] = [n for n in found["красные"] if n not in found["карантин"]]
    return found


def judged_names(row: dict) -> set:
    return set(row.get("красные") or []) | set(row.get("зелёные") or [])


def history_of(name: str, rows: list) -> tuple:
    """(вердикт последнего судившего итога, итог последней зелёной, итог начала красноты)."""
    verdict, last_green, red_since = None, None, None
    for row in reversed(rows):
        if name not in judged_names(row):
            continue
        green = name in (row.get("зелёные") or [])
        if verdict is None:
            verdict = "зелёная" if green else "красная"
        if green:
            last_green = row
            break
        red_since = row
    return verdict, last_green, red_since


def mass_held_names(rows: list, open_keys: set) -> set:
    """Имена открытого массового: своих карточек они не получают и в следующие ночи."""
    held: set = set()
    for row in rows:
        mass = row.get("массовое")
        if mass and mass["ключ"] in open_keys:
            held |= set(mass["имена"])
    return held


class Writer:
    def __init__(self, source: str, sha: str, clean: bool) -> None:
        passport = конфиг()
        self.log = Path(passport["LOG_DIR"])
        self.project = Path(passport.get("PROJECT_DIR") or HERE.parent)
        self.source, self.sha, self.clean = source, sha, clean
        self.alert = os.environ.get("STOP_LINE_ALERT_TASK") or str(HERE / "alert-task.py")
        self.select = os.environ.get("STOP_LINE_SELECT") or str(HERE / "select-checks.py")
        self.max_red = int(setting("MASTER_RED_MAX", str(MASTER_RED_MAX_DEFAULT)))
        self.alert_timeout = int(os.environ.get("STOP_LINE_ALERT_TIMEOUT_SEC") or 300)
        self.selected: dict = {}        # sha → имена, выбранные его файлами: один выбор на коммит

    # ── история и тревоги ────────────────────────────────────────────────
    def read_rows(self) -> list:
        try:
            lines = (self.log / JOURNAL_NAME).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        rows = [json.loads(x) for x in lines if x.strip()]
        return [r for r in rows if r.get("источник") == self.source]

    def append_row(self, row: dict) -> None:
        with (self.log / JOURNAL_NAME).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def alert_env(self, reds: int) -> dict:
        env = dict(os.environ)
        if not os.environ.get(CEILING_KEY) and not из_файла(путь_harness_conf()).get(CEILING_KEY):
            env["ALERT_TASKS_PER_WATCHER_MASTER_RED"] = str(self.max_red + reds)
        return env

    def alert_call(self, args: list, env: dict) -> subprocess.CompletedProcess:
        # Зависший писатель тревог — отказ, а не падение: строка журнала пишется всё равно.
        try:
            return subprocess.run([sys.executable, self.alert, *args], env=env,
                                  capture_output=True, text=True, timeout=self.alert_timeout)
        except subprocess.TimeoutExpired as hung:
            return subprocess.CompletedProcess(hung.cmd, 124, "", f"таймаут {self.alert_timeout} с")

    def open_keys(self) -> set:
        done = self.alert_call(["--open"], dict(os.environ))
        return {line.split("\t")[0] for line in done.stdout.splitlines() if line.strip()}

    # ── виновник ─────────────────────────────────────────────────────────
    def git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(self.project), *args],
                              capture_output=True, text=True, timeout=120)

    def files_of(self, commit: str) -> list:
        shown = self.git("diff-tree", "-r", "-m", "--no-commit-id", "--name-only", commit).stdout
        return sorted(set(filter(None, shown.split("\n"))))

    def select_for(self, commits: list) -> None:
        """Заполняет selected: имена проверок, которые выбирают файлы коммита; None — выбор отказал.

        Зов один на все коммиты: выбор читает всё дерево (десятки секунд), и по зову на коммит
        диапазон судился часами, а новые срезы master ждали замка."""
        fresh = {c: self.files_of(c) for c in commits if c not in self.selected}
        self.selected.update({c: set() for c, files in fresh.items() if not files})
        asked = [c for c, files in fresh.items() if files]
        if not asked:
            return
        try:
            done = subprocess.run(
                [sys.executable, self.select, "--корень", str(self.project), "--всё", "--имена", "--наборы"],
                input=json.dumps([fresh[c] for c in asked], ensure_ascii=False),
                capture_output=True, text=True, timeout=SELECT_TIMEOUT_SEC)
            lines = done.stdout.removesuffix("\n").split("\n") if done.returncode == 0 else []
        except subprocess.TimeoutExpired:
            lines = []
        # Строк не столько, сколько наборов, — ответ не разложить по коммитам: отказ, а не догадка.
        answers = [set(filter(None, line.split("|"))) for line in lines] if len(lines) == len(asked) else [None] * len(asked)
        self.selected.update(zip(asked, answers))

    def dev_map_of(self, commit: str) -> str:
        shown = self.git("log", "-1", "--format=%(trailers:key=Dev-Map,valueonly)", commit)
        return shown.stdout.strip().replace("\n", ",")

    def culprit_text(self, name: str, base_sha: str) -> str:
        span = f"{base_sha[:8]}..{self.sha[:8]}"
        listed = self.git("rev-list", "--reverse", f"{base_sha}..{self.sha}")
        commits = listed.stdout.split() if listed.returncode == 0 else []
        if not commits:
            return f"виновник не найден выбором: {span}"
        if len(commits) == 1:
            return f"виновник {commits[0][:8]} ({self.dev_map_of(commits[0])})"
        self.select_for(commits)
        suspects = []
        for commit in commits:
            chosen = self.selected[commit]
            if chosen is None:
                return f"виновник не найден: выбор отказал на {commit[:8]}"
            dev_map = self.dev_map_of(commit) if name in chosen else ""
            if dev_map:
                suspects.append(f"{commit[:8]} ({dev_map})")
        if not suspects:
            return f"виновник не найден выбором: {span}"
        return "виновник среди: " + ", ".join(suspects[:SUSPECTS_SHOWN])

    def explain(self, name: str, rows: list, live: set) -> str:
        if name in live:
            return "судит машину, а не коммит — виновник не ищется"
        if not rows:
            return "до начала журнала"
        verdict, last_green, red_since = history_of(name, rows)
        if verdict == "красная":
            since = red_since or rows[-1]
            return f"красна с {since['sha'][:8]} ({str(since.get('ts'))[:10]}), переход не наблюдён"
        return blame(self, name, last_green or rows[-1])

    # ── действия ─────────────────────────────────────────────────────────
    def raise_key(self, key: str, title: str, text: str, env: dict) -> tuple:
        done = self.alert_call(["--key", key, "--title", title[:110], "--text", text], env)
        kind = done.stdout.split(" ")[0].strip()
        return done.returncode, kind, (done.stderr.strip() or done.stdout.strip())

    def mass_card(self, names: list, base_sha: str | None) -> tuple:
        span = f"{base_sha[:8]}..{self.sha[:8]}" if base_sha else self.sha[:8]
        text = (f"Массовое покраснение master на {self.sha[:8]}: {len(names)} проверок, "
                f"диапазон {span}, скорее всего одна причина. Красные: " + "; ".join(names))
        return f"master-red:mass-{self.sha[:8]}", f"Массовое покраснение master: {len(names)} проверок", text


def blame(writer: Writer, name: str, base_row: dict) -> str:
    """Виновник ищется только между двумя чистыми итогами: правка живого дерева — не коммит."""
    clean, previous_clean = writer.clean, bool(base_row.get("чисто"))
    if not (clean and previous_clean):
        return "виновник не ищется: дерево грязное"
    return writer.culprit_text(name, base_row["sha"])


def transitions_of(reds: list, rows: list, held: set) -> list:
    return [n for n in reds if n not in held and history_of(n, rows)[0] == "зелёная"]


def resolve_greens(writer: Writer, greens: list, reds: list, rows: list, open_keys: set) -> int:
    """Гасит первым делом: место под потолком освобождается до заведения."""
    count = 0
    for name in greens:
        if key_of(name) in open_keys:
            writer.alert_call(["--resolve", key_of(name)], dict(os.environ))
            count += 1
    for row in rows:
        mass = row.get("массовое")
        if mass and mass["ключ"] in open_keys and not set(mass["имена"]) & set(reds):
            writer.alert_call(["--resolve", mass["ключ"]], dict(os.environ))
            open_keys.discard(mass["ключ"])
            count += 1
    return count


def read_verdicts(path: str, names: list) -> dict:
    return parse_verdicts(Path(path).read_text(encoding="utf-8", errors="replace"), names)


def run(args: argparse.Namespace) -> int:
    writer = Writer(args.source, args.sha, args.clean == "true")
    names = declared_names(writer.project)
    main_verdicts = read_verdicts(args.journal, names)
    live = read_verdicts(args.live_journal, names) if args.live_journal else None
    if not (main_verdicts["красные"] or main_verdicts["зелёные"] or main_verdicts["карантин"]):
        print(f"стоп-линия: в {args.journal} нет ни одной строки вердикта — разбор немой",
              file=sys.stderr)
        return 2
    if live is not None and not (live["красные"] or live["зелёные"]):
        print(f"стоп-линия: в {args.live_journal} нет ни одной строки вердикта — разбор немой",
              file=sys.stderr)
        return 2
    live = live or {"красные": [], "зелёные": []}
    reds = main_verdicts["красные"] + [n for n in live["красные"] if n not in main_verdicts["красные"]]
    greens = main_verdicts["зелёные"] + live["зелёные"]
    live_names = set(live["красные"]) | set(live["зелёные"])
    rows, open_keys = writer.read_rows(), writer.open_keys()

    resolved = resolve_greens(writer, greens, reds, rows, open_keys)
    held = mass_held_names(rows, open_keys)
    # Первый прогон: переходов не видно, свежими считаются все красные коммита —
    # иначе десятки заводятся поштучно, по полторы минуты каждая.
    moved = (transitions_of(reds, rows, held) if rows
             else [n for n in reds if n not in held and n not in live_names])
    # Имя без истории перехода не даёт, но поток заводит так же: прогон, впервые судящий десяток
    # проб, — одна массовая карточка, а не десять своих.
    unseen = [n for n in reds if rows and n not in held and n not in live_names and history_of(n, rows)[0] is None]
    if len(moved) + len(unseen) > writer.max_red:
        moved = moved + unseen
    mass = None
    if len(moved) > writer.max_red:
        mass = {"ключ": f"master-red:mass-{args.sha[:8]}", "имена": moved}
    own = [n for n in reds if n not in held and not (mass and n in moved)]

    env = writer.alert_env(len(reds))
    born, repeated, failures = 0, 0, []
    if mass:
        key, title, text = writer.mass_card(moved, rows[-1]["sha"] if rows else None)
        code, kind, why = writer.raise_key(key, title, text, env)
        born += kind == "заведена"
        failures += [why] if code else []
    for name in own:
        text = f"Проверка «{name}» красна в ночных воротах: {writer.explain(name, rows, live_names)}."
        code, kind, why = writer.raise_key(key_of(name), f"Красна в master: {name}", text, env)
        born += kind == "заведена"
        repeated += kind in ("повтор", "беклог")
        failures += [why] if code else []

    writer.append_row({
        "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "источник": args.source, "sha": args.sha, "чисто": writer.clean,
        "красные": reds, "зелёные": greens, "карантин": main_verdicts["карантин"],
        "живые": sorted(live_names), "переходы": moved, "массовое": mass})
    print(f"стоп-линия: красных {len(reds)}, переходов {len(moved)}, заведено {born}, "
          f"повторов {repeated}, снято {resolved}, массовое {1 if mass else 0}")
    for why in failures:
        print(f"стоп-линия: писатель тревог отказал: {why}", file=sys.stderr)
    return 1 if failures else 0


def parse_args(argv: list) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--источник", dest="source", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--чисто", dest="clean", choices=("true", "false"), required=True)
    parser.add_argument("--журнал", dest="journal", required=True)
    parser.add_argument("--живой-журнал", dest="live_journal")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(run(parse_args(sys.argv[1:])))
