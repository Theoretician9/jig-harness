#!/usr/bin/env python3
"""Недельный полный прогон ворот: весь набор `gates.sh --всё`, без кэша и без выбора по изменённому.

Выбор по изменённому и кэш пропускают косяк, о котором не знают их данные; раз в неделю набор целиком
ловит его до копий. Заход раз в 10 минут (крон агента, root не нужен) решает сам: повод — прошло
EVERY_DAYS суток от начала прошлого прогона и нет ни поезда, ни пачки; пробам помощников не мешает: идёт одной дорожкой.

Прогон судит один срез (коммит проекта и пакета) и разложен на части. Живое (gates-live.yaml) и «здесь»
(runner.yaml) идут на этой машине, прочее — на втором сервере; его нет — всё здесь. Поезд, пачка, выпуск,
обновление или чужие ворота снимают идущую часть; сделанное записано, следующий заход берёт остаток.
Убитый заход и перезагрузка — то же самое. Здешняя часть уступает и пробе, ждущей места пула. Выключатель,
пауза и «Стоп» владельца (сутки) снимают прогон так же, и карточек при них нет.

Нет итога, итог из кэша, снятая пределом и не успевшая за неделю проверка — «не проверена»: прогон с ними не
полон и срок не гасит. Проверка пропустила себя или часть своего предмета (жёлтая, строки «НЕ ИЗМЕРЕНО») —
«не измерено»: прогон тоже не полон, но дошёл до конца, и срок гасит: повтор ничего бы не дал. Красные и непроверенные — одна карточка смене на прогон; просрочка — своя карточка. Владельцу не пишет.

    weekly-gates.py --ход [--сейчас] [--состояние <каталог> [--имена "<a>|<b>"]]
                              заход; --сейчас — не ждать недели (сервер ждём всё равно);
                              --имена — короткий набор, только со своим --состояние
    weekly-gates.py --показать   части и оценка длительности, ничего не запускает
    weekly-gates.py --итог       чем кончился прошлый прогон и сколько осталось идущему
"""
from __future__ import annotations

import argparse
import ctypes
import fcntl
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import events  # noqa: E402
import layout_lock  # noqa: E402
import owner_word  # noqa: E402
import pause as owner_pause  # noqa: E402
import queue_lock  # noqa: E402
import server_turn  # noqa: E402
import train_consent  # noqa: E402
import train_journal  # noqa: E402
from roots import project_root  # noqa: E402

SRC, NAME = "scripts/weekly-gates.py", "weekly-gates"
ROOT = Path(os.environ.get("WEEKLY_GATES_ROOT") or project_root(HERE.parent))
CLIENT = Path(os.environ.get("WEEKLY_GATES_CLIENT") or HERE / "remote-run.py")
ALERT = Path(os.environ.get("WEEKLY_GATES_ALERT") or HERE / "alert-task.py")
POLL_SEC = float(os.environ.get("WEEKLY_GATES_POLL_SEC") or 15)
# Снятая часть теряет сделанное внутри неё, поэтому часть короткая; короче — дороже подъём коробки.
PART_SEC = float(os.environ.get("WEEKLY_GATES_PART_SEC") or 900)
DAY = 86400
EVERY_DAYS, GRACE_DAYS = 7, 2
GREEN, RED, UNCHECKED, UNMEASURED, OFF = "зелёная", "красная", "не проверена", "не измерено", "не идёт"
LIVE, SLICE, REMOTE = "здесь, живое дерево", "здесь, срез", "второй сервер"
JOBS = 1  # одной дорожкой: рядом идут пробы помощников
TRIES, PAUSE_SEC = 2, 600
RUN_ID = "%Y%m%d-%H%M%S"
WAITER_SEC = 5  # билет моложе берёт свободное место и без нас
# Самая долгая проверка сама держит предел 4 ч: потолок части — выше него.
CEILING_MIN_SEC, CEILING_MAX_SEC = 1800, 18000
STOP_SEC = 90
UNKNOWN_SEC, SPEED_FALLBACK = 60, 0.3
SHARD = re.compile(r" \d+/\d+$")
NAMES_CHARS = 300  # summary карточки — до 500 знаков вместе с остальными словами
RUNS_KEPT = 4
RUNNER_AWAY = 10
OVERDUE = f"{NAME}:overdue"
PART_MARK = "WEEKLY_GATES_PART"  # среда части: по ней видны её процессы, ушедшие в свои группы
DOCKER_GROUP = "docker-установка"  # gates-serial.yaml: настоящий контейнер, в коробке сокета docker нет
# Перечень даёт сам gates.sh среза: обёртка проверки заменена печатью имени, поэтому циклы, шарды и
# ключи раскрыты им же, а не вторым разбором его текста.
LISTING = r'''
gates_join_or_lead() { :; }
gates_wait_all() { exit 0; }
gates_skip_by_key() { printf 'ключ\t%s\t%s\n' "$1" "$1" >> "$WEEKLY_LIST"; }
_gates_check_one() {
    _gates_base "$1"
    if [ -z "${WEEKLY_DEV:-}" ]; then
        GATES_DEV_FILE="$ROOT/harness/config/gates-harness-dev.yaml"; _gates_load_dev_only; WEEKLY_DEV=1
    fi
    local kind=идёт
    [ -n "${GATES_DEV_ONLY[$GATES_BASE]+x}" ] && [ "${HARNESS_DEV_GATES:-0}" != 1 ] && kind=разработка
    printf '%s\t%s\t%s\n' "$kind" "$1" "$GATES_BASE" >> "$WEEKLY_LIST"
}
'''


class Refused(Exception):
    """Прогон не начат: причина — словами в журнал, код 2."""


class Check(NamedTuple):
    name: str
    base: str
    runs: bool


def log_line(text: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}", flush=True)


def output(*argv, **options) -> str:
    done = subprocess.run([str(a) for a in argv], capture_output=True, text=True, stdin=subprocess.DEVNULL, **options)
    if done.returncode:
        raise Refused(f"{' '.join(map(str, argv))[:160]}: код {done.returncode}: {done.stderr.strip()[-300:]}")
    return done.stdout.strip()


def clean_env(**extra: str) -> dict:
    """Без чужого прогона: ворота вызывающего, его выборка и место пула сюда не наследуются."""
    foreign = ("GIT_", "GATES_", "HARNESS_GATE", "HARNESS_RELEASE_PID", "HEAVY_SLOT_HELD")
    return {**{k: v for k, v in os.environ.items() if not k.startswith(foreign)}, **extra}


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


# ---- запреты и память ----

def forbidden(names: str) -> str:
    """Выключатель и слово владельца: сильнее любого повода. Короткому набору --имена ключ недельного не нужен."""
    if not names and subprocess.run(["bash", str(HERE / "run-background.sh"), "--разрешён", NAME],
                                    stdin=subprocess.DEVNULL, capture_output=True).returncode:
        return "выключен"
    if owner_pause.состояние()[0] != "нет":  # битый файл — тоже пауза: на непрочитанном стопе не работаем
        return "пауза владельца"
    logs = Path(config.log_dir())
    if not (logs / owner_word.ЖУРНАЛ_ВХОДЯЩИХ).exists():
        return ""
    carrier = owner_word.Носитель(папка=logs, uid=None, паспорт={}, граница=logs, окно_мин=0, срок_кнопки_мин=None)
    try:
        return "«Стоп» владельца" if train_consent.stopped(time.time() - DAY, time.time(), carrier) else ""
    except owner_word.НетНосителя as why:
        return str(why)


def beat(names: str) -> None:
    if not names:
        Path(config.heartbeat_dir(), NAME).touch()


def load_state(path: Path, runs: Path) -> dict:
    """Память прогона. Повреждённая откладывается рядом, а срок идёт от последнего начатого прогона: его миг — имя
    каталога. Миг из будущего (часы вернули назад) — нынешний: иначе следующего прогона не было бы вовсе."""
    now = time.time()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        broken = not isinstance(state, dict)
    except FileNotFoundError:
        return {"since": now}
    except ValueError:
        broken = True
    if broken:
        path.replace(path.with_suffix(".broken"))
        begun = max((datetime.strptime(run.name, RUN_ID).timestamp() for run in runs.glob("*")), default=None)
        log_line(f"память прогона повреждена, отложена в {path.with_suffix('.broken')}")
        state = {"since": begun, "started": begun} if begun else {"since": now}
    for row in (state, state.get("last") or {}, state.get("run") or {}):
        row.update({key: min(row[key], now) for key in ("since", "good", "started") if row.get(key)})
    for part in (state.get("run") or {}).get("parts", []):
        part["not_before"] = min(part["not_before"], now + PAUSE_SEC)
    return state


# ---- срез и перечень ----

def slice_pair(root: Path) -> tuple[str, str]:
    """(коммит проекта, коммит пакета или ""): пара очереди слияния, без её метки — под её замком."""
    package = config.katalog_paketa()
    if not (package / ".git").exists():
        return output("git", "-C", root, "rev-parse", "HEAD"), ""
    pair = train_journal.queue_pair(root, package)
    if pair:
        return pair
    lock = queue_lock.try_take(config.log_dir())
    if lock is None:
        raise Refused("замок очереди слияния занят — пара проекта и пакета не прочитана")
    with lock:
        return output("git", "-C", root, "rev-parse", "HEAD"), output("git", "-C", package, "rev-parse", "HEAD")


def make_tree(root: Path, sha: str, where: Path) -> None:
    store = output("git", "-C", root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    output("git", "clone", "-q", "--shared", "--no-checkout", store, where)
    output("git", "-C", where, "checkout", "-q", "--detach", sha)


def list_checks(tree: Path) -> list[Check]:
    """Проверки в порядке gates.sh; имя, объявленное дважды, стоит дважды."""
    wrapper, listing = tree / "scripts/lib/gates_check.sh", tree.parent / "перечень.tsv"
    listing.unlink(missing_ok=True)
    original = wrapper.read_text(encoding="utf-8")
    wrapper.write_text(original + LISTING, encoding="utf-8")
    try:
        output("bash", "scripts/gates.sh", "--всё", cwd=tree,
               env=clean_env(HEAVY_SLOT_HELD="1", WEEKLY_LIST=str(listing),
                             GATES_STAND_PREFIX=str(tree.parent / "нет-стендов-")))
    finally:
        wrapper.write_text(original, encoding="utf-8")
    rows = [line.split("\t") for line in listing.read_text(encoding="utf-8").splitlines()] if listing.exists() else []
    if not rows:
        raise Refused("перечень проверок пуст")
    return [Check(name, base, kind == "идёт") for kind, name, base in rows]


# ---- оценка и части ----

def history(path: Path) -> dict:
    """Имя → секунды прогонов без кэша, по порядку; красные и снятые пределом тоже держат часть."""
    seen = defaultdict(list)
    if path.is_file():
        with open(path, encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if '"gate.check"' not in line or '"cached"' in line:
                    continue
                try:
                    data = json.loads(line)["data"]
                    seen[data["name"]].append(float(data["secs"]))
                except (ValueError, KeyError, TypeError):
                    continue
    return seen


def estimates(names: list, logs: Path) -> tuple[dict, dict]:
    """Секунды на втором сервере и здесь: медиана пяти последних. Чего там не гоняли — здешние на отношение машин."""
    far, near = ({name: statistics.median(rows[-5:]) for name, rows in history(path).items()}
                 for path in (logs / "runner/gates-timing.jsonl", logs / "gates-timing.jsonl"))
    both = [far[n] / near[n] for n in names if n in far and near.get(n, 0) > 5]
    speed = statistics.median(both) if both else SPEED_FALLBACK
    def unknown(name: str) -> float:
        return PART_SEC if SHARD.search(name) else UNKNOWN_SEC  # делят только долгое
    remote = {n: far.get(n, near[n] * speed if n in near else unknown(n)) for n in names}
    local = {n: near.get(n, far[n] / speed if n in far else unknown(n)) for n in names}
    return remote, local


def pack(chunks: list, seconds: dict) -> list:
    """Куски — в части около PART_SEC, поровну; части с самыми долгими проверками — последними."""
    def cost(names) -> float:
        return sum(seconds[n] for n in names)
    bins = [[] for _ in range(max(1, math.ceil(sum(map(cost, chunks)) / PART_SEC)))]
    for chunk in sorted(chunks, key=cost, reverse=True):
        min(bins, key=cost).extend(chunk)
    return sorted((names for names in bins if names), key=lambda names: max(seconds[n] for n in names))


def plan(tree: Path, checks: list, logs: Path, remote: bool) -> list:
    data = tree / "harness/config"
    live = {row["проверка"] for row in read_yaml(data / "gates-live.yaml").get("живое") or []}
    groups = read_yaml(data / "gates-serial.yaml").get("группы") or {}
    group = {name: title for title, row in groups.items() for name in row["проверки"]}
    here = set(read_yaml(data / "runner.yaml").get("здесь") or []) | {n for n, g in group.items() if g == DOCKER_GROUP}
    base = {c.name: c.base for c in checks if c.runs}
    far, near = estimates(list(base), logs)
    chosen = {LIVE: [], SLICE: [], REMOTE: []}
    for name, own in base.items():
        chosen[LIVE if own in live else REMOTE if remote and own not in here else SLICE].append(name)
    parts = []
    for where, names in chosen.items():
        if not names:
            continue
        # Группа последовательных — одним куском: её замок держится только внутри одного прогона ворот.
        chunks = defaultdict(list)
        for name in names:
            chunks[group.get(base[name], name)].append(name)
        seconds = far if where == REMOTE else near
        for part in pack(list(chunks.values()), seconds):
            wall = sum(seconds[n] for n in part)
            parts.append({"id": len(parts) + 1, "where": where, "names": part, "seconds": round(wall),
                          "tries": 0, "not_before": 0})
    return parts


# ---- вердикты части ----

HELD = "под карантином"
LINES = (("  ок · ", " — ", GREEN), ("  жёлтый · ", " (обкатка", UNMEASURED), ("  флейк · ", " — красная", GREEN),
         ("  ПЛОХО · ", " (код ", RED), ("  ПЛОХО · ", " — гейт", RED), ("  карантин · ", " — красный", HELD))
KILLED = (124, 137)
DEFERRED = ("  красная в общем прогоне · ", " (код ")
GAP = re.compile(r"\s+НЕ ИЗМЕРЕНО\t([^\t]+)\t(.*)")  # печатает check-host-independence.py


def read_log(text: str, expected: Counter) -> dict:
    """Вердикты журнала ворот: имя → [исход, причина]. Имя берётся из перечня: внутри имён бывает « — »."""
    seen, gaps, notes, current = defaultdict(list), defaultdict(dict), {}, None
    for line in text.splitlines():
        if line.startswith("       ") and current:  # вывод проверки, чья строка вердикта выше
            gap = GAP.match(line)
            if gap:
                gaps[current][gap[1]] = gap[2]
            notes.setdefault(current, line.strip())
            continue
        current = None
        for prefix, end, kind in (*LINES, (*DEFERRED, None)):
            rest = line[len(prefix):] if line.startswith(prefix) else ""
            name = max((n for n in expected if rest.startswith(n + end)), key=len, default=None)
            if name:
                current = name
                if kind is None:
                    break
                code = re.match(r" \(код (\d+)\)", rest[len(name):])
                seen[name].append((kind, int(code[1]) if code else None))
                break
    found = {}
    for name, marks in seen.items():
        codes = [code for kind, code in marks if kind == RED]
        if codes and all(code in KILLED for code in codes):
            found[name] = [UNCHECKED, f"снята пределом времени (код {codes[0]})"]
        elif codes:
            found[name] = [RED, f"код {codes[0]}" + (f", {HELD}" if any(kind == HELD for kind, _ in marks) else "")]
        elif sum(kind in (GREEN, UNMEASURED) for kind, _ in marks) >= expected[name]:
            skipped = any(kind == UNMEASURED for kind, _ in marks) and not gaps[name]
            found[name] = [UNMEASURED, notes.get(name, "жёлтая без слов")[:200]] if skipped else [GREEN, ""]
        if found.get(name, [UNCHECKED])[0] != UNCHECKED:
            found.update({f"{what} — в «{SHARD.sub('', name)}»": [UNMEASURED, why] for what, why in gaps[name].items()})
    return found


def cached_names(path: Path) -> set:
    """Имена, чей итог взят из кэша: недельный прогон и есть сверка кэша, такой итог не считается."""
    names = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else ():
        try:
            data = json.loads(line)["data"]
        except (ValueError, KeyError):
            continue
        if data.get("cached"):
            names.add(data.get("name"))
    return names


# ---- прогон ----

class Weekly:
    def __init__(self, state_dir: Path, names: str = "", ignore_week: bool = False):
        self.dir, self.names, self.ignore_week = state_dir, names, ignore_week
        self.logs = Path(config.log_dir())
        self.file, self.tree = state_dir / "state.json", state_dir / "срез"
        self.state = load_state(self.file, state_dir / "прогоны")
        spec = importlib.util.spec_from_file_location("weekly_gates_client", CLIENT)
        self.client = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.client
        spec.loader.exec_module(self.client)
        self.door = self.client.door()

    def save(self) -> None:
        draft = self.file.with_suffix(".new")
        draft.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        draft.replace(self.file)

    # -- кому уступаем --

    def held(self, lock: Path) -> bool:
        return lock.exists() and bool(layout_lock.holder_pids(
            Path("/proc/locks").read_text(encoding="utf-8"), layout_lock.lock_key(str(lock))))

    def remote_gates(self) -> int:
        """Чужие ворота этой машины на втором сервере. Пробы не в счёт: идём рядом с ними; своё идёт «фоном»."""
        try:
            return self.client.running_jobs(self.door)[1] if self.door else 0
        except FileNotFoundError:
            return 0  # каталога заданий ещё нет: ничего не отправляли

    def probe_waits(self, own: int = 0) -> bool:
        """Ждёт ли здешнего места пула кто-то, кроме own: место, занятое частью, нужно ему."""
        for ticket in (self.logs / "heavy-slots/queue").glob("[0-9]*"):
            try:
                if ticket.name.split(".")[1] == str(own) or time.time() - ticket.stat().st_mtime < WAITER_SEC:
                    continue
                with open(ticket) as held:
                    fcntl.flock(held, fcntl.LOCK_SH | fcntl.LOCK_NB)  # взялся — ждущий мёртв
            except BlockingIOError:
                return True
            except FileNotFoundError:
                continue  # дождался, пока считали
        return False

    def busy(self) -> str:
        if why := forbidden(self.names):
            return why
        if server_turn.holders(self.logs, server_turn.TRAIN):
            return "едет поезд"
        if server_turn.holders(self.logs, server_turn.PACK):
            return "идёт пачка очереди слияния"
        if self.held(self.logs / "locks/update.lock"):
            return "ставится обновление"
        mark = subprocess.run(["bash", "-c", '. "$1"; release_mark_owner', "_", str(HERE / "lib/release_mark.sh")],
                              env={**os.environ, "LOG_DIR": str(self.logs)}, capture_output=True)
        if mark.returncode == 0:
            return "идёт выпуск"
        return "на втором сервере чужие ворота" if self.remote_gates() else ""

    # -- начало и конец прогона --

    def due(self) -> bool:
        started = (self.state.get("last") or self.state).get("started")
        return self.ignore_week or not started or time.time() - started >= EVERY_DAYS * DAY

    def open_run(self) -> None:
        sha, package = slice_pair(ROOT)
        self.renew_tree(sha)
        checks = list_checks(self.tree)
        if self.names:
            wanted = self.names.split("|")
            unknown = [n for n in wanted if not any(n in (c.name, c.base) for c in checks)]
            if unknown:
                raise Refused(f"нет в воротах: {', '.join(unknown)}")
            checks = [c for c in checks if c.name in wanted or c.base in wanted]
        parts = plan(self.tree, checks, self.logs, remote=bool(self.door))
        expected = Counter(c.name for c in checks if c.runs)
        run = self.state["run"] = {
            "id": f"{datetime.now():{RUN_ID}}", "started": time.time(), "sha": sha, "package": package,
            "expected": expected, "parts": parts, "yields": 0,
            "results": {c.name: [OFF, "выключена ключом установки"] for c in checks if not c.runs}}
        self.save()
        log_line(f"прогон {run['id']} начат: срез {sha[:12]}, проверок {len(expected)}, частей {len(parts)}, "
            f"оценка {sum(p['seconds'] for p in parts) / 3600:.1f} ч")

    def renew_tree(self, sha: str) -> None:
        draft = self.tree.with_name("срез.новый")  # убитый посреди укладки не оставит половину среза под его именем
        for old in (draft, self.tree):
            if old.exists():
                shutil.rmtree(old)
        make_tree(ROOT, sha, draft)
        draft.rename(self.tree)

    def close(self) -> None:
        run = self.state.pop("run")
        results = run["results"]
        picked = {status: sorted(n for n, (s, _) in results.items() if s == status) for status in (GREEN, RED, UNCHECKED, UNMEASURED)}
        fresh = [n for n in picked[RED] if HELD not in results[n][1]]
        unjudged, unmeasured = picked[UNCHECKED], picked[UNMEASURED]
        complete = not unjudged and not unmeasured
        summary = self.dir / "прогоны" / run["id"] / "итог.tsv"
        summary.parent.mkdir(parents=True, exist_ok=True)
        order = (RED, UNCHECKED, UNMEASURED, GREEN, OFF)
        rows = sorted((order.index(status), name, status, why) for name, (status, why) in results.items())
        summary.write_text("".join(f"{status}\t{name}\t{why}\n" for _, name, status, why in rows), encoding="utf-8")
        cards = (self.state.get("last") or {}).get("cards", [])
        if not unjudged:  # дошедший до конца прогон судил и прежние красные: их карточки сменяет своя
            self.state["good"] = run["started"]
            for key in [*cards, *([OVERDUE] if self.state.pop("overdue", False) else [])]:
                self.alert("--resolve", key)
            cards = []
        if fresh or not complete:
            cards = [*cards, f"{NAME}:{run['id']}"]
            room = NAMES_CHARS // sum(map(bool, (fresh, unjudged, unmeasured)))
            self.alert("--key", cards[-1], "--watcher", NAME,
                       "--title", f"Недельный прогон: красных {len(fresh)}, не проверено {len(unjudged)}, "
                                  f"не измерено {len(unmeasured)}",
                       "--text", f"Красные: {listed(fresh, room)}. Не проверены: {listed(unjudged, room)}. "
                                 f"Не измерено: {listed(unmeasured, room)}. "
                                 f"Срез {run['sha'][:12]}, итог: {summary}")
        self.state["last"] = {
            "id": run["id"], "started": run["started"], "ended": time.time(), "sha": run["sha"],
            "complete": complete, "green": len(picked[GREEN]), "reds": picked[RED], "unjudged": unjudged,
            "unmeasured": unmeasured,
            "summary": str(summary), "cards": cards}
        self.save()
        log_line(f"прогон {run['id']} {'полон' if complete else 'НЕ полон'}: зелёных {len(picked[GREEN])}, "
            f"красных {len(picked[RED])} (под карантином {len(picked[RED]) - len(fresh)}), "
            f"не проверено {len(unjudged)}, не измерено {len(unmeasured)}, уступал {run['yields']} раз; {summary}")
        shutil.rmtree(self.tree, ignore_errors=True)
        for old in sorted((self.dir / "прогоны").iterdir())[:-RUNS_KEPT]:
            shutil.rmtree(old, ignore_errors=True)

    # -- карточки смене --

    def alert(self, *argv: str) -> None:
        """Весть ложится в состояние и ждёт писателя: его отказ или обрыв захода её не теряет."""
        self.state.setdefault("alerts", []).append(list(argv))

    def deliver(self) -> None:
        waiting = self.state.get("alerts") or []
        while waiting:
            done = subprocess.run([sys.executable, str(ALERT), *waiting[0]], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True)
            if done.returncode:
                log_line(f"карточка не записана (код {done.returncode}), повторю: {' '.join(waiting[0][:2])}")
                return
            waiting.pop(0)
            self.save()

    def judge_overdue(self) -> None:
        days = (time.time() - (self.state.get("good") or self.state["since"])) / DAY
        if self.names or self.state.get("overdue") or days <= EVERY_DAYS + GRACE_DAYS:
            return
        run = self.state.get("run")
        left = sorted(n for p in run["parts"] for n in p["names"]) if run else []
        self.state["overdue"] = True
        self.alert("--key", OVERDUE, "--watcher", NAME, "--title", "Недельный полный прогон ворот просрочен",
                   "--text", f"Полного прогона нет {days:.0f} сут при сроке {EVERY_DAYS}. "
                             + (f"Идущий уступал {run['yields']} раз, осталось: {listed(left)}." if run
                                else "Сейчас прогон не идёт: заняты поездом и пачками или прошлый кончился без полного итога.")
                             + " Журнал: weekly-gates.log")

    # -- части --

    def command(self, part: dict, out: Path, ceiling: int) -> tuple[list, dict, Path]:
        run, names = self.state["run"], "|".join(part["names"])
        if part["where"] == REMOTE:
            stages = [{"имя": "выбор", "имена": part["names"], "потолок_с": ceiling}]
            argv = [sys.executable, "-I", CLIENT, "ворота", "--фоном", "--основа", run["sha"], "--предмет", run["sha"],
                    "--база", run["sha"], "--ступени", json.dumps(stages, ensure_ascii=False), "--итог-в", out]
            # Ожидание клиента — за потолком ступени: иначе он завёл бы тревогу превышения раньше предела.
            return [*argv, *(["--пакет", run["package"]] if run["package"] else [])], \
                clean_env(HARNESS_GATES_JOBS=str(JOBS), HARNESS_RUNNER_WAIT_SEC=str(ceiling + 3600)), ROOT
        # Свой каталог присоединения: общий отдал бы итог чужого прогона того же дерева.
        env = clean_env(GATES_NO_CACHE="1", GATES_JOBS=str(JOBS), HARNESS_GATES_JOBS=str(JOBS), GATES_JOIN_DIR=str(out),
                        HEAVY_SLOT_MAX_MIN=str(ceiling // 60 + 1))
        # Предел — внутри места пула: очередь за местом его не съедает.
        limited = ["nice", "-n", "19", "bash", HERE / "heavy-slot.sh", "--", "timeout", "-k", "60", ceiling, "bash"]
        if part["where"] == SLICE and run["package"]:
            return [*limited, self.tree / "scripts/judge-slice.sh", "--дерево", self.tree, "--пакет-sha", run["package"],
                    "--журнал", out / "вывод-выбор.log", "--имена", names, "--всё"], \
                {**env, "JUDGE_PACKAGE_REPO": str(config.katalog_paketa())}, self.tree
        where = ROOT if part["where"] == LIVE else self.tree
        return [*limited, where / "scripts/gates.sh", "--только", names, "--всё"], env, where

    def run_part(self, part: dict) -> bool:
        """Прогнать часть; False — уступили, заход кончен."""
        run = self.state["run"]
        if part["where"] == SLICE and not self.tree.exists():
            self.renew_tree(run["sha"])
        base = self.dir / "прогоны" / run["id"]
        out = base / f"{part['id']}-{len(list(base.glob(str(part['id']) + '-*'))) + 1}"
        out.mkdir(parents=True)
        ceiling = int(min(CEILING_MAX_SEC, max(CEILING_MIN_SEC, 3 * part["seconds"] + 600)))
        argv, env, cwd = self.command(part, out, ceiling)
        live_sha = output("git", "-C", ROOT, "rev-parse", "HEAD") if part["where"] == LIVE else ""
        log_line(f"часть {part['id']} ({part['where']}): проверок {len(part['names'])}, оценка {part['seconds'] / 60:.0f} мин")
        with open(out / "запуск.log", "wb") as sink:
            process = subprocess.Popen([str(a) for a in argv], cwd=cwd, env={**env, PART_MARK: str(out)}, stdin=subprocess.DEVNULL, stdout=sink,
                                       stderr=subprocess.STDOUT, start_new_session=True, preexec_fn=die_with_parent)
        why = ""
        while not why:
            try:
                process.wait(POLL_SEC)
                break
            except subprocess.TimeoutExpired:
                beat(self.names)
                why = self.busy()
                if not why and part["where"] != REMOTE and self.probe_waits(process.pid):
                    why = "проба ждёт здешнего места"
        if why:
            stop(process)
        sweep(self.dir)
        self.record(part, out, process.returncode, why, live_sha)
        if why:
            log_line(f"часть {part['id']} снята: {why}; осталось проверок {sum(len(p['names']) for p in run['parts'])}")
        return not why

    def record(self, part: dict, out: Path, code: int, interrupted: str, live_sha: str) -> None:
        run = self.state["run"]
        log = out / "вывод-выбор.log"
        log = log if log.is_file() else out / "запуск.log"
        found = read_log(log.read_text(encoding="utf-8", errors="replace"),
                         Counter({n: run["expected"][n] for n in part["names"]}))
        for name in cached_names(out / "gates-timing.jsonl") & found.keys():
            found[name] = [UNCHECKED, "итог из кэша"]
        judged = {n: row for n, row in found.items() if row[0] != UNCHECKED}
        if live_sha:  # живое судит дерево в миг части, а не срез прогона
            judged = {n: [status, f"{why}; живое дерево {live_sha[:12]}".lstrip("; ")] for n, (status, why) in judged.items()}
        run["results"].update(judged)
        left = [n for n in part["names"] if n not in judged]
        away = code == RUNNER_AWAY and part["where"] == REMOTE
        if interrupted:
            run["yields"] += 1
        elif left:
            part["tries"] += not away
            part["not_before"] = time.time() + PAUSE_SEC
            log_line(f"часть {part['id']}: " + ("второй сервер недоступен" if away else
                                            f"код {code}, без итога {len(left)}: {listed(left)}"))
            if part["tries"] >= TRIES:
                run["results"].update({n: found.get(n, [UNCHECKED, f"итога нет, код части {code}"]) for n in left})
                left = []
        part["names"] = left
        # Незаконченная — в хвост: иначе одна долгая держала бы все остальные.
        run["parts"] = [p for p in run["parts"] if p is not part] + ([part] if left else [])
        self.save()

    def step(self) -> None:
        """Один заход: начать, если пора и свободно, и гнать части, пока свободно."""
        if "run" not in self.state:
            if not self.due():
                return
            why = self.busy()
            if why:
                log_line(f"пора, жду: {why}")
                return
            self.open_run()
        run = self.state["run"]
        if time.time() - run["started"] >= EVERY_DAYS * DAY:
            # Проверка длиннее любого окна между поездами уступала бы вечно и не пустила бы следующий прогон.
            run["results"].update({n: [UNCHECKED, f"не успела за {EVERY_DAYS} сут, прогон уступал {run['yields']} раз"]
                                   for part in run["parts"] for n in part["names"]})
            run["parts"] = []
        while self.state["run"]["parts"]:
            ready = [p for p in self.state["run"]["parts"] if p["not_before"] <= time.time()]
            if not ready:
                return  # всё оставшееся отдыхает после неудачи: возьмёт следующий заход
            why = self.busy()
            crowded = self.probe_waits()
            part = next((p for p in ready if p["where"] == REMOTE or not crowded), None)
            if why or part is None:
                why = why or "пробы ждут здешнего места"
                log_line(f"прогон {self.state['run']['id']} ждёт: {why}")
                return
            if not self.run_part(part):
                return
            self.judge_overdue()
            self.deliver()
        self.close()


def listed(names: list, room: int = NAMES_CHARS) -> str:
    """Имена через запятую, сколько входит в карточку; остальные — числом."""
    shown = []
    for name in names:
        if len(", ".join([*shown, name])) > room:
            break
        shown.append(name)
    more = len(names) - len(shown)
    return (", ".join(shown) or "нет") + (f" и ещё {more}" if more else "")


def die_with_parent() -> None:
    """Заход убит — часть снимается с ним: иначе следующий заход погнал бы её рядом с сиротой."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def stop(process: subprocess.Popen) -> None:
    """TERM: клиент второго сервера снимает по нему своё задание там."""
    os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(STOP_SEC)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def part_processes(state_dir: Path) -> set:
    mark, found = f"{PART_MARK}={state_dir}/".encode(), set()
    for path in Path("/proc").glob("[0-9]*/environ"):
        try:
            if any(row.startswith(mark) for row in path.read_bytes().split(b"\0")):
                found.add(int(path.parent.name))
        except (PermissionError, FileNotFoundError, ProcessLookupError):
            continue  # чужой или уже кончился
    return found


def sweep(state_dir: Path) -> None:
    """Снять всё, что осталось от части: timeout каждой проверки — своя группа, сигнал группе части до неё не
    доходит. Сперва TERM: по нему клиент второго сервера снимает своё задание там."""
    told, deadline = set(), time.time() + STOP_SEC
    while (left := part_processes(state_dir)) and time.time() < deadline:
        for pid in left - told:
            send(pid, signal.SIGTERM)
        told |= left
        time.sleep(0.5)
    for pid in left:
        send(pid, signal.SIGKILL)


def send(pid: int, word: signal.Signals) -> None:
    try:
        os.kill(pid, word)
    except ProcessLookupError:
        pass


def advance(args) -> int:
    args.state.mkdir(parents=True, exist_ok=True)
    with open(args.state / "lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # прошлый заход ещё гонит части, метку жизни держит он
        beat(args.names)  # и на паузе: иначе сторож меток счёл бы заход мёртвым
        sweep(args.state)  # от убитого захода
        if why := forbidden(args.names):
            log_line(f"не иду: {why}")
            return 0
        weekly = Weekly(args.state, args.names, args.now)
        try:
            weekly.step()
        except Refused as why:
            log_line(f"ОТКАЗ: {why}")
            return 2
        finally:
            silent = forbidden(args.names)
            if not silent:
                weekly.judge_overdue()
            weekly.save()
            if not silent:
                weekly.deliver()
        return 0


def show(state_dir: Path) -> int:
    state_dir.mkdir(parents=True, exist_ok=True)
    weekly = Weekly(state_dir)
    where = state_dir / f"показ-{os.getpid()}"
    where.mkdir()
    try:
        make_tree(ROOT, output("git", "-C", ROOT, "rev-parse", "HEAD"), where / "срез")
        parts = plan(where / "срез", list_checks(where / "срез"), weekly.logs, remote=bool(weekly.door))
    finally:
        shutil.rmtree(where)
    for part in parts:
        print(f"{part['id']:>3}  {part['where']}: проверок {len(part['names'])}, {part['seconds'] / 60:.0f} мин: "
              f"{listed(part['names'], 120)}")
    for title in (LIVE, SLICE, REMOTE):
        rows = [p for p in parts if p["where"] == title]
        print(f"{title}: частей {len(rows)}, проверок {sum(len(p['names']) for p in rows)}, "
              f"{sum(p['seconds'] for p in rows) / 3600:.1f} ч")
    print(f"всего: {sum(p['seconds'] for p in parts) / 3600:.1f} ч без ожидания поезда и пачек")
    return 0


def report(state_dir: Path) -> int:
    path = state_dir / "state.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    run, last = state.get("run"), state.get("last")
    if run:
        print(f"идёт {run['id']}: с итогом {len(run['results'])}, осталось {sum(len(p['names']) for p in run['parts'])}, "
              f"уступал {run['yields']} раз")
    if last:
        print(f"прошлый {last['id']}: {'полон' if last['complete'] else 'НЕ полон'}, зелёных {last['green']}, "
              f"красных {len(last['reds'])}, не проверено {len(last['unjudged'])}, "
              f"не измерено {len(last['unmeasured'])}; {last['summary']}")
    if not run and not last:
        print("прогонов ещё не было")
    return 0


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--ход", dest="advance", action="store_true")
    action.add_argument("--показать", dest="show", action="store_true")
    action.add_argument("--итог", dest="report", action="store_true")
    parser.add_argument("--сейчас", dest="now", action="store_true")
    parser.add_argument("--состояние", dest="state", type=Path)
    parser.add_argument("--имена", dest="names", default="")
    args = parser.parse_args(argv)
    if args.names and not args.state:
        parser.error("--имена — только со своим --состояние: короткий набор не должен засчитаться недельным")
    args.state = (args.state or Path(config.agent_state_path(NAME))).resolve()
    if args.show:
        return show(args.state)
    if args.report:
        return report(args.state)
    return events.run(SRC, lambda: advance(args), journal="weekly-gates", name=NAME)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
