#!/usr/bin/env python3
"""Очередь слияния: ветки помощников → master основного дерева, пачкой под одним замком.

    python3 scripts/merge-queue.py <ветка|путь-дерева> [--json]
    python3 scripts/merge-queue.py --убрать [--json]

Помощник работает в своём дереве `<проект>/.claude/worktrees/agent-*`; сюда он
приходит с готовой веткой и встаёт заявкой в `$LOG_DIR/merge-queue/заявки/`. Слиятель —
тот, кто держит замок: берёт до MERGE_QUEUE_BATCH_MAX заявок, складывает их цепочкой
во временном дереве, гонит ворота на префиксах цепочки (красные — бисекция), сверяет
пакет, `merge --ff-only` по sha, пишет файлы харнеса в пакет, снимает деревья и раскладывает
итог каждой ветке в `итоги/`. Основное дерево трогает одна команда — ff-слияние: git сам
отказывает, если оно пересекается с чужими правками (код 4), и ничего не сбрасывает.

Коды: 0 слито · 1 конфликт rebase · 2 неверный вызов · 3 ворота красные ·
4 правки основного мешают · 5 грязное дерево помощника · 6 master не стоит ·
7 пакет разошёлся · 8 замок очереди не взят · 9 слито, пакет не закоммичен ·
10 слито, новый ключ образца не дописан в машинный конфиг.
Контракт: спека копий кода помощников §4.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import copy
import datetime as dt
import difflib
import fcntl
import fnmatch
import importlib.util
import io
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import yaml

HERE = Path(__file__).resolve().parent
LIB_DIR = HERE / "lib"
sys.path.insert(0, str(LIB_DIR))
import config  # noqa: E402
import queue_lock  # noqa: E402


def _load(name: str, path: Path):
    """Модуль по пути: `import events` из каталога scripts взял бы scripts/events.py, а не
    библиотеку; compare-with-package.py с дефисом иначе не импортируется."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


events = _load("events_lib", LIB_DIR / "events.py")
cards = _load("cards_lib", LIB_DIR / "cards.py")
record_merge = _load("record_merge_lib", LIB_DIR / "record_merge.py")
abandoned = _load("abandoned_branches", LIB_DIR / "abandoned_branches.py")
# Что тяжёлое, знает один источник — разбор gates.sh в select-checks.py (второго списка нет).
select_checks = _load("select_checks_lib", HERE / "select-checks.py")
merge_fast = _load("merge_fast_lib", LIB_DIR / "merge_fast.py")
# Режима хакатона в проекте может не быть (старая раскладка, стенд пробы): тогда быстрого пути нет.
hackathon = _load("hackathon_lib", HERE / "hackathon.py") if (HERE / "hackathon.py").exists() else None


def _load_beside(name: str, path: Path):
    """Модуль шагов после сдвига master: грузится при старте, иначе пропавший файл рвёт их между
    «master сдвинут» и «пакет догнан» (23.12). None — у стенда пробы этого соседа нет."""
    return _load(name, path) if path.exists() else None


compare = _load_beside("compare_with_package", HERE / "compare-with-package.py")
live_settings = _load_beside("live_settings", LIB_DIR / "live_settings.py")
build_public = _load_beside("build_public", HERE / "build-public.py")
install_new = _load_beside("install_new", HERE / "install-new.py")

# Python читает код один раз, а слиятель и ждущий живут часами: правка очереди на диске
# не действовала бы до их конца. Сверяем mtime своего файла и загруженных модулей проекта.
CODE_FILES = sorted({Path(__file__)} | {
    Path(module.__file__) for module in list(sys.modules.values())
    if getattr(module, "__file__", None) and Path(module.__file__).is_relative_to(HERE)})
CODE_MTIME = max(path.stat().st_mtime for path in CODE_FILES)


def code_changed() -> bool:
    # Пропавший файл — не новый код: перезапускаться не из чего, а загруженное доведёт пачку.
    return max((path.stat().st_mtime for path in CODE_FILES if path.exists()), default=0.0) > CODE_MTIME

SRC = "scripts/merge-queue.py"
RESULTS = {0: "слито", 1: "конфликт", 2: "неверный-вызов", 3: "ворота", 4: "мешают-правки",
           5: "грязное-дерево", 6: "master-не-стоит", 7: "пакет-разошёлся",
           8: "замок-не-взят", 9: "пакет-не-закоммичен", 10: "ключи-не-дописаны"}
MASTER_RED_FILE = "master-красен.json"
MASTER_RED_KEY = "merge-queue:master-red"
MASTER_RED_LONG_KEY = "merge-queue:master-red-long"
HUNK_LINES = 200
STALE_TEMP_SECONDS = 3600
# Уборка перед пачкой идёт под замком очереди: не больше стольких `git status` за раз, остальные
# деревья — следующим уборкам. Грязное помнится столько часов (или до сдвига ветки либо индекса).
SWEEP_LOOKS = 10
SWEEP_DIRTY_HOURS = 24
LOCK_RETRY_SECONDS = 2
LOCK_RETRY_TIMES = 5
REMEMBERED_PATHS = 500
CC_LOCK_NOTE = "держит Claude Code, уберёт --убрать"
DIRTY_NOTE = "есть незакоммиченное"
QUEUED_NOTE = "ждёт заявка очереди тяжёлых прогонов"
IDLE_NOTE = "ещё не простаивает"
MQ_JOURNAL = "merge-queue"
HELD = "держатся"
# Причина возврата в очередь → счётчик заявки: по счётчику очередь меняет путь ветки, а не гонит
# её по кругу.
RETURN_COUNTERS = {"хвост": "возвратов_хвостом", "выпуск": "уступок_выпуску", "исключение": "падений",
                   "лок-карты": "уступок_локу_карты", "сосед": "уступок_соседу"}
# Знак «выпуск ждёт замок» кладёт publish.sh: «<pid> <время>».
RELEASE_SIGN = "выпуск-ждёт"
WEED_DETAILS = "docs/dev-map-подробности.yaml"
QUEUE_DIRS = ("заявки", "взяты", "итоги", "отменены", "битые", HELD)
POLL_SECONDS = 0.5
# Генератор собранного документа гоняется дважды на конфликтный файл; зависший держал бы слиятеля
# под замком очереди, поэтому предел с запасом на самый тяжёлый генератор.
GENERATOR_TIMEOUT_SECONDS = 300
# Реестры, что не делят пачку: соседей сводит слияние по записям. Карты здесь нет — у её карточек
# другое устройство, и спор за неё решает перенос ветки.
PACK_REGISTRIES = (record_merge.MECHANISMS, record_merge.MUTATIONS)
# Реестры, чьи конфликты с master очередь снимает сама при переносе ветки.
UNION_REGISTRIES = ("dev-map.yaml", *PACK_REGISTRIES)
REBASED_PREFIX = "rb-"
# Свой сторож у тревог переноса: их бывает десятки, и под общим потолком merge-queue-duty
# они не пускали в карту тревогу о красном master.
REBASE_KEY_PREFIX, REBASE_WATCHER = abandoned.REBASE_KEY_PREFIX, "merge-queue-rebase"
ALERT_CEILING = 5   # код alert-task.py: у сторожа открыто карточек по потолок
LEGACY_BRANCH_PREFIX = "worktree-agent-"
# Итог и отмена живут дольше любого ожидания: оно ограничено пульсом слиятеля.
RESULT_TTL_SECONDS = 86400
PAUSE_MAX_SECONDS = 60
# Слиятель, убитый на заявке дважды, — заявка его роняет: итог 6, а не третий круг.
ORPHAN_LIMIT = 2
# Уступок выпуску у одной заявки, после которых очередь зовёт человека: уступка ветку не наказывает,
# но пять подряд — возвращённое кольцо «выпуск и очередь мешают друг другу». Сторож, а не политика
# ветки, поэтому порога нет в harness.conf.
RELEASE_YIELD_ALARM = 5
SELECTION_BEAT_SECONDS = 60
HOUR_SECONDS = 3600
SAMPLE_CONF = "harness/config/harness.conf"
MAP = "dev-map.yaml"
TRAIN = "harness/config/release-train.yaml"
# Сколько последних ревизий карты судить базой писателя: писатель держит снимок минуты,
# а карта за сутки получает десятки коммитов. Снимок старше — база старше, правки
# между ними одинаковы с обеих сторон, и слияние их не теряет.
WRITER_BASE_DEPTH = 30
MAP_ID_LINE = re.compile(r"^\s*-\s*\{?\s*id:\s*([^\s,}]+)")
COMMIT_WRAPPER = HERE / "git-commit-locked.sh"


def outcome_of(code: int) -> str:
    return "ok" if code == 0 else "error"


class Stop(Exception):
    """Прогон кончен с кодом; текст — что сказать человеку."""

    def __init__(self, code: int, message: str = "", files: list | None = None,
                 rebuilt: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.files = files or []
        self.rebuilt = rebuilt or {}  # {собранный документ: генератор} — конфликт, который снимет очередь


class ReleaseWaits(Exception):
    """Выпуск ждёт замок: пачка прекращена между прогонами ворот."""


class MapLockBusy(Exception):
    """Лок карты не дан и на последнем повторе: пачка не виновата, заявки — назад в очередь."""


def release_waits(ctx: Context) -> bool:
    try:
        os.kill(int((ctx.queue_dir / RELEASE_SIGN).read_text().split()[0]), 0)
    except (OSError, ValueError, IndexError):
        return False
    return True


def yield_to_release(ctx: Context) -> None:
    """Пачка с красной веткой делит себя часами, пачки идут подряд — выпуск ждал бы замок дольше
    своего предела (30.11). Уступаем между прогонами: начатый прогон доводится."""
    if release_waits(ctx):
        raise ReleaseWaits()


class Report:
    """Объект --json: тот же, что уходит в журнал."""

    def __init__(self, target: str, tidy: bool = False):
        # Уборка — не слияние: её «слито» commit-friction счёл бы итогом очереди.
        self.success = "убрано" if tidy else RESULTS[0]
        self.fields = {"код": 0, "итог": RESULTS[0], "ветка": target, "sha_до": "", "sha_после": "",
                       "файлов": 0, "пакет_файлов": 0, "ожидание_с": 0.0, "ворота_с": None,
                       "повторов": 0, "повторов_без_ворот": 0, "повторов_без_выбора": 0,
                       "повторы_с": 0.0, "выбор": [], "выбор_с": None, "тяжёлых_с": None, "дерево": "", "конфликт": [], "пересоберёт": [], "мешают": [], "оставлено": [], "красные": [],
                       "красны_на_master": [],
                       # Коммит пакета, с которым судили ворота, и файлы, которыми пакет разошёлся с ним после слияния.
                       "пакет_судили": "", "пакет_разошёлся": [],
                       "ключи_машины": [], "пересобрано": [], "не_перенесено": []}

    def finish(self, code: int) -> dict:
        self.fields.update(код=code, итог=self.success if code == 0 else RESULTS[code])
        return self.fields


class PackageAt(NamedTuple):
    """Пакет, который видит судья среза: репозиторий и коммит (пусто — его HEAD)."""
    repo: Path
    sha: str = ""


class Context:
    """Корни и ключи из конфига, не из cwd: копия скрипта в дереве помощника или в пакете
    иначе слила бы в чужой проект."""

    def __init__(self):
        self.project = Path(config.конфиг()["PROJECT_DIR"])
        self.package = config.katalog_paketa()
        self.log_dir = Path(config.log_dir())
        values = config.конфиг(config.путь_harness_conf())
        self.retries = int(values.get("MERGE_QUEUE_RETRIES") or 3)
        self.batch_max = int(values.get("MERGE_QUEUE_BATCH_MAX") or 12)
        # Лок карты держат и демоны (строитель проверок — агента до 15 мин), и писатели на время
        # своей правки; ожидание — то же, что у обёртки коммита за замком дерева.
        self.map_lock_wait = float(values.get("COMMIT_LOCK_WAIT_SEC") or 300)
        self.return_limit = int(values.get("MERGE_QUEUE_RETURN_LIMIT") or 3)
        self.blameless_ttl = float(values.get("MERGE_QUEUE_BLAMELESS_TTL_H") or 24) * HOUR_SECONDS
        # Часов красного master до тревоги «долго»: эпизод считается от первого держания.
        self.master_red_alarm = float(values.get("MERGE_QUEUE_MASTER_RED_ALARM_H") or 2) * HOUR_SECONDS
        self.master_memory_ttl = float(values.get("MERGE_QUEUE_MASTER_MEMORY_TTL_H") or 6) * HOUR_SECONDS
        # Минут идущей пачки без итога до тревоги дежурного; "0" — тревога выключена.
        self.stall_minutes = float(values.get("MERGE_QUEUE_STALL_MIN") or 60)
        # Секунд, сколько дежурный ждёт итог alert-task.py; дальше зов доходит сам, без него.
        self.alert_wait = float(values.get("MERGE_QUEUE_ALERT_WAIT_SEC") or 120)
        self.wait_seconds = (float(values.get("MERGE_QUEUE_WAIT_MIN") or 30)
                             + 2 * selection_ceiling(self.project)) * 60
        self.idle_seconds = float(values.get("WORKTREE_IDLE_H") or 6) * HOUR_SECONDS
        # Перенос ветки, отказанной конфликтом, в rb-ветку; "0" — как раньше, ветка остаётся помощнику.
        self.conflict_rebase = values.get("MERGE_QUEUE_CONFLICT_REBASE") != "0"
        # Предпроверка подачи (конфликт, карта, трейлер, тексты мутаций) до заявки; "0" — без неё.
        self.presubmit = values.get("MERGE_QUEUE_PRESUBMIT") != "0"
        self.judge_seconds = float(values.get("MERGE_QUEUE_PRESUBMIT_JUDGE_S") or 300)
        self.abandoned_hours, self.abandoned_window = abandoned.settings(values)
        self.mq_dir = self.project / ".claude" / "worktrees"
        self.queue_dir = self.log_dir / "merge-queue"
        # Ключи runner здесь только для решения «звать ли клиент»: назвать другой адрес они не могут,
        # дверь и адрес клиент берёт из паспорта машины сам (закрыта — молча код 10).
        self.read_runner_keys(values)
        self.read_pack_keys(values)
        self.gates_timeout = int(values.get("GATES_RUN_TIMEOUT_SEC") or 5400)
        # Кто судит выбор: «slice» — judge-slice.sh (срез и вид пакета, как у поезда), «legacy» — прежний вызов.
        self.judge = values.get("MQ_JUDGE") or "slice"
        # Спекулятивная пачка (Ф4.3): красная пачка делится на двух местах сразу, хвост за виновной
        # судится поверх зелёной головы в той же пачке. Только локальные ворота: на runner — по-старому.
        self.speculative_key = values.get("MQ_SPECULATIVE") == "1"
        self.heavy_slots = int(values.get("HEAVY_SLOTS") or 4)
        self.slot_package = PackageAt(self.package) if self.judge == "slice" else None
        # {дерево: пакет, с которым его судили} — с ним пакет сверяется после слияния.
        self.judged_packages: dict[str, str] = {}
        # Коммиты записей писателей, сделанные самой очередью: сдвиг master только ими — не
        # «master уходит», повтор пачки не тратится (17.12: три коммита карты съели 8 повторов).
        self.own_commits: set[str] = set()

    @property
    def speculative(self) -> bool:
        return self.speculative_key and not self.runner_address

    def read_runner_keys(self, values: dict) -> None:
        self.runner_address = values.get("REMOTE_RUNNER", "")
        self.runner_kinds = values.get("RUNNER_KINDS", "").split()
        self.runner_shadow = values.get("RUNNER_SHADOW", "").split()
        # Ключа нет в паспорте машины — доля по умолчанию; пустое значение — доли нет.
        self.runner_jobs_in_release = values.get("RUNNER_QUEUE_GATES_JOBS_IN_RELEASE", "2")

    def refresh_runner_keys(self) -> None:
        """Слиятель живёт часами, а владелец правит harness.conf (в том числе кнопкой панели):
        ключи, от которых зависит, где судятся ворота пачки, читаются заново на входе в каждую."""
        self.read_runner_keys(config.конфиг(config.путь_harness_conf()))


    def read_pack_keys(self, values: dict) -> None:
        self.pack_registries = PACK_REGISTRIES if values.get("MERGE_QUEUE_PACK_REGISTRIES") != "0" else ()

    def refresh_pack_keys(self) -> None:
        """До забора, один раз на пачку: забор и сборка цепочки обязаны видеть одно значение."""
        self.read_pack_keys(config.конфиг(config.путь_harness_conf()))


OUT = sys.stdout


# Вывод шага — у каждого потока свой буфер: два прогона ворот спекулятивной пачки идут вместе.
_local = threading.local()
# Общее состояние двух потоков: пульс и круги пачки, память о красных master, деревья git.
STATE_LOCK = threading.Lock()
TREE_LOCK = threading.Lock()
_tree_numbers = itertools.count(1)


class StepClock:
    """Секунды шагов одной пачки. Вложенный шаг из внешнего вычтен, поэтому сумма не больше целого;
    спекулятивные прогоны идут на двух потоках, их секунды складываются."""

    def __init__(self):
        self.started, self.seconds = time.monotonic(), {}

    def snapshot(self) -> dict:
        with STATE_LOCK:
            steps = {name: round(spent, 1) for name, spent in self.seconds.items()}
        return {**steps, "всего": round(time.monotonic() - self.started, 1)}


_clock = StepClock()


def restart_clock() -> None:
    global _clock
    _clock = StepClock()


@contextlib.contextmanager
def timed(step: str):
    """Время шага — в часы пачки: блоком with или декоратором."""
    outer, _local.inner = getattr(_local, "inner", 0.0), 0.0
    started = time.monotonic()
    try:
        yield
    finally:
        spent = time.monotonic() - started
        with STATE_LOCK:
            _clock.seconds[step] = _clock.seconds.get(step, 0.0) + spent - _local.inner
        _local.inner = outer + spent


def cancelled() -> bool:
    """Соседний прогон спекулятивной пачки упал или выпуск ждёт: этот прогон гасится."""
    event = getattr(_local, "cancel", None)
    return event is not None and event.is_set()


def say(text: str) -> None:
    buffer = getattr(_local, "buf", None)
    print(text, file=OUT if buffer is None else buffer)


def git_env() -> dict:
    """Среда без унаследованных GIT_*: вызов из хука иначе судил бы чужой индекс."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    env["LC_ALL"] = "C"
    return env


def git(where: Path, *args: str, binary: bool = False,
        extra_env: dict | None = None) -> subprocess.CompletedProcess:
    """quotepath=off — путь уходит в вывод подачи и в журнал UTF-8, а не восьмеричными escape."""
    env = {**git_env(), **(extra_env or {})}
    extra = {} if binary else {"text": True, "encoding": "utf-8", "errors": "surrogateescape"}
    return subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(where), *args],
                          capture_output=True, env=env, **extra)


def git_out(where: Path, *args: str) -> str:
    return git(where, *args).stdout.strip()


def rev(where: Path, ref: str) -> str | None:
    proc = git(where, "rev-parse", "--verify", "-q", ref)
    return proc.stdout.strip() if proc.returncode == 0 else None


def blob(where: Path, ref: str, path: str) -> bytes | None:
    proc = git(where, "cat-file", "blob", f"{ref}:{path}", binary=True)
    return proc.stdout if proc.returncode == 0 else None


def load_yaml(raw: bytes | None):
    """Разбор YAML C-загрузчиком: карта и реестры — мегабайты, чистый разбор тянет десятки секунд."""
    return yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) if raw else None


# ───────────────────────────── замок очереди ─────────────────────────────

def take_lock(ctx: Context):
    """Замок на весь прогон; (файл замка, секунд ожидания). Не взят за предел — код 8."""
    try:
        return queue_lock.take(ctx.log_dir, ctx.wait_seconds)
    except queue_lock.Busy as busy:
        refusal = Stop(8, f"замок очереди занят дольше {ctx.wait_seconds / 60:g} мин")
        refusal.waited = busy.waited
        raise refusal


# ───────────────────────────── деревья ─────────────────────────────

def list_trees(ctx: Context) -> list[dict]:
    """Деревья из `worktree list --porcelain`: {path, head, branch, locked}."""
    trees: list[dict] = []
    for block in git_out(ctx.project, "worktree", "list", "--porcelain").split("\n\n"):
        tree: dict = {"path": None, "head": None, "branch": None, "locked": False}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            if key == "worktree":
                tree["path"] = Path(value)
            elif key == "HEAD":
                tree["head"] = value
            elif key == "branch":
                tree["branch"] = value.removeprefix("refs/heads/")
            elif key == "locked":
                tree["locked"] = True
        if tree["path"]:
            trees.append(tree)
    return trees


def find_tree(ctx: Context, target: str) -> dict:
    """Дерево помощника по имени ветки или по пути. Ветка есть, а дерева нет — дерево с путём
    None: его убрала уборка или сам помощник, коммиты лежат в ветке. Нет и ветки — код 2."""
    # Имя ветки не начинается с точки, а «.» — своё дерево подающего: цель разбирает подача,
    # у слиятеля cwd другой.
    here = Path(target).resolve() if "/" in target or target.startswith(".") else None
    for tree in list_trees(ctx):
        if tree["path"] == ctx.project or tree["branch"] in (None, "master"):
            continue
        if tree["branch"] == target or (here and tree["path"].resolve() == here):
            return tree
    if here is None and target != "master" and rev(ctx.project, f"refs/heads/{target}"):
        return {"path": None, "branch": target, "locked": False}
    raise Stop(2, f"нет ветки или дерева помощника: {target}")


def require_main_on_master(ctx: Context) -> None:
    head = git_out(ctx.project, "symbolic-ref", "--short", "-q", "HEAD")
    if head != "master":
        raise Stop(2, f"основное дерево не на master (на «{head or 'detached'}»)")


def require_clean(tree: dict) -> None:
    if tree["path"] is None:  # дерева нет: незакоммиченному негде лежать
        return
    # git_out кода возврата не смотрит: у пропавшего каталога пустой stdout сошёл бы за «чисто».
    if not tree["path"].is_dir():
        raise Stop(5, f"дерева {tree['path'].name} нет на месте")
    dirty = git_out(tree["path"], "status", "--porcelain")
    if dirty:
        raise Stop(5, f"в дереве {tree['path'].name} есть незакоммиченное:\n{dirty}")


def merged_branches(ctx: Context) -> set[str]:
    return set(git_out(ctx.project, "branch", "--merged", "master",
                       "--format=%(refname:short)").splitlines())


def helper_worked(ctx: Context, tree: dict) -> bool:
    """Дерево можно убирать: помощник коммитил (в журнале ссылок ветки больше одной
    записи) либо ветка создана и индекс дерева не трогали дольше WORKTREE_IDLE_H.
    Условие «И»: помощник, недавно тронувший индекс, работает. Нет журнала ссылок —
    время создания неизвестно, дерево остаётся."""
    created = git_out(ctx.project, "reflog", "show", "--date=unix", "--format=%gd",
                      f"refs/heads/{tree['branch']}").split()
    if len(created) > 1:
        return True
    index = git_out(tree["path"], "rev-parse", "--path-format=absolute", "--git-path", "index")
    if not created or not index or not Path(index).is_file():
        return False
    limit = time.time() - ctx.idle_seconds
    return int(created[0].rsplit("@{", 1)[1].rstrip("}")) < limit and Path(index).stat().st_mtime < limit


def queued_trees(ctx: Context) -> set[Path]:
    """Деревья из поля «дерево» висящих заявок очереди тяжёлых прогонов, и ожидающих, и
    взятых в заход. Читается без замка записи: файл пишется целиком и атомарно."""
    try:
        state = json.loads((ctx.log_dir / "очередь-мутаций" / "очередь.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {Path(request["дерево"]).resolve() for request in state.get("заявки", []) if request.get("дерево")}


def remove_tree(ctx: Context, tree: dict, force: bool = False) -> str | None:
    """Снять дерево и слитую ветку; текст отказа или None. --force — только для своих mq-*."""
    args = ["worktree", "remove", *(["--force"] if force else []), str(tree["path"])]
    proc = git(ctx.project, *args)
    if proc.returncode:
        return proc.stderr.strip()
    if tree["branch"] and not force:
        proc = git(ctx.project, "branch", "-d", tree["branch"])
        return proc.stderr.strip() if proc.returncode else None
    return None


def clean_helper_tree(ctx: Context, tree: dict) -> str | None:
    """Слитое чистое дерево без замка — снять. Возврат: причина, почему оставлено, или None."""
    if tree["locked"]:
        return f"{tree['path'].name}: {CC_LOCK_NOTE}"
    if git_out(tree["path"], "status", "--porcelain"):
        return f"{tree['path'].name}: {DIRTY_NOTE}"
    if tree["path"].resolve() in queued_trees(ctx):
        return f"{tree['path'].name}: {QUEUED_NOTE}"
    failure = remove_tree(ctx, tree)
    return f"{tree['path'].name}: {failure}" if failure else None


def tree_mark(tree: dict) -> list | None:
    """Вершина и mtime индекса — без единого вызова git; None — индекс не прочитан."""
    try:
        gitdir = (tree["path"] / ".git").read_text(encoding="utf-8").strip().removeprefix("gitdir: ")
        return [tree["head"], (tree["path"] / gitdir / "index").stat().st_mtime_ns]
    except OSError:
        return None


class DirtyMemory:
    """Слитые деревья, где уборка уже видела незакоммиченное: их сотни, и `git status` в каждом
    перед каждой пачкой держал замок очереди минутами. Ошибка памяти безопасна: дерево лишь
    остаётся лежать, снимает его только свежий `git status`."""

    def __init__(self, ctx: Context):
        self.path = ctx.log_dir / "mq-sweep-dirty.json"
        try:
            known = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = {}
        self.old = known if isinstance(known, dict) else {}
        self.kept: dict = {}

    def knows(self, tree: dict) -> bool:
        name = tree["path"].name
        seen = self.old.get(name)
        if not seen or seen["метка"] != tree_mark(tree) or time.time() - seen["с"] > SWEEP_DIRTY_HOURS * HOUR_SECONDS:
            return False
        self.kept[name] = seen
        return True

    def remember(self, tree: dict) -> None:
        # После status: он сам мог обновить индекс.
        mark = tree_mark(tree)
        if mark:
            self.kept[tree["path"].name] = {"метка": mark, "с": time.time()}

    def save(self) -> None:
        if self.kept != self.old:
            write_json_atomic(self.path, self.kept)


def sweep_before_pack(ctx: Context) -> None:
    """Уборка перед пачкой: с памятью о грязных и пределом взглядов. Полная — `--убрать`."""
    memory = DirtyMemory(ctx)
    cleanup(ctx, queued_branches(ctx), memory, SWEEP_LOOKS)
    memory.save()


def cleanup(ctx: Context, skip_branches: frozenset | set = frozenset(),
            memory: DirtyMemory | None = None, looks: float = float("inf")) -> dict:
    """Уборка: слитые agent-* без замка, оборванные mq-* старше часа; неслитое не трогается.
    Ветки заявок очереди пропускаются: слитая ветка, ждущая своей очереди, иначе пришла бы
    без дерева. memory и looks сокращают только осмотр слитых деревьев помощников."""
    merged = merged_branches(ctx)
    removed, left, unmerged = [], [], []
    for tree in list_trees(ctx):
        name = tree["path"].name
        if tree["path"].parent != ctx.mq_dir or tree["branch"] in skip_branches:
            continue
        if name.startswith("mq-"):
            if not tree["path"].exists():
                continue
            if time.time() - tree["path"].stat().st_mtime > STALE_TEMP_SECONDS:
                remove_tree(ctx, tree, force=True)
                removed.append(name)
        elif name.startswith("agent-") and tree["branch"]:
            if tree["branch"] not in merged:
                unmerged.append(tree["branch"])
            elif memory and not tree["locked"] and (memory.knows(tree) or looks <= 0):
                continue
            elif not helper_worked(ctx, tree):
                left.append(f"{name}: {IDLE_NOTE}")
            else:
                looks -= not tree["locked"]
                reason = clean_helper_tree(ctx, tree)
                if memory and reason and reason.endswith(DIRTY_NOTE):
                    memory.remember(tree)
                (left if reason else removed).append(reason or name)
    return {"убрано": removed, "оставлено": left, "неслитых": unmerged}


# ───────────────────────────── шаги слияния ─────────────────────────────

def built_files(where: Path, onto: str) -> dict[str, str]:
    """{собранный документ: его генератор} — записи реестра с полем `собирает:`, как их находит
    update.py. Реестр читается из onto, а не из дерева посреди rebase: там он сам может быть
    в конфликте."""
    raw = blob(where, onto, "harness/config/mechanisms.yaml")
    try:
        records = (load_yaml(raw) or {}).get("механизмы", []) if raw else []
    except yaml.YAMLError:
        # Сломанный реестр в master не повод валить подачу исключением: собранных документов
        # не узнать, а красный реестр скажут ворота.
        return {}
    # `собирает:` — строка или список: один генератор может собирать несколько документов
    # (build-docs.py). Строку оборачиваем в список, дальше одна форма.
    return {doc: item["файл"] for item in records if item.get("собирает")
            for doc in ([item["собирает"]] if isinstance(item["собирает"], str) else item["собирает"])}


def run_generator(where: Path, generator: str, *args: str) -> bool:
    try:
        proc = subprocess.run([sys.executable, str(where / generator), *args], cwd=where,
                              capture_output=True, timeout=GENERATOR_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0


@timed("пересборка")
def rebuild_built(where: Path, onto: str, files: list[str]) -> bool:
    """Конфликтные файлы — все собранные: сторона любая, документ строится заново по данным
    дерева, где обе стороны уже сошлись. Любой сбой — False, и rebase снимается как при
    обычном конфликте."""
    generators = built_files(where, onto)
    if not files or not set(files) <= generators.keys():
        return False
    for path in files:
        # Ветка могла удалить собранный документ: «theirs» тогда нет, и молча идти дальше нельзя.
        if git(where, "checkout", "--theirs", "--", path).returncode:
            return False
    for generator in dict.fromkeys(generators[path] for path in files):
        if not (run_generator(where, generator) and run_generator(where, generator, "--проверить")):
            return False
    if any(b"<<<<<<<" in (where / path).read_bytes() for path in files):
        return False
    return git(where, "add", "--", *files).returncode == 0


def conflicted_files(where: Path) -> list[str]:
    # По NUL: путь с управляющим знаком git закавычивает и при quotepath=off.
    listed = git(where, "diff", "--name-only", "-z", "--diff-filter=U").stdout
    return [path for path in listed.split("\0") if path]


class UniqueKeyLoader(yaml.SafeLoader):
    """Повторный ключ — отказ: обе стороны правили одну строку, и объединение дало два ключа,
    из которых yaml молча оставляет последний (вклад другой стороны пропал бы)."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        if len(set(map(repr, keys))) != len(keys):
            raise yaml.YAMLError("повторный ключ")
        return super().construct_mapping(node, deep)


def node_count(node) -> int:
    """Число узлов дерева yaml: счёт результата объединения должен сойтись с суммой добавленного
    сторонами, иначе объединение что-то потеряло (повторный ключ yaml молча затирает)."""
    if isinstance(node, dict):
        return 1 + sum(1 + node_count(value) for value in node.values())
    if isinstance(node, list):
        return 1 + sum(node_count(value) for value in node)
    return 1


def merge_registry(where: Path, path: str) -> bool:
    """Конфликт реестра снимается слиянием по записям: одну запись по-разному тронули обе стороны —
    False, дерево не тронуто."""
    stages = [git(where, "show", f":{n}:{path}", binary=True) for n in (1, 2, 3)]
    if any(stage.returncode for stage in stages):
        return False
    try:
        merged = record_merge.merge(path, *(as_text(stage.stdout) for stage in stages))
    except record_merge.Conflict as conflict:
        say(f"{path}: {conflict}")
        return False
    (where / path).write_bytes(merged.encode("utf-8", "surrogateescape"))
    return git(where, "add", "--", path).returncode == 0


def as_text(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", "surrogateescape")


def union_registry(where: Path, path: str) -> bool:
    """Конфликт реестра снимается объединением сторон, если результат читается yaml и узлов в нём
    ровно столько, сколько добавили обе стороны. Иначе False, дерево не тронуто."""
    stages = [git(where, "show", f":{n}:{path}", binary=True) for n in (1, 2, 3)]
    if any(stage.returncode for stage in stages):
        return False
    base, ours, theirs = (stage.stdout for stage in stages)
    with tempfile.TemporaryDirectory() as raw:
        files = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            (Path(raw) / name).write_bytes(text)
            files.append(str(Path(raw) / name))
        merged = subprocess.run(["git", "merge-file", "-p", "--union", *files],
                                capture_output=True, env=git_env())
    # Код merge-file — число конфликтов (0…127); ошибка — отрицательный или больше.
    if not 0 <= merged.returncode <= 127:
        return False
    try:
        counts = [node_count(yaml.load(text, Loader=UniqueKeyLoader))  # noqa: S506 — SafeLoader
                  for text in (base, ours, theirs, merged.stdout)]
    except yaml.YAMLError:
        return False
    if counts[3] != counts[1] + counts[2] - counts[0]:
        return False
    (where / path).write_bytes(merged.stdout)
    return git(where, "add", "--", path).returncode == 0


def resolve_conflicts(where: Path, onto: str, files: list[str], union: tuple) -> bool:
    """Конфликт шага rebase снимает очередь сама: собранные документы — генератором, реестры из
    union — слиянием записей, карта — объединением строк. Иное или сбой — False."""
    registries = [path for path in files if path in union]
    if not all((merge_registry if path in PACK_REGISTRIES else union_registry)(where, path) for path in registries):
        return False
    rest = [path for path in files if path not in registries]
    return not rest or rebuild_built(where, onto, rest)


@timed("rebase")
def rebase_onto(where: Path, onto: str, union: tuple = ()) -> list[str]:
    """Rebase на sha onto (в дереве цепочки), а не на имя master: имя читается заново и могло
    уйти вперёд, тогда диапазон выбора втянул бы чужие коммиты. Конфликт только в собранных
    документах очередь разрешает сама на каждом коммите (шагов не больше коммитов ветки);
    возврат — пересобранные пути. Иной конфликт: rebase снят, ветка помощника не затронута,
    Stop(1) несёт файлы и ханки."""
    steps = int(git_out(where, "rev-list", "--count", f"{onto}..HEAD") or 0)
    proc, rebuilt = git(where, "rebase", onto), []
    while proc.returncode and steps:
        files = conflicted_files(where)
        if not resolve_conflicts(where, onto, files, union):
            break
        rebuilt += [path for path in files if path not in rebuilt]
        steps -= 1
        # GIT_EDITOR из окружения сильнее core.editor, поэтому глушим редактор им же.
        proc = git(where, "rebase", "--continue", extra_env={"GIT_EDITOR": "true"})
    if proc.returncode == 0:
        return rebuilt
    files = conflicted_files(where)
    hunks = git(where, "diff").stdout.splitlines()[:HUNK_LINES]
    git(where, "rebase", "--abort")
    detail = "\n".join(hunks) if files else proc.stderr.strip()
    # Собранный документ рядом с чужим конфликтом — не забота помощника: документ строит очередь.
    # Если конфликт ТОЛЬКО в собранных, то rebuild_built не смог их собрать (сбой генератора) —
    # это уже поломка, которую увидит помощник, и «пересоберёт очередь» было бы неправдой.
    generators = built_files(where, onto)
    auto = {} if set(files) <= generators.keys() else {p: generators[p] for p in files if p in generators}
    own = [path for path in files if path not in auto]
    note = "".join(f"\nсобранные документы {path} — сторона любая, пересоберёт очередь (генератор: {generator})"
                   for path, generator in auto.items())
    raise Stop(1, "конфликт rebase, файлы:\n" + "\n".join(own) + note + "\n" + detail, own, auto)


@timed("пересборка")
def rebuild_after_rebase(where: Path, onto: str) -> list[str]:
    """Чистый rebase не гарантирует свежих собранных документов: обе стороны правили данные
    в разных местах, документ слился без конфликта, но не равен сборке. Разошедшийся документ
    пересобирается и уходит коммитом очереди поверх ветки (ветка помощника не тронута: дерево
    цепочки временное). Возврат — пересобранные пути. Сбой генератора или документ, не
    сошедшийся и после пересборки, — Stop(3): влить такое значило бы уронить ворота master."""
    generators = built_files(where, onto)
    stale = [g for g in dict.fromkeys(generators.values()) if not run_generator(where, g, "--проверить")]
    for generator in stale:
        if not (run_generator(where, generator) and run_generator(where, generator, "--проверить")):
            git(where, "reset", "--hard", "HEAD")  # следующая ветка цепочки встаёт на чистое дерево
            raise Stop(3, f"пересборка: {generator} не сошлась с реестром после rebase")
    paths = [path for path, generator in generators.items() if generator in stale]
    if not paths or git(where, "add", "--", *paths).returncode:
        return []
    changed = [p for p in git_out(where, "diff", "--cached", "--name-only", "-z").split("\0") if p]
    if not changed:
        return []
    message = "Очередь слияния: пересборка собранных документов после rebase\n"
    # commit-tree, а не commit: хуки pre-commit дерева цепочки не про коммит очереди.
    commit = git_out(where, "commit-tree", git_out(where, "write-tree"), "-p", "HEAD", "-m", message)
    git(where, "update-ref", "--no-deref", "HEAD", commit)
    return changed


def branch_trailers(project: Path, tip: str, base: str = "master") -> str:
    """id трейлеров Dev-Map коммитов base..tip через пробел: гейт пайплайна судит названные
    ими карточки — стадии commit-msg, где он читает трейлер коммита, у ворот очереди нет."""
    return " ".join(cards.dev_map_ids(git_out(project, "log", "--format=%B", f"{base}..{tip}")))


def branch_doors(project: Path, tip: str, base: str) -> list[tuple[str, str]]:
    """[(sha, причина)] трейлеров Pipeline-Door коммитов base..tip: дверь пайплайна, открытая
    на коммите (check-pipeline.py пишет трейлер), — окружение коммита сюда не доходит."""
    log = git_out(project, "log", "--format=%H%x1f%B%x1e", f"{base}..{tip}")
    return [(sha.strip(), why.strip())
            for sha, _, body in (entry.partition("\x1f") for entry in log.split("\x1e") if entry.strip())
            for why in re.findall(r"^Pipeline-Door:(.+)$", body, re.MULTILINE)]


def gate_env(project: Path, base: str, tip: str) -> dict:
    """Переменные ворот о ветке: трейлеры Dev-Map, диапазон и дверь пайплайна из трейлеров
    Pipeline-Door. Причина несёт sha и ветку: гейт пишет её в журнал обходов. Карточки двери названы
    отдельно: дверь одного коммита не открывает всю пачку."""
    env = {"HARNESS_PIPELINE_DEV_MAP": branch_trailers(project, tip, base),
           "HARNESS_GATE_RANGE": f"{base}..{tip}"}
    doors = branch_doors(project, tip, base)
    if doors:
        branches = git_out(project, "for-each-ref", "--contains", tip, "--format=%(refname:short)",
                           "refs/heads").split()
        env["HARNESS_PIPELINE_FORCE"] = "1"
        env["HARNESS_PIPELINE_WHY"] = "; ".join(
            f"дверь коммита {sha[:12]} ветки {','.join(branches) or '?'}: {why}" for sha, why in doors)
        # Дверь — карточкам своего коммита; дверь коммита без трейлера, как и сам он, — общая.
        owners = [cards.dev_map_ids(git_out(project, "show", "-s", "--format=%B", sha)) for sha, _ in doors]
        if all(owners):
            env["HARNESS_PIPELINE_DOOR_CARDS"] = " ".join(dict.fromkeys(i for ids in owners for i in ids))
    return env


def checked_tree(ctx: Context, tip: str) -> str:
    """Дерево вершины, если ПОСЛЕДНЯЯ строка хука для пары (дерево вершины, base =
    текущий master) зелёная (иначе пусто). base — HEAD, против которого хук судил:
    строка без base или с другим base судила другой предмет."""
    tree = rev(ctx.project, f"{tip}^{{tree}}")
    master = rev(ctx.project, "master")
    journal = ctx.log_dir / "gates.jsonl"
    if not tree or not master or not journal.is_file():
        return ""
    last = None
    for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("gate") == "pre-commit"
                and row.get("tree") == tree and row.get("base") == master):
            last = row
    return tree if last and last.get("verdict") == "pass" else ""


def selection_ceiling(where: Path) -> float:
    """Потолок ворот выбора, минут; дробный бывает (стенд). Данные поезда, не код."""
    train = yaml.safe_load((where / "harness/config/release-train.yaml").read_text(encoding="utf-8")) or {}
    return float((train.get("выбор") or {}).get("потолок_мин", 15))


# Строки красных: «ПЛОХО · имя (код N)» ворот (lib/gates_check.sh), «GATE FAIL: имя»
# pre-commit-gate.sh, строка общего предела ворот. Имена — в запись очереди: без них повтор
# подачи с кодом 3 начинался с чтения gates-run-*.out (26 подач с кодом 3 за сутки 21.11).
# Строки — только боевой формат целиком: вывод самой пробы со словом «ПЛОХО» или «GATE FAIL»
# без префикса не должен называть красной несуществующую проверку.
RED_LINE = re.compile(r"^(?:  ПЛОХО · (.+?) \(код \d+\)(?: — красная и соло)?"
                      r"|\[pre-commit\] GATE FAIL: (.+?)[ \t]*"
                      r"|(=== ворота превысили общий предел.*))$", re.M)
# «  выбрано, не прогнано: N (имя, имя)» — выбранное, но не исполненное: тоже красное для отказа.
UNRUN_LINE = re.compile(r"^  выбрано, не прогнано: \d+ \((.+)\)$", re.M)
REFUSAL_TAIL_LINES = 10
HEAVY_SECS_LINE = re.compile(r"^ *секунды тяжёлой части: ([0-9]+(?:[.,][0-9]+)?)$", re.M)


def red_names(output: str) -> list[str]:
    names = []
    for match in RED_LINE.finditer(output):
        name = match.group(1) or match.group(2) or "общий предел ворот"
        if name not in names:
            names.append(name)
    for match in UNRUN_LINE.finditer(output):
        for name in match.group(1).split(", "):
            if name not in names:
                names.append(name)
    return names


def unrun_names(output: str) -> list[str]:
    """Имена из «выбрано, не прогнано»: судятся кодом выхода, а не красной проверкой."""
    return [name for match in UNRUN_LINE.finditer(output) for name in match.group(1).split(", ")]


def heavy_seconds(output: str):
    """Секунды тяжёлой части из строки ворот; нет строки (лёгкий выбор) — None."""
    found = HEAVY_SECS_LINE.findall(output)
    return float(found[-1].replace(",", ".")) if found else None


def refusal(code: int, output: str, reds: list) -> dict:
    """Поля отказа выбора. Код ворот не нуль, а красной проверки нет (беда карантина, сбой судьи
    среза или пула мест) — это «сбой ступени», не «красные»: пустой список красных никому не
    говорит, что чинить. Код и хвост вывода — в запись: журнал слиятеля их не хранит."""
    reason = "красные" if reds else "не прогнано" if unrun_names(output) else "сбой ступени"
    return {"причина": reason, "красные": reds, "ступень": "выбор", "код_ступени": code,
            "хвост": output.splitlines()[-REFUSAL_TAIL_LINES:]}


def run_pre_commit(ctx: Context, where: Path, env: dict, report: Report, *mode: str,
                   yield_now=lambda: False) -> None:
    """Полный pre-commit на дереве ветки; mode «--здесь» — только гейты, которых не судит runner.
    Пульс очереди бьётся всё время прогона, предел — тот же, что у ступени pre-commit на runner."""
    started = last_beat = time.monotonic()
    with tempfile.TemporaryFile("w+", errors="replace") as out:
        gate = subprocess.Popen(["bash", "scripts/pre-commit-gate.sh", *mode], cwd=where, env=env,
                                stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        while gate.poll() is None:
            now = time.monotonic()
            if now - last_beat >= SELECTION_BEAT_SECONDS:
                beat(ctx)
                last_beat = now
            late = now - started > ctx.gates_timeout
            if late or yield_now():
                os.killpg(gate.pid, signal.SIGKILL)
                gate.wait()
                if not late:
                    raise ReleaseWaits()
                report.fields.update(причина="не дошли", ступень="pre-commit", красные=[])
                raise Stop(3, f"pre-commit не дошёл: дольше предела {ctx.gates_timeout} с")
            time.sleep(0.2)
        out.seek(0)
        output = out.read()
    report.fields["ворота_с"] = round(time.monotonic() - started, 1)
    if gate.returncode:
        report.fields.update(причина="красные", ступень="pre-commit", красные=red_names(output))
        say("\n".join(output.splitlines()[-40:]))
        raise Stop(3, "ворота красные")


def pick_checks(where: Path, spans: list, direct: bool = False) -> list[str]:
    """Имена проверок, задетых правками всех диапазонов, — одним вызовом select-checks.py с
    диапазонами: порядок gates.sh выходит сам, а узкие правила (ключи файла ключей, строки
    объявлений gates.sh) видят дифф, которого у списка файлов нет. LookupError — выбор не получен."""
    names, readers, _ = pick_with_readers(where, spans, direct)
    for line in readers:
        say(line)
    return names


@timed("выбор")
def pick_with_readers(where: Path, spans: list, direct: bool = False) -> tuple[list[str], list[str], set | None]:
    """Выбор pick_checks, строки «читатели:» — файлы, которые выбор отдал полному прогону, — и
    имена их читателей. None: строки имён к каждому отказу нет (выбор старого вида) — читателей
    не назвать."""
    files = []
    for span in spans:
        proc = git(where, "diff", "--name-only", "-z", span)
        if proc.returncode:
            raise LookupError(proc.stderr.strip())
        files += [path for path in proc.stdout.split("\0") if path]
    if not files:
        return [], [], set()
    picked = subprocess.run([sys.executable, str(HERE / "select-checks.py"), "--корень", str(where),
                             "--имена", "--читатели-имена",
                             *(arg for span in spans for arg in ("--диапазон", span)),
                             *(["--прямые"] if direct else [])],
                            capture_output=True, text=True, errors="replace")
    if picked.returncode:
        raise LookupError(picked.stderr.strip())
    refusals = reader_lines(picked.stderr)
    unread = [line for line in refusals if line.startswith("читатели:")]
    named = [line for line in picked.stderr.splitlines() if line.startswith("читатели-имена:")]
    readers = None if len(named) < len(unread) else {
        n for line in named for n in line.split(" — ", 1)[1].split("|") if n}
    return [n for n in picked.stdout.strip().split("|") if n], refusals, readers


def reader_lines(text: str) -> list[str]:
    """Чего выбор не взял: «читатели:» — отказ правила «читает файл», «не прогнано, тяжёлые» — пробы
    задетого предмета, которых очередь не гонит. Остальной stderr выбора — шум."""
    return [line for line in text.splitlines() if line.startswith(("читатели:", select_checks.UNRUN_HEAVY))]


def heavy_flag(heavy: set, names: list) -> str:
    """Тяжёлая проба без --всё не идёт, а итог говорит «зелёных 0»: --всё — когда выбрана хоть одна."""
    flag = "--всё" if heavy.intersection(names) else ""
    return flag


def slot_command(where: Path, names: list, marker: Path, log: Path, package: PackageAt | None) -> tuple[list, dict]:
    """Что исполнить в месте пула и добавка к среде. Без package — прежний вызов gates.sh (legacy).
    С package — judge-slice.sh: дерево ветки и вид пакета на названном коммите, как у поезда; проверки из
    `живое:` (gates-live.yaml) судят машину и в дереве среза краснели бы ложно — они идут вторым
    вызовом gates.sh в живом окружении, как train_live у поезда."""
    gates_text = (where / "scripts/gates.sh").read_text(encoding="utf-8")
    heavy = select_checks.heavy_names(gates_text)
    if package is None:
        return ["bash", "-c", ': > "$0"; exec bash scripts/gates.sh --только "$1" $2', str(marker),
                "|".join(names), heavy_flag(heavy, names)], {}
    try:
        live = select_checks.live_names(where, {c.name for c in select_checks.parse_checks(gates_text)})
    except LookupError as error:
        raise Stop(3, f"живое не разобрано: {error}")
    sliced = [n for n in names if n not in live]
    living = [n for n in names if n in live]
    sha = package.sha or rev(package.repo, "HEAD")
    if sha is None:
        raise Stop(3, "у пакета нет HEAD — вид пакета для судьи среза не собрать")
    script = ('rc=0; : > "$0"\n'
              'if [ -n "$1" ]; then bash "$5" --дерево "$PWD" --пакет-sha "$6" --журнал "$7" --имена "$1" $2 || rc=$?; fi\n'
              'if [ -n "$3" ]; then bash scripts/gates.sh --только "$3" $4 || rc=$?; fi\n'
              'exit $rc')
    command = ["bash", "-c", script, str(marker), "|".join(sliced),
               heavy_flag(heavy, sliced), "|".join(living), heavy_flag(heavy, living),
               str(HERE / "judge-slice.sh"), sha, str(log.with_name("журнал-ворот"))]
    return command, {"JUDGE_PACKAGE_REPO": str(package.repo), "JUDGE_VIEW_PARENT": str(log.parent)}


def run_in_slot(where: Path, names: list, env: dict, project: Path,
                heartbeat=lambda: None, yield_now=lambda: False,
                package: PackageAt | None = None) -> tuple[int, str, float]:
    """`gates.sh --только <имена>` (или судья среза, если назван package) в месте очереди пула.
    Возврат: код, вывод, секунды от получения места (ожидание места — не прогон). yield_now — знак
    «выпуск ждёт»: пачка в выборе или в ожидании места иначе держала бы поезд 12–40 мин."""
    # Потолок — из master (проекта): ветка не поднимает его себе своим release-train.yaml.
    ceiling = selection_ceiling(project) * 60
    # Второй прогон спекулятивной пачки ждёт общее место недолго: места нет — идёт без него, не стоит.
    place_wait = getattr(_local, "slot_wait", None) or ceiling
    with tempfile.TemporaryDirectory(prefix="mq-slot-") as tmp:
        marker, log = Path(tmp, "место"), Path(tmp, "вывод")
        inner, extra_env = slot_command(where, names, marker, log, package)
        command = ["bash", "scripts/heavy-slot.sh", "--не-дольше", str(int(place_wait) or 1), "--место-очереди", "--", *inner]
        with log.open("w") as out:
            proc = subprocess.Popen(command, cwd=where, env={**env, **extra_env}, start_new_session=True,
                                    stdout=out, stderr=subprocess.STDOUT)
        began = last_beat = time.monotonic()
        acquired = None
        while proc.poll() is None:
            now = time.monotonic()
            if now - last_beat >= SELECTION_BEAT_SECONDS:
                heartbeat()
                last_beat = now
            if yield_now():
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise ReleaseWaits()
            if acquired is None and marker.exists():
                acquired = now
            if (acquired or began + ceiling) + ceiling < now:
                os.killpg(proc.pid, signal.SIGKILL)  # потолок
                proc.wait()
                raise Stop(3, f"ворота выбора не дошли: дольше потолка {ceiling / 60:g} мин")
            time.sleep(0.2)
        # Прогон короче шага опроса: метку место поставило, а цикл её не застал — секунды без ожидания.
        if acquired is None and marker.exists():
            acquired = time.monotonic() - (time.time() - marker.stat().st_mtime)
        output = log.read_text(encoding="utf-8", errors="replace")
    return proc.returncode, output, round(time.monotonic() - (acquired or began), 1)


def run_selection(where: Path, spans: list, env: dict, report: Report, project: Path,
                  heartbeat=lambda: None, picked: list | None = None,
                  yield_now=lambda: False, package: PackageAt | None = None, direct: bool = False) -> None:
    """Проверки gates.sh, задетые файлами диапазонов spans, в том же дереве (picked — уже названные
    имена: выбор не считается второй раз).
    Пустой выбор gates.sh не зовёт: `--только ""` боевой gates.sh не принимает."""
    try:
        names = pick_checks(where, spans, direct) if picked is None else picked
    except LookupError as error:
        report.fields.update(причина="нет выбора", ступень="выбор")
        raise Stop(3, f"выбор проверок не получен: {error}")
    report.fields["выбор"] = names
    if not names:
        return
    try:
        returncode, output, report.fields["выбор_с"] = run_in_slot(where, names, env, project, heartbeat, yield_now, package)
        report.fields["тяжёлых_с"] = heavy_seconds(output)
    except Stop:
        report.fields.update(причина="не дошли", красные=[], ступень="выбор")
        raise
    if returncode:
        say("\n".join(output.splitlines()[-40:]))
        unrun = unrun_names(output)
        # Не прогнанное — не красная проверка: на master его не гонять (его там тоже не прогонят)
        # и под «красны на master» не прощать.
        reds = [n for n in red_names(output) if n not in unrun]
        report.fields.update(refusal(returncode, output, reds))
        if unrun:
            report.fields["не_прогнано"] = unrun
        raise Stop(3, "ворота красные")
    # Код 0 при строках «ПЛОХО» — красные, что простил карантин; их судит judge_quarantined.
    report.fields["под_карантином"] = red_names(output)


# Итог проверки на самом master — {имя: {"sha", "красна"}} в LOG_DIR. Красная на master
# красна у любой ветки: соло-повтор её красной (gates_check.sh, HARNESS_GATES_NO_RECHECK) только
# удваивает прогон. 21.11.2026 master был красен по 5 проверкам с 14:47, и каждая подача
# гнала общий прогон и соло каждой — выбор_с 3286 с на подачу.
def master_memory_file(ctx: Context) -> Path:
    return ctx.log_dir / "mq-master-red.json"


def master_verdicts(ctx: Context, where: Path) -> dict:
    """Запомненные итоги, чьих файлов master с узнавания не трогал: выбор очереди по диапазону
    узнавание..master их не называет. Якорь живых — нынешний master. where стоит на base цепочки."""
    try:
        memory = json.loads(master_memory_file(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        memory = {}
    master = rev(ctx.project, "master")
    # Перенос на новый sha срок не продлевает: «когда» — час узнавания, а не переноса.
    memory = {name: v for name, v in memory.items()
              if time.time() - v.get("когда", 0) <= ctx.master_memory_ttl}
    kept = {}
    for anchor in {v["sha"] for v in memory.values()}:
        try:
            touched, _, reader_names = pick_with_readers(where, [f"{anchor}..{master}"])
        except LookupError:  # файл пережил историю (коммит узнавания пропал) — итог не сверить
            continue
        # Файл «судит полный прогон» выбор не раскрывает: пустой выбор — не «не тронут»
        # (03.12: починка в owner-senders.yaml, «красна» жила 7,2 ч). Сбрасываются итоги читателей
        # задетого файла; не назвал их выбор — все итоги якоря узнаются заново. Проверки вне
        # выбора (вне_выбора) в читателях не числятся: их итог
        # переносится.
        if reader_names is None:
            continue
        stale = set(touched) | reader_names
        kept.update({name: {"sha": master, "красна": v["красна"], "когда": v["когда"]}
                     for name, v in memory.items() if v["sha"] == anchor and name not in stale})
    return kept


def learn_master(ctx: Context, where: Path, env: dict, report: Report, known: dict) -> list:
    """Красные выбора с неизвестным итогом на master — один прогон на дереве master без соло
    (ложная красная master только строже: флейк ветки тогда красный). Возврат — красные выбора,
    красные и на master."""
    reds = [n for n in report.fields["красные"] if n in report.fields["выбор"]]
    unknown = [n for n in reds if n not in known]
    if unknown:
        git(where, "read-tree", "--reset", "-u", "master")
        output, rest = master_on_runner(ctx, where, env, unknown)
        if rest:
            output += run_in_slot(where, rest, {**env, "HARNESS_GATES_NO_RECHECK": "|".join(rest),
                                                "HARNESS_GATE_RANGE": "master..master"}, ctx.project,
                                  lambda: beat(ctx), package=ctx.slot_package)[1]
        master_reds, unrun = red_names(output), unrun_names(output)
        # Не прогнанное на master (имя ему незнакомо) — итога нет: «красна на master» прощала бы
        # его каждой ветке.
        known = {**known, **{n: {"sha": rev(ctx.project, "master"), "красна": n in master_reds,
                                 "когда": time.time()} for n in unknown if n not in unrun}}
    with STATE_LOCK:
        master_memory_file(ctx).write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
    return [n for n in reds if n in known and known[n]["красна"]]


def remember_red_tip(ctx: Context, tip: str, names: list) -> None:
    """Красные master на вершине ветки «не хуже master» — тот же итог: ветка сливается с ними.
    Без записи слияние, тронувшее файлы красной, сбрасывало бы память master, и дежурный гасил
    бы тревогу над всё ещё красным master. Срок — от узнавания, как у переноса."""
    with STATE_LOCK:
        try:
            memory = json.loads(master_memory_file(ctx).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            memory = {}
        memory.update({name: {"sha": tip, "красна": True,
                              "когда": (memory.get(name) or {}).get("когда", time.time())} for name in names})
        master_memory_file(ctx).write_text(json.dumps(memory, ensure_ascii=False), encoding="utf-8")


def judge_quarantined(ctx: Context, where: Path, env: dict, report: Report, known: dict) -> None:
    """Красные, что простил карантин ворот ветки, судятся, как поезд судит типовую копию: у копии
    карантина нет. Зелёная на master (и когда запись принесла сама ветка) — новая красная, ветка
    возвращается с её именем; красная и на master — не новая."""
    held = report.fields.pop("под_карантином", [])
    if not held:
        return
    report.fields["красные"] = held
    report.fields["красны_на_master"] = learn_master(ctx, where, env, report, known)
    new = [n for n in held if n not in report.fields["красны_на_master"]]
    report.fields["красные"] = new
    if new:
        report.fields.update(причина="красные", ступень="выбор")
        raise Stop(3, f"ворота красные: под карантином, а на master зелёные — {', '.join(new)}")


# ───────────────────────────── ворота на втором сервере ─────────────────────────────
# Клиент runner — scripts/remote-run.py: ssh и отправка версий живут там, здесь только вызов
# клиента и разбор его итога (спека §8). Дверь закрыта (REMOTE_RUNNER пуст) — ничего из этого
# не вызывается, поля «машина» нет.

RUNNER_CLIENT = HERE / "remote-run.py"
CLIENT_UNAVAILABLE = 10
CLIENT_LIMIT = 11
RUNNER_BEAT_SECONDS = 30
# Тень отправляет задание параллельно здешним воротам; сверх них очередь ждёт отправку не дольше.
SHADOW_SEND_WAIT_SECONDS = 120
SHADOW_JUDGE_WAIT_SECONDS = 30


class Plan(NamedTuple):
    names: list   # проверки выбора целиком
    here: list    # из них идущие здесь (runner.yaml → здесь)
    stages: list  # ступени задания: что уходит на runner


class ClientCall:
    """Запущенный remote-run.py; вывод — во временных файлах, чтобы опрос не упирался в канал."""

    def __init__(self, *args: str, stdin: bool = False, env: dict | None = None):
        self.out, self.err = tempfile.TemporaryFile("w+"), tempfile.TemporaryFile("w+")
        self.proc = subprocess.Popen([sys.executable, str(RUNNER_CLIENT), *args], text=True,
                                     stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                     stdout=self.out, stderr=self.err, env=env)
        self.finished = False

    def result(self) -> tuple[int, str, str]:
        texts = []
        for fh in (self.out, self.err):
            fh.seek(0)
            texts.append(fh.read())
            fh.close()
        return self.proc.returncode, texts[0], texts[1]


def runner_here_names() -> list:
    """Проверки, что идут здесь, а не на runner: runner.yaml → здесь и живое gates-live.yaml.
    Живые судят эту машину: в коробке они зелёные вхолостую (10.12: «журналы: диск» здесь
    refused, на runner зелёный). LookupError (живое не разобрано, имя вне gates.sh) не гасится:
    список «здесь» без живых — молчаливая дыра; remote_plan ловит его так же, как ошибку выбора."""
    path = HERE.parent / "harness" / "config" / "runner.yaml"
    try:
        listed = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("здесь") or []
    except OSError:
        listed = []
    gates_text = (HERE / "gates.sh").read_text(encoding="utf-8")
    live = select_checks.live_names(HERE.parent, {c.name for c in select_checks.parse_checks(gates_text)})
    return list(dict.fromkeys([*listed, *sorted(live)]))


def remote_plan(ctx: Context, where: Path, spans: list, same: str) -> Plan | None:
    """Что отправить на runner; None — отправлять нечего или выбор не получен (тогда всё идёт
    нынешним путём, и он сам скажет про выбор на своём месте)."""
    try:
        names = pick_checks(where, spans, direct_only(ctx))
        here_names = runner_here_names()
    except LookupError:
        return None
    here = [n for n in names if n in here_names]
    there = [n for n in names if n not in here]
    stages = [] if same else [{"имя": "pre-commit", "потолок_с": ctx.gates_timeout}]
    if there:
        stages.append({"имя": "выбор", "имена": there,
                       "потолок_с": int(selection_ceiling(ctx.project) * 60) or 1})
    return Plan(names, here, stages) if stages else None


def gates_args(where: Path, base: str, tip: str, package_sha: str) -> list:
    """Доводы `remote-run.py ворота`: основа — HEAD временного дерева, предмет — вершина ветки,
    пакет — каким он станет после слияния (package_view)."""
    return ["ворота", "--основа", rev(where, "HEAD") or "", "--предмет", tip, "--база", base,
            "--пакет", package_sha]


def judged_slot(ctx: Context, report: Report) -> PackageAt | None:
    """Пакет для судьи среза — тот, что назван в отчёте прогона; None — судья «legacy»."""
    return ctx.slot_package and ctx.slot_package._replace(sha=report.fields["пакет_судили"])


def await_client(ctx: Context, call: ClientCall, yield_now=lambda: False) -> tuple[int, str, str]:
    """Ждать клиента, пока слиятель жив для подачи: пульс бьётся и во время опроса runner.
    yield_now — знак «выпуск ждёт»: выбор на runner идёт до 40 мин, и без уступки здесь поезд
    отказывал по пределу ожидания замка (15.12)."""
    beaten = 0.0
    while True:
        if time.monotonic() - beaten >= RUNNER_BEAT_SECONDS:
            beat(ctx)
            beaten = time.monotonic()
        if yield_now():
            stop_client(call)
            raise ReleaseWaits()
        try:
            call.proc.wait(timeout=POLL_SECONDS)
            return call.result()
        except subprocess.TimeoutExpired:
            continue


def stop_client(call: ClientCall) -> None:
    call.proc.kill()
    call.proc.wait()
    call.result()


def say_tail(text: str) -> None:
    say("\n".join(text.splitlines()[-40:]))


def say_unavailable(code: int, stderr: str) -> None:
    """Уход на здешний прогон НЕ молча: строку причины печатает клиент, прочее вышедшее — мы."""
    lines = [x for x in stderr.splitlines() if x.startswith("runner недоступен")]
    if lines:
        say(lines[-1])
    elif code != CLIENT_UNAVAILABLE:  # код 10 без строки — дверь закрыта в паспорте, не сбой
        say(f"runner недоступен: клиент вышел с кодом {code} — прогон локально")


def read_log(folder: Path, step: str) -> str:
    path = folder / f"вывод-{step}.log"
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def master_on_runner(ctx: Context, where: Path, env: dict, names: list) -> tuple[str, list]:
    """Сверка красных на master — на runner, если в RUNNER_KINDS слово «master»: основа, предмет и база —
    master. Имена «здесь» и отказ клиента остаются здешнему прогону. Возврат — (вывод runner, имена здесь)."""
    if not (ctx.runner_address and "master" in ctx.runner_kinds):
        return "", names
    try:
        here = set(runner_here_names())
    except LookupError:
        return "", names
    there = [n for n in names if n not in here]
    if not there:
        return "", names
    master = rev(where, "master") or ""
    stages = [{"имя": "выбор", "имена": there, "потолок_с": int(selection_ceiling(ctx.project) * 60) or 1}]
    with tempfile.TemporaryDirectory(prefix="mq-runner-master-") as out:
        call = ClientCall("ворота", "--основа", master, "--предмет", master, "--база", master,
                          "--ступени", json.dumps(stages, ensure_ascii=False), "--итог-в", out,
                          env=runner_client_env(ctx, {**env, "HARNESS_GATE_RANGE": f"{master}..{master}"}))
        code, _, stderr = await_client(ctx, call)
        if code != 0:
            say_unavailable(code, stderr)
            return "", names
        return read_log(Path(out), "выбор"), [n for n in names if n in here]


def runner_pre_commit(report: Report, same: str, steps: dict, folder: Path) -> None:
    if same:
        report.fields["ворота_с"] = 0
        report.fields["ворота"] = f"то же дерево {same[:8]}"
        return
    pre = steps.get("pre-commit") or {}
    report.fields["ворота_с"] = round(pre.get("секунд", 0), 1)
    if pre.get("код"):
        text = read_log(folder, "pre-commit")
        say_tail(text)
        report.fields.update(причина="красные", ступень="pre-commit", красные=red_names(text))
        raise Stop(3, "ворота красные")


def runner_selection(report: Report, plan: Plan, steps: dict, folder: Path, here: tuple) -> None:
    """Выбор: красные runner и здешней части вместе; секунды — от взятия места, дольшая из частей."""
    scratch, here_stop = here
    report.fields["выбор"] = plan.names
    sel = steps.get("выбор") or {}
    seconds = [max(sel.get("секунд", 0) - sel.get("ждал_места_с", 0), 0)] if sel else []
    seconds += [scratch.fields["выбор_с"]] if scratch.fields["выбор_с"] is not None else []
    report.fields["выбор_с"] = round(max(seconds), 1) if seconds else None
    reds, text = [], ""
    if sel.get("код"):
        text = read_log(folder, "выбор")
        say_tail(text)
        reds = red_names(text)
    if here_stop and scratch.fields.get("причина") == "не дошли" and not sel.get("код"):
        report.fields.update(причина="не дошли", красные=[], ступень="выбор")
        raise here_stop
    if sel.get("код") or here_stop:
        reds += scratch.fields["красные"] if here_stop else []
        text = "\n".join([text, *scratch.fields.get("хвост", [])])
        code = sel.get("код") or scratch.fields.get("код_ступени")
        report.fields.update(refusal(code, text, list(dict.fromkeys(reds))))
        raise Stop(3, "ворота красные")
    held = red_names(read_log(folder, "выбор")) + scratch.fields.get("под_карантином", [])
    report.fields["под_карантином"] = list(dict.fromkeys(held))


def run_here_part(ctx: Context, where: Path, env: dict, spans: list, plan: Plan, yield_now,
                  package: PackageAt | None) -> tuple:
    """Имена «здесь» гонятся локально, пока runner считает остальное. Возврат — (отчёт части, Stop|None)."""
    scratch = Report("-")
    if not plan.here:
        return scratch, None
    try:
        run_selection(where, spans, env, scratch, ctx.project, lambda: beat(ctx), plan.here,
                      yield_now, package)
    except Stop as stop:
        return scratch, stop
    return scratch, None


def release_running(ctx: Context) -> bool:
    """Идёт выпуск: живая метка lib/release_mark.sh — та же, по которой делит места пул heavy-slot."""
    done = subprocess.run(["bash", "-c", '. "$1"; release_mark_owner', "_", str(HERE / "lib" / "release_mark.sh")],
                          env={**os.environ, "LOG_DIR": str(ctx.log_dir)}, capture_output=True)
    return done.returncode == 0


def runner_client_env(ctx: Context, env: dict) -> dict:
    """Пока идёт выпуск, задание очереди на runner берёт меньшую долю потоков ворот: поезд и очередь
    делят ядра runner, и поровну обе идут дольше (16.12: проверка в 1,38 раза дольше при двух
    заданиях сразу). Без выпуска доли нет — очередь берёт всё. Доля — среда HARNESS_*: другую
    коробка из задания не примет."""
    if not ctx.runner_jobs_in_release or not release_running(ctx):
        return env
    return {**env, "HARNESS_GATES_JOBS": ctx.runner_jobs_in_release}


def judge_on_runner(ctx: Context, where: Path, env: dict, base: str, tip: str, same: str, spans: list,
                    report: Report, known: dict, plan: Plan) -> None:
    """Вердикт — с runner (RUNNER_KINDS). Недоступен — здешний путь; предел (код 11) — «не дошли»
    без здешнего перегона: он удвоил бы потолок."""
    with tempfile.TemporaryDirectory(prefix="mq-runner-out-") as out:
        call = ClientCall(*gates_args(where, base, tip, report.fields["пакет_судили"]), "--ступени",
                          json.dumps(plan.stages, ensure_ascii=False), "--итог-в", out,
                          env=runner_client_env(ctx, env))
        yield_now = lambda: release_waits(ctx) or cancelled()  # noqa: E731
        try:
            # Гейты runner.yaml → здесь_pre_commit коробка пропускает, а коммит в ветке помощника их
            # не гонит (лёгкий путь pre-commit-gate.sh): их единственный судья — этот зов.
            if not same:
                run_pre_commit(ctx, where, env, report, "--здесь", yield_now=yield_now)
            here = run_here_part(ctx, where, env, spans, plan, yield_now, judged_slot(ctx, report))
        except (ReleaseWaits, Stop):
            stop_client(call)
            raise
        code, stdout, stderr = await_client(ctx, call, yield_now)
        try:
            answer = json.loads(stdout) if code in (0, CLIENT_LIMIT) else None
        except ValueError:
            answer = None
        if answer is None:
            say_unavailable(code, stderr)
            return judge_locally(ctx, where, env, same, spans, report, known, plan.names)
        report.fields["машина"] = "runner"
        if code == CLIENT_LIMIT:
            report.fields.update(причина="не дошли", красные=[], ступень="выбор")
            raise Stop(3, "ворота не дошли: потолок runner вышел")
        steps = {step["имя"]: step for step in answer.get("ступени", [])}
        runner_pre_commit(report, same, steps, Path(out))
        try:
            runner_selection(report, plan, steps, Path(out), here)
        except Stop:
            report.fields["красны_на_master"] = learn_master(ctx, where, env, report, known)
            raise
        judge_quarantined(ctx, where, env, report, known)


def shadow_verdict(report: Report, code: int) -> dict:
    """Здешний вердикт для пары тени; пусто — пара не нужна (код не 0 и не 3)."""
    if code not in (0, 3):
        return {}
    return {"код": code, **{k: report.fields.get(k) for k in ("ступень", "красные", "выбор")}}


def feed_shadow(call: ClientCall, *lines) -> None:
    """Клиенту тени — строки stdin JSON: сначала ступени задания (пусто — отправлять нечего), затем
    здешний вердикт. Ступени приходят раньше вердикта: отправка версий идёт, пока здешние ворота
    ещё считают; после вердикта stdin закрывается."""
    try:
        for line in lines:
            call.proc.stdin.write(json.dumps(line, ensure_ascii=False) + "\n")
        call.proc.stdin.flush()
    except BrokenPipeError:
        pass


def wait_shadow(call: ClientCall) -> None:
    """Остаток отправки: ворота ждут её не дольше SHADOW_SEND_WAIT_SECONDS, итог runner — никогда."""
    call.finished = True
    try:
        call.proc.stdin.close()
    except BrokenPipeError:
        pass
    try:
        call.proc.wait(timeout=SHADOW_SEND_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        return
    code, _, stderr = call.result()
    if code == CLIENT_UNAVAILABLE:
        say_unavailable(code, stderr)


def start_shadow(ctx: Context, where: Path, base: str, tip: str, env: dict,
                 package_sha: str) -> ClientCall | None:
    """Клиент тени стартует как можно раньше: отправка версий идёт, пока ворота считаются здесь.
    env — среда здешних ворот: из неё задание берёт трейлеры и диапазон, иначе pre-commit
    коробки судит другой предмет."""
    if not (ctx.runner_address and "ворота" in ctx.runner_shadow and "ворота" not in ctx.runner_kinds):
        return None
    return ClientCall(*gates_args(where, base, tip, package_sha), "--тень", stdin=True, env=env)


def abandon_shadow(call: ClientCall) -> None:
    """Ворота не дошли до тени (дерево не развёрнуто, сбой): пары не будет, клиент не должен висеть."""
    if not call.finished:
        feed_shadow(call, [], {})
        wait_shadow(call)


def judge_shadowed(ctx: Context, where: Path, env: dict, same: str, spans: list, report: Report,
                   known: dict, call: ClientCall, plan: Plan | None) -> None:
    """Тень: задание уходит на runner, здешние ворота идут как обычно и решают; runner не ждём."""
    feed_shadow(call, plan.stages if plan else [])
    verdict = {}
    try:
        try:
            judge_locally(ctx, where, env, same, spans, report, known, plan and plan.names)
        except Stop as stop:
            verdict = shadow_verdict(report, stop.code)
            raise
        verdict = shadow_verdict(report, 0)
    finally:
        feed_shadow(call, verdict)
        wait_shadow(call)


def start_settling(ctx: Context) -> ClientCall | None:
    """Начало цикла очереди: законченные пары тени судит клиент, параллельно воротам."""
    return ClientCall("тень-сверить", "--до", str(time.time())) if ctx.runner_address else None


def finish_settling(call: ClientCall | None) -> None:
    """Конец цикла: недолго ждём судью, дольше — он доделает сам (пары ждут следующего цикла)."""
    if call is None:
        return
    try:
        call.proc.wait(timeout=SHADOW_JUDGE_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        return
    call.result()


def judge_locally(ctx: Context, where: Path, env: dict, same: str, spans: list, report: Report,
                  known: dict, picked: list | None = None) -> None:
    """Нынешний путь: pre-commit (если дерево не судил хук), затем выбор здесь."""
    if same:
        report.fields["ворота_с"] = 0
        report.fields["ворота"] = f"то же дерево {same[:8]}"
    else:
        run_pre_commit(ctx, where, env, report)
    # Диапазон от master, на который сделан rebase: master идёт вперёд за время ворот, и чужие
    # коммиты иначе попадали бы в выбор ветки.
    try:
        run_selection(where, spans, env, report, ctx.project, lambda: beat(ctx), picked,
                      lambda: release_waits(ctx) or cancelled(), judged_slot(ctx, report), direct_only(ctx))
    except Stop:
        report.fields["красны_на_master"] = learn_master(ctx, where, env, report, known)
        raise
    judge_quarantined(ctx, where, env, report, known)


def judge_in_tree(ctx: Context, where: Path, env: dict, base: str, tip: str, same: str, spans: list,
                  report: Report, known: dict, shadow: ClientCall | None) -> None:
    """Кто судит ворота: runner (RUNNER_KINDS), тень (shadow — клиент уже запущен) или только здесь."""
    on_runner = bool(ctx.runner_address) and "ворота" in ctx.runner_kinds
    plan = remote_plan(ctx, where, spans, same) if on_runner or shadow else None
    if plan and on_runner:
        judge_on_runner(ctx, where, env, base, tip, same, spans, report, known, plan)
    elif shadow:
        judge_shadowed(ctx, where, env, same, spans, report, known, shadow, plan)
    else:
        judge_locally(ctx, where, env, same, spans, report, known)


def carried_to_package(changes: list[tuple[str, str]]) -> list[str]:
    # «Живые» файлы сверка не несёт, но в пакете они лежат образцом (queue.yaml) — след в них тоже след.
    return [path for status, path in changes if status != "D" and compare.место_в_пакете(path)]


def trace_judge(ctx: Context, where: Path) -> list[str]:
    """Судья следов установки — от механизма (HERE), не из дерева ветки: ветка не освободит себя
    своим судьёй. Список файлов от корня where он читает со stdin."""
    return [sys.executable, str(HERE / "check-public-clean.py"), "--файлы", str(where),
            "--проект", str(ctx.project), "--пакет", str(ctx.package)]


def judge_traces(ctx: Context, where: Path, base: str, tip: str, report: Report) -> None:
    """Следы установки в файлах, что ветка несёт в пакет: тот же судья, что замок 6 поезда.
    Левее поезда: грязь в пакете иначе отказывала бы выпуску каждый круг."""
    carried = carried_to_package(branch_changes(ctx, base, tip))
    if not carried:
        return
    judge = subprocess.run(trace_judge(ctx, where), input="\n".join(carried), capture_output=True,
                           text=True, timeout=300)
    if judge.returncode:
        report.fields.update(причина="следы установки", ступень="следы")
        raise Stop(3, "ворота: следы установки в файлах, что едут в пакет:\n"
                      + (judge.stdout + judge.stderr).strip())


@timed("ворота")
def run_gates(ctx: Context, base: str, tip: str, report: Report, spans: list | None = None) -> None:
    """Ворота на вершине ветки во временном дереве: pre-commit-gate, затем выбор по файлам
    диапазонов spans (по умолчанию — ветки, base..tip). Зелёная запись хука на то же дерево
    против текущего master снимает только pre-commit: выбор хук не гонял. Дерево снимается всегда."""
    ctx.refresh_runner_keys()
    beat(ctx)
    same = checked_tree(ctx, tip)
    report.fields["дерево"] = rev(ctx.project, f"{tip}^{{tree}}") or ""
    if ctx.slot_package or ctx.runner_address:
        report.fields["пакет_судили"] = package_view(ctx, base, tip)
        with STATE_LOCK:
            ctx.judged_packages[report.fields["дерево"]] = report.fields["пакет_судили"]
    if ctx.runner_address:
        report.fields["машина"] = "локально"
    with STATE_LOCK:
        number = next(_tree_numbers)
    where = ctx.mq_dir / f"mq-{os.getpid()}-{int(time.time())}-{number}"
    # Не текущий master: гейты pre-commit судят индекс против HEAD, и карточка, записанная
    # в master за время ворот, иначе выглядит потерянной пачкой.
    with TREE_LOCK:
        proc = git(ctx.project, "worktree", "add", "--detach", str(where), base)  # HEAD — base цепочки
    if proc.returncode:
        raise Stop(6, f"временное дерево не создано: {proc.stderr.strip()}")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    env.update(gate_env(ctx.project, base, tip))
    shadow = start_shadow(ctx, where, base, tip, env, report.fields["пакет_судили"])
    try:
        known = master_verdicts(ctx, where)
        checkout = git(where, "read-tree", "--reset", "-u", tip)
        if checkout.returncode:
            report.fields.update(причина="не развёрнута", ступень="pre-commit")
            raise Stop(3, f"ворота не запущены: ветка не развёрнута во временном дереве: "
                          f"{checkout.stderr.strip()}")
        judge_traces(ctx, where, base, tip, report)
        env["HARNESS_GATES_NO_RECHECK"] = "|".join(n for n, v in known.items() if v["красна"])
        judge_in_tree(ctx, where, env, base, tip, same, spans or [f"{base}..{tip}"], report, known, shadow)
    finally:
        if shadow:
            abandon_shadow(shadow)
        with TREE_LOCK:
            git(ctx.project, "worktree", "remove", "--force", str(where))
        beat(ctx)


def branch_changes(ctx: Context, base: str, tip: str) -> list[tuple[str, str]]:
    """[(статус, путь)] отличий вершины ветки от base — вершины цепочки под ней."""
    raw = git(ctx.project, "diff", "--name-status", "--no-renames", "-z", base, tip).stdout
    tokens = [t for t in raw.split("\0") if t]
    return list(zip(tokens[0::2], tokens[1::2]))


def contents_equal(compare, path: str, left: bytes | None, right: bytes | None) -> bool:
    if left is None or right is None:
        return left is right
    return compare.сравнимое(path, left) == compare.сравнимое(path, right)


def package_targets(ctx: Context, changes: list[tuple[str, str]]) -> list[tuple[str, str, Path]]:
    """[(статус, путь, цель)] изменений, у которых есть место в пакете и которые не живые."""
    skills = compare.скилы_наборов(ctx.package) if ctx.package.is_dir() else set()
    placed = ((status, path, compare.место_в_пакете(path)) for status, path in changes)
    return [(status, path, ctx.package / inside) for status, path, inside in placed
            if inside is not None and not compare.живой(path, skills)]


@timed("пакет")
def package_plan(ctx: Context, tip: str, changes: list[tuple[str, str]],
                 onto: str = "master") -> tuple[list, list]:
    """Сверка ДО слияния: (файлы ветки для пакета [(путь, цель)], удалённые в ветке).
    Правка рабочего файла пакета к onto (состоянию до слияния) обязана входить в правку вершины —
    иначе код 7.
    Файл, уже равный вершине, тоже несётся: его положили в пакет руками, и без коммита
    очереди он лежал бы там незакоммиченным."""
    write, deleted, diverged = [], [], []
    for status, path, target in package_targets(ctx, changes):
        if status == "D":
            deleted.append(path)
            continue
        current = target.read_bytes() if target.exists() else None
        wanted = blob(ctx.project, tip, path)
        versions = (blob(ctx.project, onto, path), current, wanted)
        extras = [] if contents_equal(compare, path, current, wanted) else \
            package_extras(path, *(compare.сравнимое(path, v or b"") for v in versions))
        if extras:
            diverged.append((path, target, current, wanted, extras))
        else:
            write.append((path, target))
    if diverged:
        raise Stop(7, diverged_report(diverged))
    return write, deleted


def not_carried(ctx: Context, changes: list[tuple[str, str]]) -> list[str]:
    """«путь: причина» файлов харнеса ветки, которые в пакет не едут. Молчание очереди о них
    читалось бы как «перенесено»: правка стандартов 11 дней не доходила до копий."""
    skills = compare.скилы_наборов(ctx.package) if ctx.package.is_dir() else set()
    reasons = ((path, compare.почему_не_едет(path, skills)) for _, path in changes)
    return [f"{path}: {reason}" for path, reason in reasons if reason]


def package_extras(path: str, master: bytes, package: bytes, tip: bytes) -> list[str]:
    """Что пакет изменил к master, а вершина нет; пусто — вершина включает пакет.
    Помощники вставляют блоки в общий пакет у одних якорей, и порядок вставок у пакета и у
    сведённой вершины разный: равенство байтов отказывало бы в законном слиянии."""
    texts = [v.decode("utf-8", "replace") for v in (master, package, tip)]
    if not path.endswith((".yaml", ".yml")):
        return line_extras(*(t.splitlines() for t in texts))
    # Комментарии YAML разбор теряет — их судят строками, записи — по значению.
    comments = [[l for l in t.splitlines() if l.lstrip().startswith("#")] for t in texts]
    return record_extras(*texts) + line_extras(*comments)


def line_extras(master: list, package: list, tip: list) -> list[str]:
    """Строки, добавленные (+) или удалённые (-) пакетом и не так же в вершине. Счёт без
    выравнивания diff: при другом порядке вставок diff сдвигает общие строки блоков."""
    before, ours, theirs = Counter(master), Counter(package), Counter(tip)
    extras = [f"+ {line}" for line in ((ours - before) - (theirs - before)).elements()]
    return extras + [f"- {line}" for line in ((before - ours) - (before - theirs)).elements()]


ABSENT = object()


def record_extras(master: str, package: str, tip: str) -> list[str]:
    try:
        yaml.safe_load(tip)
    except yaml.YAMLError:
        # Непарсящийся YAML вершины — дело ворот (они до ff красные): сверка до ворот иначе
        # отвечала бы кодом 7 вместо честного кода 3. Строками — чтобы правка пакета, которой
        # нет в вершине, всё равно не затёрлась.
        return line_extras(*(t.splitlines() for t in (master, package, tip)))
    try:
        before, ours, theirs = (records(yaml.safe_load(t)) for t in (master, package, tip))
    except yaml.YAMLError as exc:
        return [f"YAML не разобран: {str(exc).splitlines()[0]}"]
    extras = []
    for key in [k for k in ours if ours[k] != before.get(k, ABSENT)] + \
            [k for k in before if k not in ours]:
        value = ours.get(key, ABSENT)
        if theirs.get(key, ABSENT) != value:
            gone = " (удалена в пакете)" if value is ABSENT else ""
            extras.append(f"запись {' → '.join(key)}{gone}")
    return extras


def records(doc) -> dict:
    """Записи реестра: под ключом верхнего уровня — ключ словаря или элемент списка
    (элемент со словом «файл», как в mechanisms.yaml, — по нему)."""
    found: dict = {}
    for top, value in (doc.items() if isinstance(doc, dict) else [("", doc)]):
        if isinstance(value, dict):
            found.update({(str(top), str(k)): v for k, v in value.items()})
        elif isinstance(value, list):
            found.update({(str(top), record_id(v)): v for v in value})
        else:
            found[(str(top),)] = value
    return found


def record_id(item) -> str:
    if isinstance(item, dict) and "файл" in item:
        return str(item["файл"])
    return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)


def diverged_report(diverged: list) -> str:
    lines = ["в пакете есть правки, которых нет в вершине ветки, ничего не тронуто:"]
    for path, target, current, wanted, extras in diverged:
        lines.append(f"  {path} ↔ {target}")
        lines += [f"    {extra}" for extra in extras[:40]]
        old = (current or b"").decode("utf-8", "replace").splitlines()
        new = (wanted or b"").decode("utf-8", "replace").splitlines()
        lines += list(difflib.unified_diff(old, new, "пакет", "вершина", lineterm=""))[:40]
    return "\n".join(lines)


def merge_under_map_lock(ctx: Context, branch: str) -> subprocess.CompletedProcess:
    """git merge меняет карту основного дерева, значит он её писатель: мимо лока карты другой
    писатель, прочитавший её до слияния, клал поверх старый снимок (22.12, карточка исчезла).
    Чистоту карты под локом сверяет сам git: грязную он не тронет («would be overwritten»)."""
    map_lock = cards.map_lock(cards.lock_path(), ctx.map_lock_wait)
    try:
        with map_lock:
            return git(ctx.project, "merge", "--ff-only", branch)
    except cards.LockBusy:
        say(f"слияние отложено: лок карты занят дольше {ctx.map_lock_wait:g} с")
        raise


@timed("слияние")
def fast_forward(ctx: Context, branch: str) -> bool:
    """True — слито; False — master ушёл (круг заново). Занятый index.lock — повторы.
    Лок карты к commit_dirty_map уже отпущен: он берёт тот же лок сам."""
    for attempt in range(LOCK_RETRY_TIMES + 1):
        proc = merge_under_map_lock(ctx, branch)
        text = proc.stdout + proc.stderr
        if proc.returncode == 0:
            return True
        if "would be overwritten" in text:
            blocking = [line.strip() for line in text.splitlines() if line.startswith("\t")]
            journals = [path for path in blocking if task_journal(path)]
            if not set(blocking) - set(journals) <= set(cards.MAP_FILES):
                raise Stop(4, "правки основного дерева мешают слиянию:\n" + text.strip(), blocking)
            # Занятый лок карты пробрасывается: пачка не виновата, run_pack повторит круг без ворот.
            refusal = commit_dirty_map(ctx, branch) or commit_journals(ctx, branch, journals)
            if refusal:
                raise Stop(4, refusal, blocking)
            return False                    # записи легли в master: rebase и круг заново
        if "index.lock" in text and attempt < LOCK_RETRY_TIMES:
            time.sleep(LOCK_RETRY_SECONDS)
            continue
        if "index.lock" in text:
            raise Stop(6, "основное дерево занято (index.lock)")
        if "fast-forward" in text or "diverging" in text.lower():
            return False
        raise Stop(6, f"слияние не удалось: {text.strip()}")
    return False


def shift_paths(project: Path, judged_tip: str, tip: str) -> list[str] | None:
    """Чем сливаемое дерево отличается от уже судимого: сдвиг master, склейки, пересборка.
    Обе стороны — неизменные sha после build_chain: коммит, легший в master позже, сюда не
    попадёт, а ff его не пропустит. None — разность не прочитана, судят полные ворота."""
    proc = git(project, "diff", "--name-only", "-z", judged_tip, tip)
    return [path for path in proc.stdout.split("\0") if path] if proc.returncode == 0 else None


def train_patterns(project: Path, ref: str, key: str) -> list[str]:
    """Шаблоны списка key из release-train.yaml в ref. Пусто — ключа нет, он не список или
    файл не разобран."""
    raw = blob(project, ref, TRAIN)
    try:
        listed = (yaml.safe_load(raw) or {}).get(key) if raw else None
    except (yaml.YAMLError, AttributeError):
        return []
    return [str(pattern) for pattern in listed] if isinstance(listed, list) else []


def rules_moved(project: Path, refs: tuple, shift: list) -> bool:
    """Сдвиг задел сами правила выбора (gates.sh, mechanisms.yaml, судью): судить его выбором по
    старому смыслу нельзя. Список — объединение из base и прошлой вершины: сдвиг, вынесший путь
    из списка и тут же поменявший правило, всё равно виден; ветка так может путь лишь добавить."""
    # Пустой список — правила выбора могли измениться: полный круг.
    groups = [train_patterns(project, ref, "выбор_входы") for ref in refs]
    if not all(groups):
        return True
    return any(fnmatch.fnmatchcase(path, pattern)
               for path in shift for group in groups for pattern in group)


def check_branch_map(where: Path) -> None:
    """Сверка одной карты дерева ветки после rebase — тем же валидатором, что pre-commit:
    склейка двух правок карты может дать дубль id, которого не было ни в одной."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    proc = subprocess.run(["bash", "scripts/pre-commit-gate.sh", "--devmap-only", MAP],
                          cwd=where, env=env, capture_output=True, text=True, errors="replace")
    if proc.returncode:
        say("\n".join((proc.stdout + proc.stderr).splitlines()[-40:]))
        raise Stop(3, "карта ветки после rebase на master красная")


@timed("карта")
def commit_dirty_map(ctx: Context, branch: str) -> str | None:
    """Грязная карта основного — отдельным коммитом, под общим локом писателей карты.
    None — карта чиста или закоммичена; строка — почему не коммитим; лок не дан за
    COMMIT_LOCK_WAIT_SEC — cards.LockBusy (не отказ: круг повторится).

    Писатели карты (строитель проверок, map-from-message и др.) пишут её под локом и
    не всегда коммитят; грязная карта держала очередь кодом 4 (16.11 трижды за час)."""
    dirty = cards.dirty_map_files(ctx.project)
    if not dirty:
        return None
    try:
        with cards.map_lock(cards.lock_path(), ctx.map_lock_wait):
            return commit_map_locked(ctx, branch, dirty)
    except cards.LockBusy:
        say(f"карта не закоммичена: лок карты занят дольше {ctx.map_lock_wait:g} с")
        raise


def commit_map_locked(ctx: Context, branch: str, files: list[str]) -> str | None:
    """Под локом карта на диске не меняется: проверенное и закоммиченное — одни байты.
    Личный индекс от HEAD плюс файлы карты: чужие staged-пути общего индекса не уходят."""
    # Прополка копией проекта, не очереди (HERE): копия в дереве помощника прополола бы чужую карту.
    # Без неё писатели оставляют summary длиннее потолка, и гейт «прополка карты» отказывает коммит.
    # Проект без weed-the-map.py (стенд проб, чужой проект с очередью) карту не полет: гейта прополки там нет.
    if (ctx.project / "scripts" / "weed-the-map.py").exists():
        weed = subprocess.run([sys.executable, str(ctx.project / "scripts" / "weed-the-map.py"), "--прополоть"],
                              cwd=ctx.project, capture_output=True, text=True)
        if weed.returncode:
            tail = (weed.stderr.strip().splitlines() or weed.stdout.strip().splitlines() or ["?"])[-1]
            return f"карта не прополота: {tail}"
        if WEED_DETAILS not in files and git_out(ctx.project, "status", "--porcelain", "--", WEED_DETAILS):
            files = [*files, WEED_DETAILS]
    for path in files:
        refusal = onto_head(ctx.project, path) if path in cards.MAP_FILES else None
        if refusal:
            return refusal
        try:
            cards.parse_map((ctx.project / path).read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            return f"{path} невалидна (yaml.safe_load), не коммичу: {error}"
    return commit_main_files(ctx, branch, files, "карта", (
        f"Карта: записи писателей карты — коммит очереди слияния перед {branch}\n\n"
        f"Писатели карты записали её под локом и не закоммитили; грязная карта\n"
        f"основного дерева мешала слиянию, очередь коммитит её под тем же локом.\n"))


def writer_base(project: Path, path: str) -> str | None:
    """Коммит ревизии файла, от которой писатель читал: из последних ревизий HEAD — ближайшая
    к файлу на диске. Ничья — старшая: спорная строка уйдёт в отказ, а не в молчаливый откат.
    None — писатель читал ревизию HEAD (или файла в HEAD нет): его разница — весь файл."""
    revisions = git_out(project, "log", f"-{WRITER_BASE_DEPTH}", "--format=%H", "HEAD", "--", path).split()
    distances = []
    for sha in revisions:
        added, deleted, *_ = git_out(project, "diff", "--numstat", sha, "--", path).split() or ["0", "0"]
        distances.append(int(added) + int(deleted))
    if not revisions:
        return None
    nearest = max(range(len(revisions)), key=lambda i: (-distances[i], i))
    return revisions[nearest] if nearest else None


def onto_head(project: Path, path: str) -> str | None:
    """Файл карты на диске — разница писателя от ревизии, которую он читал, а не вся карта:
    старый снимок целиком откатил бы коммиты карты, легшие в master после чтения (2e72b0bac
    13.12 откатил c01add559). Трёхстороннее слияние кладёт поверх HEAD только разницу.
    None — файл на диске пересчитан поверх HEAD; строка — отказ с карточками спора."""
    base = writer_base(project, path)
    if base is None:
        return None
    map_file = project / path
    with tempfile.TemporaryDirectory(prefix="mq-map-merge-") as tmp:
        ours, old = Path(tmp) / "head", Path(tmp) / "base"
        ours.write_bytes(blob(project, "HEAD", path) or b"")
        old.write_bytes(blob(project, base, path) or b"")
        merged = git(project, "merge-file", "-p", "-L", "HEAD", "-L", "база", "-L", "писатель",
                     str(ours), str(old), str(map_file), binary=True)
    if merged.returncode < 0 or merged.returncode > 127:
        return f"{path}: слияние с HEAD не удалось (git merge-file, код {merged.returncode})"
    if merged.returncode:
        disputed = conflict_cards(merged.stdout.decode("utf-8", "replace"))
        return (f"карта не закоммичена: {path} писателя спорит с HEAD в карточках "
                f"{', '.join(disputed) or '?'} (база {base[:12]}) — откатила бы master")
    cards.write_map(map_file, merged.stdout)
    say(f"{path}: разница писателей от {base[:12]} положена поверх HEAD")
    return None


def conflict_cards(text: str) -> list[str]:
    """id карточек, в которых стоят метки конфликта: ближайший `id:` выше метки."""
    found, current = [], None
    for line in text.splitlines():
        hit = MAP_ID_LINE.match(line)
        if hit:
            current = hit.group(1)
        elif line.startswith("<<<<<<<") and current and current not in found:
            found.append(current)
    return found


def task_journal(path: str) -> bool:
    """`.tasks/<id>/журнал.md` — только дописывается и сливается union (.gitattributes)."""
    parts = path.split("/")
    return len(parts) == 3 and parts[0] == ".tasks" and parts[2] == "журнал.md"


def commit_journals(ctx: Context, branch: str, files: list[str]) -> str | None:
    """Журналы задач главного дерева, мешающие ff: их записи не теряются — union склеит их с
    записями ветки на rebase (01.12 23:27 такой журнал отказал пачку из 3 веток кодом 4)."""
    return commit_main_files(ctx, branch, files, "запись журналов задач", (
        f"Журналы задач: записи главного дерева — коммит очереди слияния перед {branch}\n\n"
        f"Незакоммиченный журнал задачи мешал слиянию; журнал только дописывается,\n"
        f"union склеит его с записями ветки.\n")) if files else None


def commit_main_files(ctx: Context, branch: str, files: list[str], what: str, message: str) -> str | None:
    """Личный индекс от HEAD плюс файлы с диска: чужие staged-пути общего индекса не уходят."""
    base = rev(ctx.project, "HEAD")
    blobs = {path: git_out(ctx.project, "hash-object", "-w", "--", path) for path in files}
    with tempfile.TemporaryDirectory(prefix="mq-map-") as tmp:
        # Суд хакатона требует трейлер Dev-Map, а механический коммит записей писателей не
        # принадлежит одной карточке: законная дверь check-pipeline с причиной оставляет след в журнале.
        env = {**git_env(), "GIT_INDEX_FILE": os.path.join(tmp, "index"),
               "HARNESS_PIPELINE_FORCE": "1",
               "HARNESS_PIPELINE_WHY": f"очередь слияния: механический коммит {what} перед {branch}",
               # Лёгкий путь pre-commit (карта, архив, подробности, журналы задач): полный набор шёл
               # 8–10 мин, и писатели успевали снова запачкать карту до слияния. Хук берёт ключ, только
               # когда в индексе нет ничего, кроме этих файлов.
               "HARNESS_COMMIT_MAP_ONLY": "1"}
        subprocess.run(["git", "read-tree", base], cwd=ctx.project, env=env, check=True)
        for path, blob_sha in blobs.items():
            subprocess.run(["git", "update-index", "--add", "--cacheinfo",
                            f"100644,{blob_sha},{path}"], cwd=ctx.project, env=env, check=True)
        done = subprocess.run(["bash", str(COMMIT_WRAPPER), "--base", base, "-F", "-"],
                              cwd=ctx.project, env=env, input=message, capture_output=True,
                              text=True)
    if done.returncode:
        tail = (done.stderr.strip().splitlines() or ["?"])[-1]
        return f"{what} не закоммичена (обёртка, код {done.returncode}): {tail}"
    # Общий индекс держит прежний блоб карты: без сброса ff-слияние снова отказало бы.
    for path, blob_sha in blobs.items():
        git(ctx.project, "update-index", "--add", "--cacheinfo", f"100644,{blob_sha},{path}")
    sha = rev(ctx.project, "HEAD")
    ctx.own_commits.add(sha)
    say(f"{what} закоммичена очередью: {sha}")
    return None


def write_atomic(target: Path, data: bytes, executable: bool) -> None:
    """Через временный файл и замену: читатель пакета не увидит половину файла."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".mq-")
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.chmod(temp, 0o755 if executable else 0o644)
    os.replace(temp, target)


def package_message(ctx: Context, branch: str, before: str, tip: str) -> str:
    """Сообщение ветки: заголовок вершины, ниже — прочие коммиты ветки и метка очереди."""
    subjects = git(ctx.project, "log", "--reverse", "--format=%s", f"{before}..{tip}").stdout.splitlines()
    others = [f"- {s}" for s in subjects[:-1]]
    body = (["Коммиты ветки:", *others, ""] if others else []) + [f"Очередь слияния: {branch} {tip[:12]}"]
    return "\n".join([subjects[-1] if subjects else branch, "", *body]) + "\n"


def live_keys_carry(ctx: Context, compare, tip: str) -> list[tuple[Path, bytes]]:
    """[(файл пакета, текст)] — живые настройки, которым в пакете недостаёт верхних ключей вершины.

    Живые настройки (pipeline.yaml и др.) в пакет не переносятся: значения — выбор
    владельца. Но раскладка доносит копиям только ключи пакетной версии, и раздел,
    заведённый лишь у хозяина, копиям не приходит никогда, а код пакета его читает
    (копия sample-27 на 0.15.0: нет «зависимости_шагов» и «читатели_шагов»). Поэтому
    в пакет дописываются только недостающие верхние ключи, значения пакета целы."""
    out = []
    for path in compare.ЖИВЫЕ:
        if not (path.startswith("harness/config/") and path.endswith(".yaml")) \
                or path.endswith("live-check-state.yaml"):
            continue
        source = blob(ctx.project, tip, path)
        target = ctx.package / compare.место_в_пакете(path)
        if source is None or not target.is_file():
            continue
        try:
            text, missing = live_settings.keys_appended(target.read_text(encoding="utf-8"),
                                                        source.decode("utf-8"))
        except (ValueError, yaml.YAMLError) as error:
            say(f"пакетная {path} не дополнена ключами хозяина: {error}")
            continue
        if missing:
            say(f"в пакетную {path} дописаны ключи хозяина: {', '.join(map(str, missing))}")
            out.append((target, text.encode("utf-8")))
    return out


LAYER1_DIR = "harness/self/"
LAYER1_MANIFEST = f"{LAYER1_DIR}MANIFEST.sha256"


def layer1_manifest(package: Path, files: dict) -> bytes:
    """Манифест слоя 1 пакета, поверх которого легли files. Печать эталона (self-seal) откажет,
    если он не сходится со слоем 1; считает его тот же код, что у сборки."""
    with tempfile.TemporaryDirectory(prefix="mq-layer1-") as tmp:
        if (package / LAYER1_DIR).is_dir():
            shutil.copytree(package / LAYER1_DIR, Path(tmp, LAYER1_DIR))
        for inside, (_, data) in files.items():
            if inside.startswith(LAYER1_DIR):
                Path(tmp, inside).parent.mkdir(parents=True, exist_ok=True)
                Path(tmp, inside).write_bytes(data)
        build_public.записать_манифест_слоя1(Path(tmp))
        return Path(tmp, LAYER1_MANIFEST).read_bytes()


def package_files(ctx: Context, carry: list, tip: str) -> dict[str, tuple[bool, bytes]]:
    """{путь в пакете: (исполняемый, содержимое)} — всё, что кладёт в пакет слияние вершины tip:
    файлы ветки, недостающие ключи живых настроек, манифест слоя 1. Состав решается только здесь:
    его пишет sync_package, и по нему же до слияния собран вид пакета для ворот (package_view)."""
    files = {}
    for path, target in carry:
        mode = git(ctx.project, "ls-tree", tip, "--", path).stdout.split(" ", 1)[0]
        # Пакет держит сравнимый вид: числа замера process-library.json — серверу, не копиям.
        data = compare.сравнимое(path, blob(ctx.project, tip, path) or b"")
        # Файл с тем же содержимым перенос не переписывает — права остаются пакетные.
        same = target.exists() and target.read_bytes() == data
        files[str(target.relative_to(ctx.package))] = (os.access(target, os.X_OK) if same else mode == "100755", data)
    for target, data in live_keys_carry(ctx, compare, tip):
        files[str(target.relative_to(ctx.package))] = (os.access(target, os.X_OK), data)
    if any(path.startswith(LAYER1_DIR) for path in files):
        files[LAYER1_MANIFEST] = (False, layer1_manifest(ctx.package, files))
    return files


@timed("пакет")
def package_view(ctx: Context, base: str, tip: str) -> str:
    """Пакет, каким он станет после слияния base..tip, — коммит поверх его HEAD; нести нечего — сам
    HEAD. Проверки, что берут дверь из пакета («обновление» — раскладчик), иначе судили бы прежнюю
    дверь, а новую первым видел бы поезд (21.12.2026).

    Пишутся только объекты: ссылок, индекса и файлов пакета вид не трогает. Коммит без ссылки
    доживает до конца ворот: сборка мусора git щадит объекты моложе двух недель."""
    head = rev(ctx.package, "HEAD")
    if head is None:
        raise Stop(3, "у пакета нет HEAD — вид пакета для ворот не собрать")
    carry = [(path, target) for status, path, target in package_targets(ctx, branch_changes(ctx, base, tip))
             if status != "D"]
    with capture(io.StringIO()):  # «дописаны ключи» скажет сам перенос
        files = package_files(ctx, carry, tip)
    return package_commit(ctx.package, head, files) if files else head


def package_commit(package: Path, head: str, files: dict) -> str:
    """sha коммита «head + files» объектами git; files уже в head — сам head."""
    def run(*args: str) -> str:
        proc = git(package, *args, extra_env=env)
        if proc.returncode:
            raise Stop(6, f"вид пакета не собран: git {args[0]}: {proc.stderr.strip()}")
        return proc.stdout.strip()

    with tempfile.TemporaryDirectory(prefix="mq-package-") as tmp:
        env = {"GIT_INDEX_FILE": f"{tmp}/index"}
        for role in ("AUTHOR", "COMMITTER"):
            env.update({f"GIT_{role}_NAME": "merge-queue", f"GIT_{role}_EMAIL": "merge-queue@localhost"})
        entries = []
        for inside, (executable, data) in files.items():
            Path(tmp, "data").write_bytes(data)
            oid = run("hash-object", "-w", f"--path={inside}", f"{tmp}/data")
            entries += ["--cacheinfo", f"{'100755' if executable else '100644'},{oid},{inside}"]
        run("read-tree", head)
        run("update-index", "--add", "--replace", *entries)
        tree = run("write-tree")
        if tree == rev(package, f"{head}^{{tree}}"):
            return head
        return run("commit-tree", tree, "-p", head, "-m", "вид пакета для ворот очереди")


def name_package_drift(ctx: Context, entry: Entry, judged: str) -> None:
    """Пакет после слияния обязан быть тем, что судили ворота; иной (чужой коммит в пакете за время
    ворот, перенос не закоммичен) назван в отчёте: зелёное относится не к нему."""
    proc = git(ctx.package, "diff", "--name-only", "--no-renames", "-z", judged, "HEAD")
    drift = [p for p in proc.stdout.split("\0") if p] if proc.returncode == 0 else [proc.stderr.strip()]
    if drift:
        entry.report.fields["пакет_разошёлся"] = drift
        say(f"пакет после слияния — не тот, с которым судили ворота ({judged[:12]}):\n  " + "\n  ".join(drift))


@timed("пакет")
def sync_package(ctx: Context, carry: list, branch: str, before: str, tip: str) -> tuple[int, str | None]:
    """Записать файлы слияния (package_files) в пакет и закоммитить изменённые одним коммитом.
    (файлов в коммите, None — готово, иначе команда доделки)."""
    files = package_files(ctx, carry, tip)
    if not files:
        return 0, None
    for inside, (executable, data) in files.items():
        target = ctx.package / inside
        if not target.exists() or target.read_bytes() != data:
            write_atomic(target, data, executable)
    paths = list(files)
    message = package_message(ctx, branch, before, tip)
    added = git(ctx.package, "add", "--", *paths)
    staged = git(ctx.package, "diff", "--cached", "--name-only", "-z", "--", *paths).stdout
    changed = [p for p in staged.split("\0") if p]
    if not added.returncode and not changed:
        return 0, None
    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8") as handle:
        handle.write(message)
        handle.flush()
        done = git(ctx.package, "commit", "-F", handle.name, "--", *changed) if not added.returncode else added
    if done.returncode == 0:
        return len(changed), None
    quoted = " ".join(shlex.quote(p) for p in paths)
    return len(changed), (f"git -C {shlex.quote(str(ctx.package))} add -- {quoted} && "
                          f"git -C {shlex.quote(str(ctx.package))} commit "
                          f"-m {shlex.quote(message.splitlines()[0])} -- {quoted}")


# ───────────────────────────── пакет, отставший от master ─────────────────────────────
# Сбой между сдвигом master и коммитом пакета (убитый слиятель, исключение, код 9) прежде доделывал
# человек: ветка уже в master, её заявка получает итог без пакета, а пакет без её правки читался как
# «пакет удалил строки» — код 7 всем следующим веткам с тем же файлом.

PACKAGE_LAG_KEY = "merge-queue:package-lag"


def lag_file(ctx: Context) -> Path:
    return ctx.queue_dir / "пакет-не-догнан.json"


def lagging(ctx: Context) -> list[dict]:
    """[{ветка, до, после}] слияний, чей пакет не закоммичен, в порядке слияния."""
    try:
        return json.loads(lag_file(ctx).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def expect_package(ctx: Context, entries: list) -> None:
    """До сдвига master: после него записать может быть уже некому. Не состоявшийся сдвиг снимет
    catch_up_package — вершины нет в master."""
    write_json_atomic(lag_file(ctx), lagging(ctx) + [
        {"ветка": e.branch, "до": e.before, "после": e.tip} for e in entries])


def package_settled(ctx: Context, tip: str) -> None:
    left = [mark for mark in lagging(ctx) if mark["после"] != tip]
    if left:
        write_json_atomic(lag_file(ctx), left)
    else:
        lag_file(ctx).unlink(missing_ok=True)


def lag_note(ctx: Context) -> str:
    # Метка без вершины в master — не состоявшийся сдвиг, а не отставший пакет.
    names = ", ".join(mark["ветка"] for mark in lagging(ctx) if is_ancestor(ctx.project, mark["после"], "master"))
    return f"\nпакет не догнан после слияния: {names} — сперва снять чужую правку пакета" if names else ""


def package_ahead(ctx: Context, tip: str, path: str) -> bool:
    """В пакете уже версия более позднего коммита master: перенос tip вернул бы прежнюю."""
    inside = compare.место_в_пакете(path)
    if inside is None:
        return False
    target = ctx.package / inside
    current = target.read_bytes() if target.exists() else None
    later = git_out(ctx.project, "rev-list", f"{tip}..master", "--", path).split()
    return any(contents_equal(compare, path, current, blob(ctx.project, sha, path)) for sha in later)


def carry_lagging(ctx: Context, mark: dict) -> str | None:
    """Перенос одного отставшего слияния; None — догнан, иначе почему нет. Сверка — та же, что до
    слияния, от состояния до него: при чужой правке не тронут ни один файл."""
    branch, before, tip = mark["ветка"], mark["до"], mark["после"]
    try:
        changes = [(status, path) for status, path in branch_changes(ctx, before, tip)
                   if not package_ahead(ctx, tip, path)]
        count, failed_command = sync_package(ctx, package_plan(ctx, tip, changes, before)[0], branch, before, tip)
    except Stop as stop:
        return stop.message
    except Exception:  # noqa: BLE001 — доделка прошлой пачки не роняет нынешнюю
        return crash_text()
    if failed_command:
        return "пакет не закоммичен; доделать:\n" + failed_command
    events.emit(SRC, "mq.пакет-догнан", "ok", journal=MQ_JOURNAL,
                data={"ветка": branch, "sha_после": tip, "пакет_файлов": count})
    say(f"пакет догнан после слияния {branch} {tip[:12]}: файлов {count}")
    return None


@timed("пакет")
def catch_up_package(ctx: Context) -> None:
    """Под замком очереди, до новой пачки. Первый отказ останавливает доделку: следующие слияния
    ложатся поверх него. Очередь идёт дальше — ветку, задевшую отставший файл, остановит её сверка."""
    marks = lagging(ctx)
    for mark in marks:
        if is_ancestor(ctx.project, mark["после"], "master"):
            refusal = carry_lagging(ctx, mark)
            if refusal:
                text = (f"Пакет не догнан после слияния {mark['ветка']} "
                        f"({mark['до'][:12]}..{mark['после'][:12]}): {refusal}")
                say(text)
                write_alarm(ctx, PACKAGE_LAG_KEY, "Пакет отстал от master, очередь не догнала его сама", text)
                return
        package_settled(ctx, mark["после"])
    if marks:
        alarm_file(ctx, PACKAGE_LAG_KEY).unlink(missing_ok=True)


# ───────────────────────────── ключи машинного конфига ─────────────────────────────

def deliver_new_keys(ctx: Context, before: str, tip: str, report: Report) -> str | None:
    """Ключи, которые слияние внесло в образец, — дописать в машинный конфиг и обновить умолчание стоящего.

    На этой машине код идёт прямо из master: обновления (update.py → install-new.py),
    которое дописывает ключи образца у копий, здесь нет, и новый обязательный ключ
    валил читателя сети до ручной правки (EVOLUTION_MAX_PATCH_BYTES, 15.11.2026).
    Только ключи ЭТОГО слияния: давние пропуски машины живут на умолчаниях кода, и
    дописать их значит сменить поведение без решения. Срок метки, который слияние
    сменило в образце, и умолчание стоящего ключа идут тем же законом, что у копий
    (install-new обновить_периоды, обновить_значения): меняются, только если на машине
    стоял прежний срок/значение образца и владелец не выбрал своё в панели.
    None — готово, иначе отказ."""
    sample_before = (blob(ctx.project, before, SAMPLE_CONF) or b"").decode()
    sample_tip = (blob(ctx.project, tip, SAMPLE_CONF) or b"").decode()
    old = install_new.ключи_образца(sample_before)
    new = install_new.ключи_образца(sample_tip)
    brought = "\n".join("\n".join(lines) for key, lines in new.items() if key not in old)
    target = Path(config.путь_harness_conf())
    text = target.read_text(encoding="utf-8")
    appended, keys, _ = install_new.дополнить_из_образца(text, brought)
    chosen = install_new.выбрано_в_панели(Path(config.log_dir()) / "панель.jsonl",
                                          config.из_текста(appended))
    appended, values = install_new.обновить_значения(appended, sample_before, sample_tip, chosen)
    appended, periods = install_new.обновить_периоды(appended, sample_before, sample_tip)
    keys = keys + values + [f"HEARTBEAT_PERIODS {name}" for name in periods]
    if not keys:
        return None
    report.fields["ключи_машины"] = keys
    if install_new.писатель.надо_поднять_права([target]):
        return f"слито, но {target} не пишется: ключи {', '.join(keys)} не дописаны — код их ждёт"
    install_new.писатель.снять_копию(target)
    install_new.писатель.записать_атомарно(target, appended)
    say(f"дописаны и обновлены в {target}: {', '.join(keys)}")
    return None


# ───────────────────────────── запомненные пути (откат) ─────────────────────────────

def remembered_file(ctx: Context) -> Path:
    return ctx.log_dir / "merge-queue-paths.json"


def load_remembered(ctx: Context) -> dict:
    try:
        return json.loads(remembered_file(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def report_rollbacks(ctx: Context) -> None:
    """Чужой коммит, собранный до нашего ff, мог вернуть влитой путь к версии «до»: в
    master путь равен blob «до» и не равен «после». Событие один раз, запись снимается."""
    remembered = load_remembered(ctx)
    for path, versions in list(remembered.items()):
        current = rev(ctx.project, f"master:{path}")
        if current == versions["до"] and current != versions["после"]:
            say(f"откат: {path} в master вернулся к версии до слияния {versions['ветка']}")
            events.emit(SRC, "mq.откат", "error", journal="merge-queue",
                        data={"путь": path, "ветка": versions["ветка"]})
            del remembered[path]
    remembered_file(ctx).write_text(json.dumps(remembered, ensure_ascii=False), encoding="utf-8")


def remember_paths(ctx: Context, branch: str, before: str, tip: str, changes: list) -> None:
    remembered = load_remembered(ctx)
    for status, path in changes:
        was = rev(ctx.project, f"{before}:{path}")
        if status != "D" and was:
            remembered[path] = {"до": was, "после": rev(ctx.project, f"{tip}:{path}"),
                                "ветка": branch}
    kept = dict(list(remembered.items())[-REMEMBERED_PATHS:])
    remembered_file(ctx).write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")


# ───────────────────────────── заявки очереди ─────────────────────────────

def beat(ctx: Context) -> None:
    """Пульс слиятеля: по его mtime подача отличает движущуюся очередь от стоящей (код 8)."""
    ctx.queue_dir.mkdir(parents=True, exist_ok=True)
    (ctx.queue_dir / "пульс").touch()


def pack_mark_file(ctx: Context) -> Path:
    return ctx.queue_dir / "пачка-идёт.json"


def mark_pack(ctx: Context, pack: list | None) -> None:
    """Метка идущей пачки: по ней дежурный видит, что пачка стоит без итога (пульс этого не
    скажет — он бьётся и во время долгих ворот). None — пачка кончилась. Раунд ворот растёт
    в run_prefix."""
    if pack is None:
        pack_mark_file(ctx).unlink(missing_ok=True)
        return
    write_json_atomic(pack_mark_file(ctx), {
        "пачка": pack_id(pack[0].name), "ветки": [e.branch for e in pack],
        "с": time.time(), "раунд": 0, "причина_раунда": "первый круг", "слиятель": os.getpid()})


def update_mark(ctx: Context, change) -> None:
    with STATE_LOCK:
        try:
            mark = json.loads(pack_mark_file(ctx).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return
        change(mark)
        write_json_atomic(pack_mark_file(ctx), mark)


def count_gate_round(ctx: Context) -> None:
    update_mark(ctx, lambda mark: mark.update({"раунд": mark["раунд"] + 1}))


def note_round(ctx: Context, reason: str) -> str:
    """Почему идёт следующий круг — в метку пачки: «раунд 4» без причины читался как повтор по
    сдвигу master, а это было деление красной пачки. Возвращает reason — для say."""
    update_mark(ctx, lambda mark: mark.update({"причина_раунда": reason}))
    return reason


def tell_owner_pack_stall(ctx: Context, mark: dict, minutes: float) -> None:
    """Карточка не будит владельца, а пачка стоит часами: весть в канал, раз на эпизод.
    Эпизод — номер пачки в файле; код 1 двери (связь) эпизод не закрывает, повтор на след. обходе."""
    door, told = ctx.project / "scripts" / "tg_send.sh", ctx.queue_dir / "пачка-тревога"
    if not door.is_file() or (told.is_file() and told.read_text(encoding="utf-8") == mark["пачка"]):
        return
    waiting = sum(len(list_names(ctx.queue_dir / sub)) for sub in ("заявки", "взяты"))
    text = (f"Очередь слияния: {minutes:.0f} мин без движения, пачка {', '.join(mark['ветки'])}, "
            f"заявок {waiting}")
    sent = subprocess.run(["bash", str(door), text[:300], "--вид", "авария"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env={**os.environ, "HARNESS_SENDER": "scripts/merge-queue.py"})
    if sent.returncode == 0:
        told.write_text(mark["пачка"], encoding="utf-8")


def last_motion(pid: int) -> float:
    """Время рождения самого молодого живого потомка pid (эпоха, с); потомков нет — 0.
    Живые долгие ворота рождают процессы, зависшие — нет: по ним отличаем работу от стояния."""
    boot = next(float(l.split()[1]) for l in Path("/proc/stat").read_text().splitlines()
                if l.startswith("btime"))
    newest, queue = 0.0, [pid]
    while queue:
        cur = queue.pop()
        try:
            for task in Path(f"/proc/{cur}/task").iterdir():
                queue += [int(c) for c in (task / "children").read_text().split()]
            if cur == pid:
                continue
            # comm может содержать пробелы и скобки: поля считаем после последней «)»
            fields = Path(f"/proc/{cur}/stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if fields[0] != "Z":
            newest = max(newest, boot + int(fields[19]) / os.sysconf("SC_CLK_TCK"))
    return newest


def call_alert(ctx: Context, argv: list) -> int | None:
    """Код alert-task.py или None — итога не дождались за ctx.alert_wait. 16.12 зов встал за
    замком тревог на час, дежурные ждали его без предела и копились (97 штук, старейший 14 ч).
    Зов за пределом не обрывается: тревога доходит сама, дежурный идёт дальше с событием."""
    alert = ctx.project / "scripts" / "alert-task.py"
    proc = subprocess.Popen([sys.executable, str(alert), *argv], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        return proc.wait(timeout=ctx.alert_wait)
    except subprocess.TimeoutExpired:
        events.emit(SRC, "mq.тревога-без-итога", "skipped", journal="merge-queue-duty",
                    data={"зов": argv[0], "pid": proc.pid, "ждали_с": ctx.alert_wait})
        return None


def watch_pack_stall(ctx: Context) -> None:
    """Дежурный: пачка без движения дольше MERGE_QUEUE_STALL_MIN минут — карточка через
    alert-task.py и весть владельцу (02.12 пачка стояла 4 ч без слияния, и никто не заметил);
    иначе тревога гасится. Движение — от метки или рождения потомка слиятеля, что позже: живые
    ворота четвёртым раундом идут дольше порога (06.12, 07.12 ложная тревога).
    Живость слиятеля — по pid метки: мёртвая метка — дело resolve_orphans, не тревоги."""
    alert = ctx.project / "scripts" / "alert-task.py"
    if not ctx.stall_minutes or not alert.is_file():
        return
    try:
        mark = json.loads(pack_mark_file(ctx).read_text(encoding="utf-8"))
        os.kill(mark["слиятель"], 0)
        minutes = (time.time() - max(mark["с"], last_motion(mark["слиятель"]))) / 60
    except (FileNotFoundError, ValueError, KeyError, ProcessLookupError):
        minutes = 0
    if minutes <= ctx.stall_minutes:
        argv = ["--resolve=merge-queue:pack-stall"]
        (ctx.queue_dir / "пачка-тревога").unlink(missing_ok=True)
    else:
        text = (f"Пачка {mark['пачка']} ({', '.join(mark['ветки'])}) без движения {minutes:.0f} мин "
                f"(итога нет), раунд ворот {mark['раунд']}; порог MERGE_QUEUE_STALL_MIN="
                f"{ctx.stall_minutes:g}.")
        argv = ["--key=merge-queue:pack-stall", "--watcher", "merge-queue-duty", "--title",
                f"Очередь слияния: пачка {mark['пачка']} без движения {minutes:.0f} мин", "--text", text]
        tell_owner_pack_stall(ctx, mark, minutes)
    call_alert(ctx, argv)


def master_red_file(ctx: Context) -> Path:
    return ctx.queue_dir / MASTER_RED_FILE


def open_master_red(ctx: Context, names: list) -> None:
    """Эпизод красного master начинается с первого прогона, красного только им; повторные его не сдвигают."""
    if not master_red_file(ctx).exists():
        write_json_atomic(master_red_file(ctx), {"с": time.time(), "красные": sorted(names),
                                                 "карточка_отдана": False, "долго_отдано": False})


def close_master_red(ctx: Context) -> None:
    for key in (MASTER_RED_KEY, MASTER_RED_LONG_KEY):
        (ctx.queue_dir / "тревоги" / f"{key.replace(':', '_')}.json").unlink(missing_ok=True)
        call_alert(ctx, [f"--resolve={key}"])
    master_red_file(ctx).unlink(missing_ok=True)


def watch_master_red(ctx: Context) -> None:
    """Дежурный: красный master — карточка на эпизод одна (иначе красное видели только по
    отказам веток, 12.12: 114 отказов «ворота» без своей поломки). Эпизод открывает прогон, чьё
    красное только master'а. Дольше порога — одна тревога «долго». Позеленел — обе гасятся. Без
    держимых и без эпизода master не судим: дерево и выбор стоят секунды, а обход — раз в 5 минут."""
    alert = ctx.project / "scripts" / "alert-task.py"
    episode = master_red_file(ctx)
    if not alert.is_file() or not (episode.exists() or list_names(ctx.queue_dir / HELD)):
        return
    red = sorted(master_red_names(ctx))
    if not red:
        if episode.exists():
            close_master_red(ctx)
        return
    open_master_red(ctx, red)
    state = json.loads(episode.read_text(encoding="utf-8"))
    state["красные"] = red
    names = ", ".join(red)
    if not state["карточка_отдана"]:
        write_alarm(ctx, MASTER_RED_KEY, "Очередь слияния: master красен",
                    f"Красны на master: {names}. Ветки без своей поломки сливаются, чинить надо master.")
        state["карточка_отдана"] = True
    hours = (time.time() - state["с"]) / HOUR_SECONDS
    if time.time() - state["с"] > ctx.master_red_alarm and not state["долго_отдано"]:
        events.emit(SRC, "mq.master-красен-долго", "skipped", journal=MQ_JOURNAL,
                    data={"красные": red, "часов": round(hours, 2)})
        write_alarm(ctx, MASTER_RED_LONG_KEY, f"Очередь слияния: master красен {hours:.1f} ч",
                    f"Красны на master {hours:.1f} ч: {names}. Держимые ветки стоят.")
        state["долго_отдано"] = True
    write_json_atomic(episode, state)


def pause(ctx: Context, point: str) -> None:
    """Дверь проб: MQ_TEST_PAUSE=<точка>:<секунд> — слиятель встаёт в названной точке. Не больше
    минуты и со строкой в журнале: утёкшая в бой переменная видна, а не тихо замедляет очередь."""
    name, _, raw = os.environ.get("MQ_TEST_PAUSE", "").partition(":")
    if name != point:
        return
    seconds = min(float(raw or 0), PAUSE_MAX_SECONDS)
    # Строка журнала — до метки: проба по метке убивает слиятеля, и строка не успела бы лечь.
    events.emit(SRC, "mq.пауза", "ok", journal=MQ_JOURNAL, data={"точка": point, "секунд": seconds})
    (ctx.log_dir / f"mq-pause-{point}").touch()
    time.sleep(seconds)


def list_names(directory: Path) -> list[str]:
    """Имена заявок по порядку подачи; недописанные `.tmp-*` читать нельзя."""
    try:
        return sorted(p.name for p in directory.iterdir() if not p.name.startswith(".tmp-"))
    except FileNotFoundError:
        return []


def write_json_atomic(target: Path, data) -> None:
    """Через временный файл и замену: читатель не увидит половину JSON."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    # errors="replace": вывод git читается с surrogateescape (см. git()), и байт вне UTF-8 в
    # диффе пакета доезжал до итога суррогатом — json.dump падал, слиятель умирал «вне шагов
    # ветки», и ВСЕ заявки возвращались кодом 6 (23.11 03:4x). Итог с «�» лучше отсутствующего.
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as handle:
        json.dump(data, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temp, 0o644)
    os.replace(temp, target)


def quarantine(ctx: Context, sub: str, name: str) -> None:
    """Битая заявка — улика, а не ошибка пачки: в битые/, убирает только человек."""
    target = ctx.queue_dir / "битые" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(ctx.queue_dir / sub / name, target)
    except FileNotFoundError:
        return
    events.emit(SRC, "mq.битая", "error", journal=MQ_JOURNAL, data={"файл": name, "где": sub})


def read_request(ctx: Context, sub: str, name: str) -> dict | None:
    """Заявка целиком; None — файла нет (взял другой) или он битый (унесён в битые/)."""
    try:
        body = json.loads((ctx.queue_dir / sub / name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        quarantine(ctx, sub, name)
        return None
    if not (isinstance(body, dict) and isinstance(body.get("ветка"), str)
            and isinstance(body.get("дерево"), str)):
        quarantine(ctx, sub, name)
        return None
    return body


def requested_at(request: dict) -> float:
    try:
        return dt.datetime.fromisoformat(request["подано"]).timestamp()
    except (KeyError, ValueError, TypeError):
        return time.time()


def queued_branches(ctx: Context) -> set[str]:
    """Ветки всех заявок заявки/ и взяты/: их деревья и ветки уборка не трогает."""
    found = set()
    for sub in ("заявки", "взяты"):
        for name in list_names(ctx.queue_dir / sub):
            request = read_request(ctx, sub, name)
            if request:
                found.add(request["ветка"])
    return found


def find_request(ctx: Context, branch: str) -> tuple[str, dict] | None:
    """Заявка этой ветки, если прежнюю подачу убили: вторую не пишем, ждём её итог."""
    for sub in ("заявки", "взяты", HELD):
        for name in list_names(ctx.queue_dir / sub):
            request = read_request(ctx, sub, name)
            if request and request["ветка"] == branch:
                return name, request
    return None


def locate(ctx: Context, name: str) -> str | None:
    """Где лежит заявка. Заявка только переезжает между каталогами, и пока подача обходит их,
    может проскользнуть мимо — поэтому «нигде» подтверждается повтором."""
    for _ in range(3):
        for sub in QUEUE_DIRS:
            if (ctx.queue_dir / sub / name).exists():
                return sub
        time.sleep(0.05)
    return None


# ───────────────────────────── слиятель: заявка в руках ─────────────────────────────

class Entry:
    """Заявка в руках слиятеля: всё, что о ней известно на пути «взята → итог»."""

    def __init__(self, ctx: Context, name: str, request: dict):
        self.name, self.request = name, request
        self.branch = request["ветка"]
        # Пустой путь — ветка без дерева; Path("") был бы «.», то есть cwd слиятеля.
        self.tree = {"path": Path(request["дерево"]) if request["дерево"] else None,
                     "branch": self.branch, "locked": False}
        self.report = Report(self.branch)
        if ctx.runner_address:
            self.report.fields["машина"] = "локально"
        self.out = io.StringIO()
        self.done = False
        claimed = time.time()
        self.report.fields["ожидание_с"] = round(max(0.0, claimed - requested_at(request)), 1)
        self.begin_attempt(rev(ctx.project, "master") or "")

    @property
    def orig(self) -> str | None:
        return self.request.get("orig_sha")

    def clone(self) -> "Entry":
        """Копия для предположительной цепочки: свои поля и вывод, чтобы сборка догадки не писала
        в заявку, пока вердикта по ней нет."""
        twin = copy.copy(self)
        twin.report = Report(self.branch)
        twin.report.fields = copy.deepcopy(self.report.fields)
        twin.out = io.StringIO()
        return twin

    def begin_attempt(self, base: str) -> None:
        """Новый круг пачки (master ушёл): всё, что считали на прошлом, — заново."""
        self.fate, self.stop, self.red_run = "chain", None, None
        self.tip = self.before = ""
        self.changes, self.carry, self.deleted = [], [], []
        self.report.fields.update(sha_до=base, sha_после=base, файлов=0, ворота_с=None, выбор=[],
                                  выбор_с=None, тяжёлых_с=None, дерево="", пакет_судили="", конфликт=[], пересоберёт=[], мешают=[], пересобрано=[])
        for key in ("ворота", "конфликт_с"):
            self.report.fields.pop(key, None)
        self.out.seek(0)
        self.out.truncate()


@contextlib.contextmanager
def capture(buffer: io.StringIO):
    """Текст шага — в вывод ветки, а не слиятелю: итог отдаёт его той подаче, чья ветка."""
    saved = getattr(_local, "buf", None)
    _local.buf = buffer
    try:
        yield
    finally:
        _local.buf = saved


def crash_text() -> str:
    return "исключение на шагах ветки:\n" + "\n".join(traceback.format_exc().splitlines()[-12:])


def claim(ctx: Context, name: str, request: dict) -> Entry | None:
    """Забор: rename заявки/ → взяты/ атомарен; None — заявку успела отменить подача."""
    (ctx.queue_dir / "взяты").mkdir(parents=True, exist_ok=True)
    try:
        os.rename(ctx.queue_dir / "заявки" / name, ctx.queue_dir / "взяты" / name)
    except FileNotFoundError:
        return None
    request.update(слиятель=os.getpid(), orig_sha=rev(ctx.project, f"refs/heads/{request['ветка']}"))
    write_json_atomic(ctx.queue_dir / "взяты" / name, request)
    return Entry(ctx, name, request)


def batch_size_file(ctx: Context) -> Path:
    return ctx.queue_dir / "размер-пачки.json"


def batch_size(ctx: Context) -> int:
    """Без файла — потолок: первая красная пачка сама его срежет."""
    try:
        size = json.loads(batch_size_file(ctx).read_text(encoding="utf-8"))["размер"]
    except FileNotFoundError:
        size = ctx.batch_max
    return min(size, ctx.batch_max)


def next_batch_size(size: int, result: "GateResult", stop: "Stop | None", ceiling: int) -> int:
    """Размер по обстановке (владелец 29.11): вина ветки — вдвое меньше; ворота пачки зелёные и
    слито — на 2 больше; прочее — прежний. Отказы не ворот (выпали при сборке, отказ слияния) о
    размере ничего не говорят: резать за них — размер сидел на 3. Ключ MERGE_QUEUE_BATCH_MAX —
    только потолок."""
    if result.guilty:
        size //= 2
    elif result.green and not result.rest and stop is None:
        size += 2
    return max(1, min(ceiling, size))


def union_paths(ctx: Context, paths: set[str]) -> set[str]:
    """Пути с merge=union по .gitattributes проекта: git сливает их без конфликта. Носитель —
    атрибуты, а не шаблоны здесь: новый union-файл не требует правки очереди."""
    if not paths:
        return set()
    proc = git(ctx.project, "check-attr", "-z", "merge", "--", *sorted(paths))
    fields = proc.stdout.split("\0") if proc.returncode == 0 else []
    return {fields[i] for i in range(0, len(fields) - 2, 3) if fields[i + 2] == "union"}


def pack_files(ctx: Context, branch: str, exempt: set[str]) -> set[str]:
    """Файлы ветки от её merge-base с master без exempt — путей, общих для любых веток пачки, —
    и без union-файлов. Сбой чтения — пусто: заявка берётся как раньше, а rebase и ворота
    скажут своё."""
    tip = f"refs/heads/{branch}"
    base = git_out(ctx.project, "merge-base", "master", tip)
    proc = git(ctx.project, "diff", "--name-only", "--no-renames", "-z", base, tip) if base else None
    if proc is None or proc.returncode:
        return set()
    files = {path for path in proc.stdout.split("\0") if path} - exempt
    return files - union_paths(ctx, files)


@timed("взятие")
def claim_pack(ctx: Context) -> list[Entry]:
    """До batch_size заявок по порядку имён; заявка «одна» идёт пачкой из одной. Заявки «первой»
    (ускорители самой очереди) — вперёд, сортировка устойчива: среди своих порядок подачи.
    Заявка с файлом, общим с уже взятыми, ждёт следующую пачку: за 24 ч 60 % отказов 1/7/4 были
    у соседей по общему файлу. Собранные документы не в счёт — их очередь пересобирает сама;
    карту тоже — её правит почти каждая ветка, и пачки выродились бы в одну (конфликт по карте
    остаётся кодом 1). Реестры ctx.pack_registries — тоже: соседей по ним сводит extend_chain.
    Первая берётся всегда, поэтому пропущенная начнёт следующую пачку."""
    taken: list[Entry] = []
    exempt = set(built_files(ctx.project, "master")) | {MAP, *ctx.pack_registries}
    held: set[str] = set()
    limit = batch_size(ctx)
    names = list_names(ctx.queue_dir / "заявки")
    names.sort(key=lambda n: not (read_request(ctx, "заявки", n) or {}).get("первой"))
    for name in names:
        if len(taken) == limit:
            break
        request = read_request(ctx, "заявки", name)
        if request is None or (taken and request.get("одна")):
            if request is not None:
                break
            continue
        files = pack_files(ctx, request["ветка"], exempt)
        if files & held:
            continue
        entry = claim(ctx, name, request)
        if entry is None:
            continue
        taken.append(entry)
        held |= files
        if request.get("одна"):
            break
    return taken


def finish(ctx: Context, entry: Entry, code: int, info: dict) -> None:
    """Итог ветке: строка журнала, затем файл итога (подача, увидев итог, находит и строку),
    затем снять взяты/."""
    entry.report.fields["пачка"] = with_steps(info)
    result = entry.report.finish(code)
    events.emit(SRC, f"mq.{result['итог']}", outcome_of(code), journal=MQ_JOURNAL,
                data=result)
    write_json_atomic(ctx.queue_dir / "итоги" / entry.name,
                      {"отчёт": result, "вывод": entry.out.getvalue()})
    entry.done = True
    beat(ctx)
    pause(ctx, "после_итога")
    (ctx.queue_dir / "взяты" / entry.name).unlink(missing_ok=True)


def send_back(ctx: Context, entry: Entry, info: dict, reason: str) -> dict:
    """Назад в очередь под прежним именем (встанет в голову): ветка не тронута, у неё свои
    коммиты. reason — ключ RETURN_COUNTERS. Исчерпанный предел меняет путь: хвост судится один,
    падение уходит в держатся/. Возврат — записанная заявка."""
    counter = RETURN_COUNTERS[reason]
    request = {**entry.request, "попыток": int(entry.request.get("попыток") or 0) + 1,
               "слиятель": None, "orig_sha": None, "одна": bool(entry.request.get("одна")),
               counter: int(entry.request.get(counter) or 0) + 1}
    # «одна» вечна (флаг переносится при каждом возврате): ветка остаётся одиночкой навсегда, и
    # пачка на её кругах — из одной. Безвредно: она в голове, вердикт ей нужнее, чем соседям.
    if request.get("возвратов_хвостом", 0) >= ctx.return_limit:
        request["одна"] = True
    if reason == "выпуск":
        # Тревога судит уступки подряд одной пачки (по id головы), не жизнь заявки.
        same = entry.request.get("пачка_уступки") == info["id"]
        request.update(пачка_уступки=info["id"],
                       уступок_пачки=(int(entry.request.get("уступок_пачки") or 0) if same else 0) + 1)
    target = "заявки"
    if request.get("падений", 0) >= ctx.return_limit:
        # Падение вне шагов ветки на каждом круге — кольцо; возвращает такую только новая подача
        # или руки по карточке.
        # Метки красной master старой пачки сняты: по ним подача этой же заявки держалась бы без
        # ворот, а лежит она по падению.
        request.update({"причина": "падение", "держится_с": request.get("держится_с") or now_iso(),
                        "сирота": 0})
        request.pop("красны_на_master", None)
        request.pop("sha_ветки", None)
        target = HELD
    write_json_atomic(ctx.queue_dir / "взяты" / entry.name, request)
    (ctx.queue_dir / target).mkdir(parents=True, exist_ok=True)
    os.rename(ctx.queue_dir / "взяты" / entry.name, ctx.queue_dir / target / entry.name)
    entry.done = True
    data = {k: v for k, v in entry.report.fields.items() if k not in ("код", "итог")}
    data.update(ожидание_с=None, одна=request["одна"], попыток=request["попыток"], пачка=with_steps(info),
                причина_возврата=reason,
                **{name: int(request.get(name) or 0) for name in RETURN_COUNTERS.values()})
    events.emit(SRC, "mq.возврат", "skipped", journal=MQ_JOURNAL, data=data)
    if target == HELD:
        # Итог нужен подаче, которую слиятель не обслуживал: без него она видит «держатся»,
        # берёт свободный замок и кружит до срока держания. Файл держания остаётся.
        entry.report.fields["причина"] = "падение"
        finish(ctx, entry, 6, info)
    return request


def pack_id(name: str) -> str:
    """Имя заявки без «.json»: с семизначным pid маскировщик журнала (patterns.секреты_в_речи)
    принимает «<ns>-<pid>.json» за секрет и пишет «<СКРЫТО>» — строки пачки не связать."""
    return name.removesuffix(".json")


def pack_info(pack: list) -> dict:
    return {"id": pack_id(pack[0].name), "ветки": [e.branch for e in pack], "прогонов": 0, "шаги_с": {}}


def with_steps(info: dict) -> dict:
    """Пачка для журнала — с секундами шагов к этой минуте: полные несёт последняя строка её имени."""
    return {**info, "шаги_с": _clock.snapshot()} if "шаги_с" in info else info


def lone_info(entry: Entry) -> dict:
    return {"id": pack_id(entry.name), "ветки": [entry.branch], "прогонов": 0}


def sweep_old_results(ctx: Context) -> None:
    """Итоги и отмены старше суток — снять: подача их уже не ждёт. битые/ и взяты/ не трогаем."""
    limit = time.time() - RESULT_TTL_SECONDS
    for sub in ("итоги", "отменены"):
        for name in list_names(ctx.queue_dir / sub):
            path = ctx.queue_dir / sub / name
            try:
                if path.stat().st_mtime < limit:
                    path.unlink()
            except FileNotFoundError:
                pass


def boot_time() -> float:
    """Время последней загрузки системы (эпоха). Дверь проб: MQ_BOOT_TIME=<эпоха>."""
    if os.environ.get("MQ_BOOT_TIME"):
        return float(os.environ["MQ_BOOT_TIME"])
    lines = Path("/proc/stat").read_text().splitlines()
    return float(next(line.split()[1] for line in lines if line.startswith("btime ")))


def resolve_orphans(ctx: Context) -> None:
    """Всё во взяты/ при взятии замка — сироты убитого слиятеля, pid не проверяем (он
    переиспользуется). Итог есть — снять; нет — назад в очередь со счётчиком «сирота»;
    дважды — заявка роняет слиятеля, ей итог 6. Файл во взяты/ последний раз писан до
    загрузки системы — слиятеля убила перезагрузка, не заявка: счётчик не растёт."""
    booted = boot_time()
    for name in list_names(ctx.queue_dir / "взяты"):
        if (ctx.queue_dir / "итоги" / name).exists():
            (ctx.queue_dir / "взяты" / name).unlink(missing_ok=True)
            continue
        by_reboot = (ctx.queue_dir / "взяты" / name).stat().st_mtime < booted
        request = read_request(ctx, "взяты", name)
        if request is None:
            continue
        request.update(сирота=int(request.get("сирота") or 0) + (0 if by_reboot else 1), слиятель=None)
        write_json_atomic(ctx.queue_dir / "взяты" / name, request)
        if request["сирота"] < ORPHAN_LIMIT:
            os.rename(ctx.queue_dir / "взяты" / name, ctx.queue_dir / "заявки" / name)
            continue
        entry = Entry(ctx, name, request)
        entry.report.fields["причина"] = "слиятель умер"
        with capture(entry.out):
            say("слиятель дважды умер на этой заявке")
        finish(ctx, entry, 6, lone_info(entry))


@timed("взятие")
def prepare_pack(ctx: Context) -> None:
    """Шаги на пачку, до забора. Ветки заявок уборка не снимает; report_rollbacks — на пачку,
    а не на ветку: откат одного пути иначе писался бы несколько раз."""
    ctx.refresh_pack_keys()
    require_main_on_master(ctx)
    sweep_before_pack(ctx)
    report_rollbacks(ctx)
    catch_up_package(ctx)


def reject_own(ctx: Context, own: str, stop: Stop) -> None:
    """Пачку собрать нельзя (основное не на master): итог — той заявке, которую ждёт слиятель."""
    request = read_request(ctx, "заявки", own)
    entry = claim(ctx, own, request) if request else None
    if entry is None:
        return
    with capture(entry.out):
        say(stop.message)
    finish(ctx, entry, stop.code, lone_info(entry))


# ───────────────────────────── пачка: цепочка, ворота, ff ─────────────────────────────

class GateRun:
    """Один прогон ворот на префиксе цепочки 1..j."""

    def __init__(self, count: int, ok: bool, fields: dict, text: str):
        self.count, self.ok, self.fields, self.text = count, ok, fields, text


class GateResult:
    """Что дала бисекция: зелёный префикс, остальные ветки цепочки (первая из них — виновная),
    число прогонов."""

    def __init__(self, green: list, rest: list, runs: int, guilty: tuple | None = None):
        self.green, self.rest, self.runs = green, rest, runs
        # Бисекция называет одну виновную (первую в rest); спекулятивная пачка — всех, кого выбросила.
        self.guilty = tuple(rest[:1]) if guilty is None else tuple(guilty)


def is_ancestor(project: Path, sha: str, of: str) -> bool:
    return git(project, "merge-base", "--is-ancestor", sha, of).returncode == 0


def conflict_owner(chain: list, entry: Entry, top: str, base: str, where: Path, union: tuple) -> str:
    """С кем конфликт: с master, если ветка не ложится и на него одного, иначе — с соседом,
    чья вершина top."""
    if top == base:
        return "master"
    git(where, "checkout", "--detach", entry.orig)
    try:
        rebase_onto(where, base, union)
    except Stop:
        return "master"
    return next(e.branch for e in chain if e.tip == top)


def require_own_tree(ctx: Context, entry: Entry) -> None:
    """Путь дерева из заявки — дерево именно этой ветки: заявку пишет любой, кто может писать
    в LOG_DIR, а слиятель зовёт в этом пути `reset --keep`. Без дерева путь не зовётся."""
    if entry.tree["path"] is None:
        return
    path = entry.tree["path"].resolve()
    if not any(t["path"].resolve() == path and t["branch"] == entry.branch for t in list_trees(ctx)):
        raise Stop(5, f"{path} — не дерево ветки {entry.branch}")


def raced_registries(ctx: Context, entry: Entry, base: str, top: str, tip: str) -> list[str]:
    """Реестры, где ветка и соседи под ней тронули одну запись, хотя git свёл их без конфликта."""
    fork = git_out(ctx.project, "merge-base", base, entry.orig)

    def raced(path: str) -> list[str]:
        refs = (fork, base, top, entry.orig, tip)
        blobs = {ref: blob(ctx.project, ref, path) for ref in refs}
        if blobs[top] == blobs[base] or blobs[entry.orig] == blobs[fork]:
            return []
        return record_merge.raced_records(path, *(as_text(blobs[ref]) for ref in refs))

    found = {path: names for path in ctx.pack_registries if (names := raced(path))}
    for path, names in found.items():
        say(f"{path}: одну запись правит и сосед по пачке: {', '.join(names)}")
    return list(found)


def yield_to_neighbour(entry: Entry, top: str, files: list[str], owner: str) -> str:
    """Спор за запись реестра с соседом по пачке — не отказ: ветка едет следующей пачкой."""
    entry.report.fields.update(конфликт=files, конфликт_с=owner)
    entry.fate = "neighbour"
    return top


def extend_chain(ctx: Context, entry: Entry, chain: list, top: str, base: str, where: Path,
                 check_map: bool) -> str:
    """Ветка встаёт в цепочку над top; возвращает новую вершину. Цепочка — только во временном
    дереве: ветки и деревья помощников до вердикта не меняются."""
    if not entry.orig:
        raise Stop(5, f"ветки {entry.branch} нет")
    if is_ancestor(ctx.project, entry.orig, base):
        entry.fate = "in_master"
        return top
    require_own_tree(ctx, entry)
    require_clean(entry.tree)
    checkout = git(where, "checkout", "--detach", entry.orig)
    if checkout.returncode:
        raise RuntimeError(f"checkout {entry.orig}: {checkout.stderr.strip()}")
    try:
        entry.report.fields["пересобрано"] = rebase_onto(where, top, ctx.pack_registries)
    except Stop as stop:
        owner = conflict_owner(chain, entry, top, base, where, ctx.pack_registries)
        if owner != "master" and stop.files and set(stop.files) <= set(ctx.pack_registries):
            return yield_to_neighbour(entry, top, stop.files, owner)
        entry.report.fields.update(конфликт=stop.files, пересоберёт=list(stop.rebuilt), конфликт_с=owner)
        raise
    tip = rev(where, "HEAD")
    if tip == top:
        # Вклад ветки уже у соседей выше или в master (rebase выбросил ставшие пустыми коммиты).
        entry.fate = "empty" if top == base else "back"
        return top
    raced = raced_registries(ctx, entry, base, top, tip) if chain else []
    if raced:
        return yield_to_neighbour(entry, top, raced, chain[-1].branch)
    rebuilt = rebuild_after_rebase(where, top)
    entry.report.fields["пересобрано"] += [p for p in rebuilt if p not in entry.report.fields["пересобрано"]]
    tip = rev(where, "HEAD")
    changes = branch_changes(ctx, top, tip)
    if check_map and any(path == MAP for _, path in changes):
        check_branch_map(where)
    try:
        entry.carry, entry.deleted = package_plan(ctx, tip, changes)
    except Stop as stop:
        stop.message += lag_note(ctx)
        raise
    entry.before, entry.tip, entry.changes = top, tip, changes
    entry.report.fields["дерево"] = rev(ctx.project, f"{tip}^{{tree}}") or ""
    chain.append(entry)
    return tip


def build_chain(ctx: Context, pack: list, base: str, check_map: bool, prefix: list | None = None,
                tag: str = "") -> list:
    """Цепочка пачки над base во временном дереве; выпавшие ветки несут свой отказ. prefix —
    уже собранная голова цепочки: pack встаёт над её вершиной (хвост за виновной); tag — имя
    дерева, когда две цепочки собираются одновременно."""
    where = ctx.mq_dir / f"mq-{os.getpid()}-chain{tag}"
    with TREE_LOCK:
        git(ctx.project, "worktree", "remove", "--force", str(where))
        proc = git(ctx.project, "worktree", "add", "--detach", str(where), base)
    if proc.returncode:
        raise Stop(6, f"временное дерево цепочки не создано: {proc.stderr.strip()}")
    chain: list = list(prefix or [])
    top = chain[-1].tip if chain else base
    try:
        for entry in pack:
            with capture(entry.out):
                try:
                    top = extend_chain(ctx, entry, chain, top, base, where, check_map)
                except Stop as stop:
                    entry.fate, entry.stop = "dropped", stop
                    if stop.message:
                        say(stop.message)
                except Exception:  # noqa: BLE001 — шаг одной ветки не роняет пачку
                    entry.report.fields["причина"] = "исключение"
                    entry.fate, entry.stop = "dropped", Stop(6, crash_text())
                    say(entry.stop.message)
    finally:
        with TREE_LOCK:
            git(ctx.project, "worktree", "remove", "--force", str(where))
    return chain


def run_prefix(ctx: Context, base: str, chain: list, count: int, shift: tuple = ()) -> GateRun:
    """Ворота на префиксе 1..count: красные — не исключение, а прогон с текстом и полями.
    shift — диапазоны сдвига master к выбору префикса (см. gate_chain)."""
    run = run_probe(ctx, base, chain[count - 1].tip, shift)
    apply_run(run, chain[:count])
    # Строка на каждый прогон: без неё виновную красной пачки не видно до выхода слиятеля (17.12).
    events.emit(SRC, "mq.префикс", "ok" if run.ok else "error", journal=MQ_JOURNAL, data={
        "пачка": pack_id(chain[0].name), "ветки": [e.branch for e in chain[:count]],
        "итог": "зелёный" if run.ok else "красный", "красные": run.fields.get("красные") or [],
        "пакет_судили": run.fields.get("пакет_судили", "")})
    return run


def run_probe(ctx: Context, base: str, tip: str, shift: tuple = ()) -> GateRun:
    """Прогон ворот на вершине tip, заявок не трогает: безопасен в потоке."""
    count_gate_round(ctx)
    scratch, buffer, ok = Report("-"), io.StringIO(), True
    with capture(buffer):
        try:
            run_gates(ctx, base, tip, scratch, [f"{base}..{tip}", *shift])
        except Stop as stop:
            if stop.code != 3:
                raise
            # Ветка «не хуже master» красных master не умножает и сливается: держание стопорило
            # и ветку-починку одной из двух красных (18.12). Чинить master зовёт его тревога.
            ok = blameless(scratch.fields)
            if ok:
                remember_red_tip(ctx, tip, scratch.fields["красны_на_master"])
            # И при своей поломке ветки: красный master поезд встретит раньше следующей пачки.
            if scratch.fields["красны_на_master"]:
                open_master_red(ctx, scratch.fields["красны_на_master"])
            say(stop.message)
    return GateRun(0, ok, scratch.fields, buffer.getvalue())


def apply_run(run: GateRun, chain: list) -> None:
    """Итог прогона — в заявки префикса chain (последняя из них — вершина прогона)."""
    run.count = len(chain)
    last = chain[-1]
    last.report.fields.update(ворота_с=run.fields.get("ворота_с"), выбор_с=run.fields.get("выбор_с"),
                              тяжёлых_с=run.fields.get("тяжёлых_с"))
    if "машина" in run.fields:
        for entry in chain:
            entry.report.fields["машина"] = run.fields["машина"]
    if "ворота" in run.fields:
        last.report.fields["ворота"] = run.fields["ворота"]
    for entry in chain:
        entry.report.fields.update(выбор=run.fields.get("выбор", []),
                                   красны_на_master=run.fields.get("красны_на_master", []))
    if run.ok:
        # Текст зелёного прогона выбрасывается, а отказ «читатели:» должен остаться в журнале.
        last.out.write("".join(line + "\n" for line in reader_lines(run.text)))
    else:
        last.red_run = run


def gate_chain(ctx: Context, base: str, chain: list, shift: tuple = ()) -> GateResult:
    """Бисекция пополам: ищет наименьший красный префикс — его последняя ветка виновна, префикс
    короче на одну зелёный. Снятие по одной с хвоста стоило до len(chain) прогонов на пачку, а
    красной бывает каждая третья ветка — пачка выходила дороже одиночек. Деление пополам — log2.
    Ведётся пара «зелёный префикс green_size < красный red_size»; середина берётся с округлением
    вверх: красная последняя (частый случай — свежая ветка) находится за два прогона.
    Перепрогонов не больше ⌈log2 len(chain)⌉ — потолка не нужно: пачку ограничивает её размер.
    shift — диапазон сдвига prev_tip..tip в выбор КАЖДОГО прогона: проверка, задетая только
    сдвигом, в выбор ветки не входит, и без него круг слил бы при известной красной.
    Красное только master'а прогон считает зелёным (run_probe): бисекции по нему нет."""
    if not chain:  # все ветки пачки выпали при сборке (конфликт) — судить нечего
        return GateResult([], [], 0)
    yield_to_release(ctx)
    whole = run_prefix(ctx, base, chain, len(chain), shift)
    if whole.ok:
        return GateResult(chain, [], 1)
    count, green_size, red_size = 1, 0, len(chain)
    while red_size - green_size > 1:
        middle = (green_size + red_size + 1) // 2
        count += 1
        yield_to_release(ctx)
        note_round(ctx, f"деление красной пачки: префикс {middle} из {len(chain)}")
        if run_prefix(ctx, base, chain, middle, shift).ok:
            green_size = middle
        else:
            red_size = middle
    return GateResult(chain[:green_size], chain[green_size:], count)


# Второй прогон спекулятивной пачки ждёт общее место пула столько секунд и не больше.
SPECULATIVE_SLOT_WAIT_SECONDS = 20


def gate_round(ctx: Context, base: str, chain: list, shift: tuple = ()) -> GateResult:
    """Судья круга: спекулятивная пачка (MQ_SPECULATIVE=1) или бисекция."""
    if ctx.speculative:
        return gate_speculative(ctx, base, chain, shift)
    return gate_chain(ctx, base, chain, shift)


def pool_has_room(ctx: Context) -> bool:
    """Свободно ли общее место пула для второго прогона. Нет каталога мест — пул не занят ничем."""
    folder = ctx.log_dir / "heavy-slots"
    if not folder.is_dir():
        return True
    for number in range(1, ctx.heavy_slots + 1):
        try:
            with open(folder / f"{number}.lock", "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
        except OSError:  # BlockingIOError — место занято
            continue
    return False


class Probe(NamedTuple):
    """Что судить: вершина, имена веток под ней и дерево вершины (ключ запомненных итогов)."""
    tip: str
    names: list
    tree: str


def hypothetical_tip(ctx: Context, base: str, current: list, skip: int) -> str | None:
    """Вершина цепочки без ветки skip: хвост за ней собирается поверх головы на копиях заявок.
    None — хвост на другой основе не лёг, догадка отпадает."""
    tail = [e.clone() for e in current[skip + 1:]]
    if not tail:
        return current[skip - 1].tip if skip else base
    try:
        built = build_chain(ctx, tail, base, False, prefix=current[:skip], tag="-spec")
    except Stop:
        return None
    return built[-1].tip if len(built) == len(current) - 1 else None


def spec_plan(current: list, green: int, red: int | None) -> list:
    """Что судить на этом круге на двух местах. Цель круга — сузить пару «зелёный префикс green <
    красный red»: без красного — целое и половина; ширина 2 — префикс и догадка «виновна верхняя
    красного префикса» (хвост уже собран без неё); шире — два префикса на третях."""
    size = len(current)
    if red is None:
        middle = (green + size + 1) // 2
        return [("prefix", size)] + ([("prefix", middle)] if green < middle < size else [])
    width = red - green
    if width == 2:
        # Догадка «виновна последняя красного префикса»: своё целое — если красный и есть вся цепочка,
        # тогда без неё остаётся сам префикс, уже судимый.
        return [("prefix", green + 1), ("without", green if red == size else red - 1)]
    return [("prefix", green + width // 3), ("prefix", green + (2 * width + 2) // 3)]


def tree_of(ctx: Context, trees: dict, tip: str) -> str:
    if tip not in trees:
        trees[tip] = rev(ctx.project, f"{tip}^{{tree}}") or tip
    return trees[tip]


def spec_probes(ctx: Context, base: str, current: list, plan: list, trees: dict) -> list:
    probes = []
    for kind, number in plan:
        if kind == "prefix":
            tip, names = current[number - 1].tip, [e.name for e in current[:number]]
        else:
            tip = hypothetical_tip(ctx, base, current, number)
            names = [e.name for i, e in enumerate(current) if i != number]
        if tip:
            probes.append(Probe(tip, names, tree_of(ctx, trees, tip)))
    return probes


def run_probes(ctx: Context, base: str, probes: list, shift: tuple) -> list:
    """Прогоны на двух потоках. Второму нужно общее место пула: нет места — идёт один. Упал один
    или выпуск ждёт — гасится и другой (его группа процессов убивается в run_in_slot)."""
    if len(probes) > 1 and not pool_has_room(ctx):
        probes = probes[:1]
    stop = threading.Event()

    def work(index: int, probe: Probe) -> GateRun:
        _local.cancel = stop
        _local.slot_wait = SPECULATIVE_SLOT_WAIT_SECONDS if index else None
        try:
            return run_probe(ctx, base, probe.tip, shift)
        except BaseException:
            stop.set()
            raise

    if len(probes) == 1:
        return [run_probe(ctx, base, probes[0].tip, shift)]
    with concurrent.futures.ThreadPoolExecutor(len(probes)) as pool:
        futures = [pool.submit(work, i, p) for i, p in enumerate(probes)]
        errors = [f.exception() for f in futures]
    real = [e for e in errors if e and not isinstance(e, ReleaseWaits)]
    if real:
        raise real[0]
    if any(errors):
        raise ReleaseWaits()
    return [f.result() for f in futures]


def gate_speculative(ctx: Context, base: str, chain: list, shift: tuple = ()) -> GateResult:
    """Деление красной пачки на двух местах сразу (план «поезд каждый час» Ф4.3, как Zuul).
    Бисекция gate_chain выбрасывает виновную и отдаёт хвост за ней следующей пачкой: полный круг
    ворот заново (44 красные пачки за 7 дней — 49 веток назад). Здесь хвост судится в этой же
    пачке: найдя виновную, цепочка собирается без неё, хвост поверх зелёной головы, а итог цепочки
    уже мог быть получен догадкой на втором месте.
    Итоги ключатся деревом вершины, а не sha: пересборка хвоста даёт те же деревья с новыми sha."""
    if not chain:
        return GateResult([], [], 0)
    by_name = {e.name: e for e in chain}
    results, trees, found = {}, {}, []
    current, green, red, red_run, runs = list(chain), 0, None, None, 0
    while current:
        yield_to_release(ctx)
        known = results.get(tree_of(ctx, trees, current[-1].tip))
        if red is None and known is not None:
            if known.ok:
                break
            red, red_run = len(current), known
        if red is not None and red - green == 1:
            found.append((current[green], red_run))
            tail = current[green + 1:]
            current = build_chain(ctx, tail, base, False, prefix=current[:green]) if tail else current[:green]
            red, red_run = None, None
            continue
        plan = spec_plan(current, green, red)
        probes = [p for p in spec_probes(ctx, base, current, plan, trees) if p.tree not in results]
        fresh = run_probes(ctx, base, probes, shift) if probes else []
        for probe, run in zip(probes, fresh):
            run.names = probe.names
            results[probe.tree] = run
        runs += len(fresh)
        if red is None:
            whole = results[tree_of(ctx, trees, current[-1].tip)]
            if whole.ok:
                break
            red, red_run = len(current), whole
        for number in sorted(n for kind, n in plan if kind == "prefix"):
            run = results.get(tree_of(ctx, trees, current[number - 1].tip))
            if run is None or number <= green or number >= red:
                continue
            if run.ok:
                green = number
            else:
                red, red_run = number, run
                break
    for entry, run in found:
        apply_run(run, [by_name[name] for name in run.names])
    if current:
        apply_run(results[tree_of(ctx, trees, current[-1].tip)], current)
    return GateResult(current, [entry for entry, _ in found], runs, tuple(e for e, _ in found))


def move_branch(ctx: Context, entry: Entry, target: str) -> bool:
    """Ветку помощника — на влитую вершину, если он не коммитил после подачи. reset --keep
    не трогает незакоммиченное: отказ — работа влита, ветка остаётся как была. Без дерева
    двигается сама ссылка со сверкой вершины подачи."""
    where = entry.tree["path"]
    if where is None:
        return git(ctx.project, "update-ref", f"refs/heads/{entry.branch}", target, entry.orig).returncode == 0
    if rev(where, "HEAD") != entry.orig:
        say("коммиты после подачи не влиты")
        return False
    proc = git(where, "reset", "--keep", target)
    if proc.returncode == 0:
        return True
    note = "ветка не переставлена: незакоммиченное пересекается с влитым"
    say(f"{proc.stderr.strip()}\n{note}")
    entry.report.fields["оставлено"] += [proc.stderr.strip(), note]
    return False


def finish_tree(ctx: Context, entry: Entry) -> None:
    try:
        tree = find_tree(ctx, entry.branch)
    except Stop:
        return
    if tree["path"] is None:
        return
    left = clean_helper_tree(ctx, tree)
    if left:
        say(left)
        entry.report.fields["оставлено"].append(left)


def guarded(entry: Entry, steps) -> int:
    """Шаги ветки после ff: исключение — итог 6 этой ветке, пачка идёт дальше."""
    with capture(entry.out):
        try:
            return steps()
        except Exception:  # noqa: BLE001
            entry.report.fields["причина"] = "исключение"
            say(crash_text())
            return 6


# Панель импортирует scripts/lib (config, harness_modes, process_state, process_library…):
# правка библиотеки так же остаётся вне памяти службы, как правка самой панели.
PANEL_CODE_DIRS = ("harness/panel/", "scripts/lib/")
PANEL_UNIT = "harness-panel.service"


def restart_panel_if_touched(entry: Entry) -> None:
    """Служба панели держит код, с которым её запустили: слитая правка её кода без
    перезапуска ждала бы его сутками (03.12 — шесть суток на коде 27.11). Право на этот
    restart у агента уже есть (sudoers 50-agent); отказ слияние не валит, а называется."""
    if not any(path.startswith(PANEL_CODE_DIRS) for _, path in entry.changes):
        return
    command = [*shlex.split(os.environ.get("HARNESS_SYSTEMCTL") or "sudo -n systemctl"), "restart", PANEL_UNIT]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        refusal = (done.stderr or done.stdout).strip() if done.returncode else ""
    except (OSError, subprocess.SubprocessError) as error:
        refusal = str(error)
    if refusal:
        text = f"панель не перезапущена ({' '.join(command)}): {refusal} — служба на прежнем коде"
        say(text)
        entry.report.fields["оставлено"].append(text)


@timed("слияние")
def deliver_merged(ctx: Context, entry: Entry, judged: str = "") -> int:
    """Ветка влита ff: пакет, ключи, дерево. Код итога. judged — у последней ветки слияния: пакет,
    с которым судили ворота, — после неё пакет обязан быть ему равен."""
    fields = entry.report.fields
    fields.update(sha_до=entry.before, sha_после=entry.tip, файлов=len(entry.changes))

    def steps() -> int:
        moved = move_branch(ctx, entry, entry.tip)
        remember_paths(ctx, entry.branch, entry.before, entry.tip, entry.changes)
        if entry.deleted:
            say("удалены в ветке, в пакете остаются (решает человек): " + ", ".join(entry.deleted))
        fields["не_перенесено"] = not_carried(ctx, entry.changes)
        if fields["не_перенесено"]:
            say("в пакет не перенесено:\n  " + "\n  ".join(fields["не_перенесено"]))
        fields["пакет_файлов"], failed_command = sync_package(
            ctx, entry.carry, entry.branch, entry.before, entry.tip)
        if failed_command is None:
            package_settled(ctx, entry.tip)
        if judged:
            name_package_drift(ctx, entry, judged)
        keys_refusal = deliver_new_keys(ctx, entry.before, entry.tip, entry.report)
        restart_panel_if_touched(entry)
        if moved:
            finish_tree(ctx, entry)
        if failed_command:
            say("слито, но пакет не закоммичен; доделать:\n" + failed_command)
            return 9
        if keys_refusal:
            say(keys_refusal)
            return 10
        return 0

    return guarded(entry, steps)


def deliver_settled(ctx: Context, entry: Entry, base: str) -> int:
    """Вклад ветки уже в master (слиятель убит после ff или помощник сдал слитое): итог 0
    без ворот; пустой вклад — ветку на base, иначе её дерево не уберётся никогда."""
    entry.report.fields.update(sha_до=base, sha_после=base, файлов=0)

    def steps() -> int:
        if entry.fate != "empty" or move_branch(ctx, entry, base):
            finish_tree(ctx, entry)
        return 0

    return guarded(entry, steps)


def reject_green(entry: Entry, stop: Stop) -> int:
    """ff не состоялся: зелёному префиксу — отказ git (код 4/6), ветки не тронуты."""
    with capture(entry.out):
        say(stop.message)
    if stop.code == 4:
        entry.report.fields["мешают"] = stop.files
    return stop.code


def blame(entry: Entry) -> int:
    """Виновная: поля и хвост ворот того прогона, где она последняя."""
    run = entry.red_run
    keys = ("причина", "красные", "не_прогнано", "ступень", "красны_на_master", "код_ступени", "хвост",
            "пакет_судили")
    entry.report.fields.update({k: run.fields[k] for k in keys if k in run.fields})
    entry.out.write(run.text)
    return 3


def narrow_regate(ctx: Context, base: str, chain: list, pack: list, span: str) -> bool:
    """Узкий повтор на вершине: pre-commit (судит дерево целиком и дешевле выбора) и выбор только
    по сдвигу span, правила — из дерева вершины. Поля прогона — в `узкий`, а не в `выбор`: выбор
    ветки судил прошлый круг, и итог его не теряет."""
    scratch, buffer, ok = Report("-"), io.StringIO(), True
    with capture(buffer):
        try:
            run_gates(ctx, base, chain[-1].tip, scratch, [span])
        except Stop as stop:
            if stop.code != 3:
                raise
            ok = False
            say(stop.message)
    narrow = {k: scratch.fields[k] for k in ("выбор", "красные", "ступень") if k in scratch.fields}
    chain[-1].report.fields.update(ворота_с=scratch.fields["ворота_с"], выбор_с=scratch.fields["выбор_с"],
                                    тяжёлых_с=scratch.fields["тяжёлых_с"])
    if "машина" in scratch.fields:
        chain[-1].report.fields["машина"] = scratch.fields["машина"]
    for entry in pack:
        entry.report.fields["узкий"] = narrow
        entry.report.fields["повторов_без_выбора"] += int(ok and not narrow["выбор"])
    text = buffer.getvalue()
    chain[-1].out.write(text if not ok else "".join(line + "\n" for line in reader_lines(text)))
    return ok


def writers_only(shift: list, chain: list, shift_data: list) -> bool:
    """Сдвиг master — только записи писателей (карта, журналы задач, данные смены — `данные_смены:`
    release-train.yaml): их коммит прошёл свой pre-commit, выбор их не раскрывает (читателей сверх
    потолка), а повтор стоит круга. Запись, которую правит и ветка, — уже не чужая: тогда ворота."""
    own = {path for entry in chain for _, path in entry.changes}
    notes = {path for path in shift
             if path not in cards.MAP_FILES and path != WEED_DETAILS and not task_journal(path)}
    return (all(any(fnmatch.fnmatchcase(path, pattern) for pattern in shift_data) for path in notes)
            and not notes & own)


def judge_round(ctx: Context, base: str, chain: list, pack: list, last) -> tuple:
    """Ворота круга → (итог, вершина судимого дерева). last — (имена, вершина, выборы веток)
    прошлого зелёного, но не влитого круга; None — первый круг или прошлый не зелёный целиком.

    Писатели карты и оркестратор двигают master каждые минуты, а круг ворот — 25–30 мин под
    нагрузкой: полный повтор на каждом сдвиге стоил ≈ 9,7 ч слиятеля за 48 ч. Порядок ветвей
    важен: «только картой» — раньше правил выбора, иначе стенды без ключа шли бы полным кругом."""
    tip = chain[-1].tip if chain else None
    # Пропуск или узкий повтор — только для той же цепочки, что судили: на повторе ветка могла
    # выпасть, и остаток никто не судил. Судимая цепочка непуста, так что пустая — тоже другая.
    if last is None or [e.name for e in chain] != last[0]:
        if last is not None:
            say(note_round(ctx, "цепочка изменилась после сдвига master: ворота повторяю"))
        return gate_round(ctx, base, chain), tip
    judged_tip = last[1]
    # Выбор ветки судил прошлый круг; begin_attempt его обнулил, а итог должен его нести.
    for entry, chosen in zip(chain, last[2]):
        entry.report.fields["выбор"] = chosen
    shift = shift_paths(ctx.project, judged_tip, tip)
    # Дерево не изменилось и вершина та же — ff ждал лок карты, master стоит: судить нечего.
    # Пустой сдвиг при новой вершине — master двинулся мимо дерева, это полный круг.
    shift_data = train_patterns(ctx.project, base, "данные_смены")
    if shift is not None and (shift or tip == judged_tip) and writers_only(shift, chain, shift_data):
        # Коммит карты прошёл свой pre-commit, карту ветки сверил build_chain; разность копится
        # от последнего судимого дерева.
        say(note_round(ctx, "master сдвинут только картой: ворота не повторяю"))
        for entry in pack:
            entry.report.fields["повторов_без_ворот"] += 1
        return GateResult(chain, [], 0), judged_tip
    span = (f"{judged_tip}..{tip}",)
    if shift is None or rules_moved(ctx.project, (base, judged_tip), shift):
        say(note_round(ctx, "сдвиг master задел правила выбора: полный круг"))
    else:
        note_round(ctx, f"сдвиг master ({len(shift)} файлов) вне правил выбора: узкий повтор")
        if narrow_regate(ctx, base, chain, pack, span[0]):
            return GateResult(chain, [], 1), tip
        note_round(ctx, "узкий повтор красный: круг ворот по сдвигу")
    # Тот же base и та же итерация: повтор не тратится, красная узкого входит в каждый прогон.
    return gate_round(ctx, base, chain, span), tip


# Писатель, пачкающий карту быстрее коммита, крутил бы пачку без конца: сверх предела сдвиги
# своими коммитами снова тратят обычные повторы.
OWN_SHIFTS_MAX = 20


def moved_only_by_queue(ctx: Context, base: str) -> bool:
    """master после base — только коммиты записей, сделанные этой очередью (и хоть один есть)."""
    moved = git_out(ctx.project, "rev-list", f"{base}..master").split()
    return bool(moved) and set(moved) <= ctx.own_commits


def judged_package(ctx: Context, result: GateResult, judged_tip: str) -> str:
    """Пакет, с которым судили зелёное. Ключ — дерево: сборка цепочки заново даёт то же дерево с новым
    sha. Прогонов не было (сдвиг только картой) — судили прошлую вершину, а не слитую."""
    tip = result.green[-1].tip if result.runs else judged_tip
    return ctx.judged_packages.get(rev(ctx.project, f"{tip}^{{tree}}") or "", "")


def run_pack(ctx: Context, pack: list, info: dict) -> None:
    # judged — кого судит круг; held — виновные и хвосты прошлых кругов: их вердикт уже есть.
    retries, last, judged, held, held_guilty = 0, None, pack, [], ()
    own_shifts = 0
    while True:
        # Карта коммитится до цепочки, чтобы ворота шли один раз; невалидную или под долгим
        # локом оставляем — мешает ли она, решит слияние.
        try:
            refusal = commit_dirty_map(ctx, pack[0].branch)
        except cards.LockBusy:
            refusal = None
        if refusal:
            say(refusal)
        base = rev(ctx.project, "master")
        for entry in judged:
            entry.begin_attempt(base)
        # Карта ветки сверяется на любом повторе: «только картой» решается уже после цепочки, а её
        # дерево build_chain снимает.
        chain = build_chain(ctx, judged, base, check_map=last is not None)
        started = time.monotonic()
        result, judged_tip = judge_round(ctx, base, chain, judged, last)
        spent = time.monotonic() - started
        if retries:
            for entry in pack:
                entry.report.fields["повторы_с"] = round(entry.report.fields["повторы_с"] + spent, 1)
        info["прогонов"] += result.runs
        stop, map_busy = None, False
        if result.green:
            expect_package(ctx, result.green)
            try:
                merged = fast_forward(ctx, result.green[-1].tip)
            except Stop as refused:
                stop, merged = refused, False
            except cards.LockBusy:
                merged, map_busy = False, True
            if not merged and stop is None:
                pause(ctx, "после_отказа_ff")
                own = not map_busy and own_shifts < OWN_SHIFTS_MAX and moved_only_by_queue(ctx, base)
                if own or retries < ctx.retries:
                    if own:
                        own_shifts += 1
                        say("master сдвинут только коммитами записей очереди: повтор не в счёт")
                    else:
                        retries += 1
                    # Виновная найдена: повтор судит только зелёный префикс — иначе сдвиг master
                    # картой гнал всю пачку полным кругом (30.11: три круга по 34–50 мин).
                    if result.rest:
                        judged, held, judged_tip = result.green, result.rest + held, result.green[-1].tip
                        held_guilty = result.guilty + held_guilty
                    last = ([e.name for e in result.green], judged_tip,
                            [e.report.fields["выбор"] for e in result.green])
                    continue
                if map_busy:
                    raise MapLockBusy()
                stop = Stop(6, f"master уходит из-под слияния: предел повторов {ctx.retries}")
        break
    guilty = result.guilty + held_guilty if ctx.speculative else None
    result = GateResult(result.green, result.rest + held, result.runs, guilty)
    write_json_atomic(batch_size_file(ctx),
                      {"размер": next_batch_size(batch_size(ctx), result, stop, ctx.batch_max)})
    for entry in pack:
        entry.report.fields["повторов"] = retries
    if result.green and stop is None:
        pause(ctx, "после_ff")
    judged_sha = judged_package(ctx, result, judged_tip) if result.green else ""
    for entry in result.green:
        entry.report.fields["пакет_судили"] = judged_sha
        after = judged_sha if entry is result.green[-1] else ""
        finish(ctx, entry, deliver_merged(ctx, entry, after) if stop is None else reject_green(entry, stop), info)
    settle_rest(ctx, pack, result, base, info)


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def blameless(fields: dict) -> bool:
    """Код 3 не по вине ветки: красные выбора есть, и каждая красна и на master. Красные
    pre-commit и «не дошли» сюда не попадают — их master не объясняет. Ступень нужна: красные
    pre-commit тоже лежат в «красные», и без неё они сошли бы за красные выбора."""
    reds = fields.get("красные") or []
    return (fields.get("ступень") == "выбор" and bool(reds)
            and set(reds) <= set(fields.get("красны_на_master") or []))


def unheld(branch: str, reason: str) -> None:
    events.emit(SRC, "mq.держание-снято", "skipped", journal=MQ_JOURNAL,
                data={"ветка": branch, "причина": reason})


def rebased_name(branch: str) -> str:
    return REBASED_PREFIX + branch.removeprefix(LEGACY_BRANCH_PREFIX)


def drop_rebased(ctx: Context, where: Path, branch: str) -> None:
    """Неудавшийся перенос: дерево и свежая rb-ветка (создана этим же переносом) убираются."""
    git(ctx.project, "worktree", "remove", "--force", str(where))
    git(ctx.project, "branch", "-D", branch)


def enqueue_rebased(ctx: Context, branch: str, where: Path) -> None:
    """Заявка на rb-ветку — той же формой, что пишет подача руками; ждущего итога у неё нет."""
    name = f"{time.time_ns()}-{os.getpid()}.json"
    write_json_atomic(ctx.queue_dir / "заявки" / name,
                      {"ветка": branch, "дерево": str(where), "pid": os.getpid(), "подано": now_iso(),
                       "попыток": 0, "одна": False, "сирота": 0, "слиятель": None, "orig_sha": None,
                       "первой": False})


def move_to_rebased(ctx: Context, entry: Entry) -> tuple[str, list]:
    """Перенос ветки на текущий master в rb-ветку со своим деревом. → (rb-ветка, []) или
    ("", [причина отказа, файлы конфликта…]). Исходная ветка не трогается: rb-ветка встаёт на её
    вершину и двигается сама."""
    target = rebased_name(entry.branch)
    if entry.branch.startswith(REBASED_PREFIX):
        return "", ["rb-ветку повторно не переношу: перенос был, конфликт остался"]
    where = ctx.mq_dir / target
    added = git(ctx.project, "worktree", "add", "-b", target, str(where), entry.orig)
    if added.returncode:
        return "", [f"дерево переноса не создано: {added.stderr.strip()}"]
    try:
        rebase_onto(where, rev(ctx.project, "master"), union=UNION_REGISTRIES)
    except Stop as stop:
        drop_rebased(ctx, where, target)
        return "", ["конфликт не снят очередью"] + stop.files
    enqueue_rebased(ctx, target, where)
    return target, []


def rebase_refused_conflict(ctx: Context, entry: Entry) -> None:
    """Ветка отказана конфликтом (код 1): очередь сама переносит её в rb-ветку и ставит заявку
    снова, а если не вышло — зовёт смену: иначе брошенную ветку не заметит никто (42 % итогов
    за 12 ч). Одна попытка на ветку: rb-ветку и ветку, чья rb уже есть, повторно не переносят."""
    if not ctx.conflict_rebase or entry.stop.code != 1 or not entry.orig:
        return
    target, refusal = move_to_rebased(ctx, entry)
    if target:
        entry.report.fields["перенесено"] = target
        say(f"перенесено → {target}: заявка поставлена снова")
        return
    files = entry.stop.files or refusal[1:]
    say("перенос не удался: " + refusal[0])
    write_alarm(ctx, REBASE_KEY_PREFIX + entry.branch,
                f"Очередь не перенесла ветку {entry.branch} после конфликта",
                f"{refusal[0]}. Ветка: {entry.branch}. Файлы конфликта: {', '.join(files) or 'не названы'}. "
                "Перенос руками: rebase на master в rb-ветку и подача.")


def settle_rest(ctx: Context, pack: list, result: GateResult, base: str, info: dict) -> None:
    """Все, кроме влитых: выпавшие — со своим кодом, виновная — 3, хвост — назад в очередь
    (у спекулятивной пачки хвост судился в ней же: назад идут только вклад-уже-у-соседей)."""
    for entry in pack:
        if entry.done:
            continue
        if entry.fate == "dropped":
            with capture(entry.out):
                rebase_refused_conflict(ctx, entry)
            finish(ctx, entry, entry.stop.code, info)
        elif entry.fate in ("in_master", "empty"):
            finish(ctx, entry, deliver_settled(ctx, entry, base), info)
        elif entry in result.guilty:
            finish(ctx, entry, blame(entry), info)
        elif entry.fate == "neighbour":
            send_back(ctx, entry, info, "сосед")
        else:
            send_back(ctx, entry, info, "хвост")


def hackathon_values(ctx: Context) -> dict:
    """Конфиг, по которому судится режим хакатона для проекта очереди."""
    machine = config.из_файла(f"{config.корень_машины()}/install.conf").get("PROJECT_DIR", "").rstrip("/")
    own = bool(machine) and os.path.realpath(ctx.project) == os.path.realpath(machine)
    return hackathon.machine_values() if own else config.из_файла(config.путь_harness_conf())


def direct_only(ctx: Context) -> bool:
    """Хакатон на всю копию и правило слияния «сразу»: ворота ветки — pre-commit и её прямые пробы."""
    return (hackathon is not None and hackathon.covers(None, hackathon_values(ctx))
            and hackathon.rule("слияние") == "сразу")


def fast_judge(ctx: Context):
    """Судья быстрого пути: правило слияния «сразу», режим действует на пути, рычагов хакатона нет.
    Проект машины судится по конфигу МАШИНЫ: окружение не включает режим на настоящем master (И-2).
    Иной проект (стенд) — по конфигу, что читает очередь: живой хакатон машины на него не действует."""
    values = hackathon_values(ctx)
    # Сначала «режим действует»: правила режима (modes.yaml) читаются, только когда он включён —
    # каталог механизма без modes.yaml (стенд runner) без хакатона идёт прежним путём, а не падает.
    # Файлы пакета — прежним путём: их судит список «сходимость», а красную master от своей
    # отличает только он (learn_master), и только он гонит проверки на runner.
    converge = select_checks.convergence_names(ctx.project)
    return lambda paths: (hackathon.covers(paths, values) and hackathon.rule("слияние") == "сразу"
                          and not hackathon.touches_harness_guards(paths)
                          and not (converge and select_checks.package_files(paths)))


def branch_paths(ctx: Context, entry: Entry) -> list[str]:
    proc = git(ctx.project, "diff", "--name-only", "-z", f"master...{entry.orig}")
    return [path for path in proc.stdout.split("\0") if path] if proc.returncode == 0 else []


def fast_lane(ctx: Context, pack: list, info: dict) -> None:
    """Хакатон (спека С3): ветка проходит pre-commit и свои прямые пробы и сразу сливается. Коммит
    помощника идёт лёгким путём хука, полный pre-commit ветки — только здесь; красная master ветку
    не держит — виновная получает код 3 без бисекции и держания."""
    for entry in pack:
        yield_to_release(ctx)
        entry.report.fields["путь"] = "хакатон"
        retries, judged = 0, None
        while True:
            try:
                refusal = commit_dirty_map(ctx, entry.branch)
            except cards.LockBusy:
                refusal = None              # мешает ли грязная карта, решит слияние
            if refusal:
                say(refusal)
            base = rev(ctx.project, "master")
            entry.begin_attempt(base)
            build_chain(ctx, [entry], base, check_map=True)
            if entry.fate != "dropped":
                gated = gated_before(ctx, entry, base, judged)
                judge_direct(ctx, entry, base, gated)
                judged = judged if gated else entry.tip     # сдвиги копятся от судимой вершины
            info["прогонов"] += 1
            code, map_busy = entry.stop.code if entry.fate == "dropped" else None, False
            if code is None:
                expect_package(ctx, [entry])
                try:
                    merged = fast_forward(ctx, entry.tip)
                except Stop as refused:
                    code, merged = reject_green(entry, refused), False
                except cards.LockBusy:
                    merged, map_busy = False, True
                if merged:
                    code = None
                elif code is None:
                    pause(ctx, "после_отказа_ff")
                    if retries < ctx.retries:
                        retries += 1
                        continue
                    if map_busy:
                        raise MapLockBusy()
                    code = 6
            entry.report.fields["повторов"] = retries
            finish(ctx, entry, deliver_merged(ctx, entry, entry.report.fields["пакет_судили"])
                   if code is None else code, info)
            break


def gated_before(ctx: Context, entry: Entry, base: str, judged: str | None) -> bool:
    """Pre-commit ветки в силе после ухода master: сдвиг от судимой вершины не задел ни файлов
    ветки, ни правил выбора. Карта и журналы задач не в счёт — карту сверил build_chain."""
    shift = shift_paths(ctx.project, judged, entry.tip) if judged else None
    if shift is None or rules_moved(ctx.project, (base, judged), shift):
        return False
    own = {path for _, path in entry.changes if path not in cards.MAP_FILES
           and path != WEED_DETAILS and not task_journal(path)}
    return not own & set(shift)


@timed("ворота")
def judge_direct(ctx: Context, entry: Entry, base: str, gated: bool = False) -> None:
    """Pre-commit (gated — уже зелёный) и прямые пробы ветки во временном дереве; красная —
    entry.fate «dropped» с кодом 3."""
    tip, fields = entry.tip, entry.report.fields
    with STATE_LOCK:
        number = next(_tree_numbers)
    where = ctx.mq_dir / f"mq-{os.getpid()}-{int(time.time())}-{number}"
    with TREE_LOCK:
        proc = git(ctx.project, "worktree", "add", "--detach", str(where), base)
    if proc.returncode:
        raise Stop(6, f"временное дерево не создано: {proc.stderr.strip()}")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    env.update(gate_env(ctx.project, base, tip))
    try:
        with capture(entry.out):
            checkout = git(where, "read-tree", "--reset", "-u", tip)
            if checkout.returncode:
                fields.update(причина="не развёрнута", ступень="выбор")
                raise Stop(3, f"ворота не запущены: ветка не развёрнута: {checkout.stderr.strip()}")
            if gated or checked_tree(ctx, tip):
                fields["ворота_с"] = 0
            else:
                run_pre_commit(ctx, where, env, entry.report)
            picked = subprocess.run([sys.executable, str(HERE / "select-checks.py"), "--корень", str(where),
                                     "--диапазон", f"{base}..{tip}", "--прямые"],
                                    capture_output=True, text=True, errors="replace")
            if picked.returncode:
                fields.update(причина="нет выбора", ступень="выбор")
                raise Stop(3, f"выбор проверок не получен: {picked.stderr.strip()}")
            with capture(entry.out):
                for line in reader_lines(picked.stderr):
                    say(line)
            names = merge_fast.direct_names(picked.stdout)
            fields["выбор"] = names
            if not names:
                return
            if ctx.slot_package:
                fields["пакет_судили"] = package_view(ctx, base, tip)
            code, output, fields["выбор_с"] = run_in_slot(where, names, env, ctx.project, lambda: beat(ctx),
                                                        lambda: release_waits(ctx), judged_slot(ctx, entry.report))
            fields["тяжёлых_с"] = heavy_seconds(output)
            if code:
                say("\n".join(output.splitlines()[-40:]))
                unrun = unrun_names(output)
                fields.update(refusal(code, output, [n for n in red_names(output) if n not in unrun]))
                if unrun:
                    fields["не_прогнано"] = unrun
                raise Stop(3, "ворота красные")
    except Stop as stop:
        entry.fate, entry.stop = "dropped", stop
        if stop.message:
            with capture(entry.out):
                say(stop.message)
    finally:
        with TREE_LOCK:
            git(ctx.project, "worktree", "remove", "--force", str(where))


def split_fast(ctx: Context, pack: list) -> tuple[list, list]:
    """(быстрые, остальные). Нет режима хакатона или проекта в контексте — всё идёт прежним путём."""
    if hackathon is None or getattr(ctx, "project", None) is None:
        return [], pack
    return merge_fast.split_pack(pack, lambda entry: branch_paths(ctx, entry), fast_judge(ctx))


def fast_lane_safely(ctx: Context, pack: list, rest: list) -> bool:
    """Исключение вне шагов одной ветки: не получившие итог (и быстрые, и rest той же пачки) — назад
    в очередь, слиятель выходит с кодом 6; выпуск ждёт замок — все не слитые назад, rest не гоним.
    Истина — быстрая дорожка прошла нормально и rest можно вести прежним путём."""
    info = pack_info(pack)
    mark_pack(ctx, pack)
    try:
        fast_lane(ctx, pack, info)
    except MapLockBusy:
        say("лок карты занят и на последнем повторе: быстрые заявки вернулись в очередь")
        for entry in pack:
            if not entry.done:
                send_back(ctx, entry, info, "лок-карты")
    except ReleaseWaits:
        say("выпуск ждёт замок: быстрый путь прекращён, заявки вернулись в очередь")
        for entry in pack + rest:
            if not entry.done:
                send_back(ctx, entry, info, "выпуск")
        return False
    except Exception as exc:  # noqa: BLE001
        trace = "\n".join(traceback.format_exc().splitlines()[-12:])
        for entry in pack + rest:
            if not entry.done:
                send_back(ctx, entry, info, "исключение")
        raise Stop(6, f"слиятель упал вне шагов ветки, заявки вернулись в очередь:\n{trace}") from exc
    finally:
        mark_pack(ctx, None)
    return True


def run_pack_safely(ctx: Context, pack: list) -> None:
    """Исключение вне шагов одной ветки: не получившие итог — назад в очередь, слиятель
    выходит с кодом 6 (сирота не растёт: заявка не виновата)."""
    info = pack_info(pack)
    mark_pack(ctx, pack)
    try:
        run_pack(ctx, pack, info)
    except MapLockBusy:
        say("лок карты занят и на последнем повторе: пачка не отказана, заявки вернулись в очередь")
        for entry in pack:
            if not entry.done:
                send_back(ctx, entry, info, "лок-карты")
    except ReleaseWaits:
        # Доказанные зелёные тоже назад: слияние и выпуск в одно время не идут.
        say("выпуск ждёт замок: пачка прекращена, заявки вернулись в очередь")
        sent = [send_back(ctx, entry, info, "выпуск") for entry in pack if not entry.done]
        if max(r["уступок_пачки"] for r in sent) >= RELEASE_YIELD_ALARM:
            write_alarm(ctx, f"merge-queue:release-yield:{info['id']}",
                        f"Очередь слияния: пачка {info['id']} уступает выпуску снова и снова",
                        f"Пачка {info['id']} ({', '.join(info['ветки'])}) уступила выпуску "
                        f"{RELEASE_YIELD_ALARM} раз: выпуск и очередь мешают друг другу.")
    except Exception as exc:  # noqa: BLE001
        trace = "\n".join(traceback.format_exc().splitlines()[-12:])
        sent = [send_back(ctx, entry, info, "исключение") for entry in pack if not entry.done]
        if any(r["падений"] >= ctx.return_limit for r in sent):
            where = traceback.extract_tb(exc.__traceback__)[-1].name
            write_alarm(ctx, f"merge-queue:crash:{type(exc).__name__}:{where}",
                        f"Очередь слияния: слиятель падает в {where} ({type(exc).__name__})",
                        f"Заявки {', '.join(r['ветка'] for r in sent)} лежат в держатся/ с причиной "
                        f"«падение», вернуть — новой подачей или mv.\n{trace}")
        raise Stop(6, f"слиятель упал вне шагов ветки, заявки вернулись в очередь:\n{trace}") from exc
    finally:
        mark_pack(ctx, None)


def alarm_file(ctx: Context, key: str) -> Path:
    return ctx.queue_dir / "тревоги" / f"{key.replace(':', '_')}.json"


def write_alarm(ctx: Context, key: str, title: str, text: str) -> None:
    """Метка тревоги: карточку заводит дежурный (watch_queue_alarms) — alert-task.py отказывает
    зову из сессии, а слиятель чаще всего потомок сессии помощника."""
    write_json_atomic(alarm_file(ctx, key), {"ключ": key, "заголовок": title, "текст": text})


def watch_queue_alarms(ctx: Context) -> None:
    """Дежурный: метки тревог слиятеля — в карточки alert-task.py; принятую метку снимаем. Повтор
    того же ключа alert-task.py считает повтором, а не новой карточкой. Отказ потолка кончает
    заход этого сторожа: 22.12 сорок меток переноса звали писателя по кругу каждые 10 минут."""
    alert = ctx.project / "scripts" / "alert-task.py"
    if not alert.is_file():
        return
    full = set()
    for name in list_names(ctx.queue_dir / "тревоги"):
        try:
            mark = json.loads((ctx.queue_dir / "тревоги" / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        watcher = REBASE_WATCHER if mark["ключ"].startswith(REBASE_KEY_PREFIX) else "merge-queue-duty"
        if watcher in full:
            continue
        code = call_alert(ctx, [f"--key={mark['ключ']}", "--watcher", watcher,
                                "--title", mark["заголовок"], "--text", mark["текст"]])
        if code == 0:
            (ctx.queue_dir / "тревоги" / name).unlink(missing_ok=True)
        elif code == ALERT_CEILING:
            full.add(watcher)


def rebase_marks(ctx: Context) -> dict[str, Path]:
    """Ключ → метка тревоги переноса, которую карта ещё не приняла."""
    found = {}
    for name in list_names(ctx.queue_dir / "тревоги"):
        path = ctx.queue_dir / "тревоги" / name
        try:
            key = json.loads(path.read_text(encoding="utf-8"))["ключ"]
        except FileNotFoundError:
            continue
        if key.startswith(REBASE_KEY_PREFIX):
            found[key] = path
    return found


def rejected_branches(ctx: Context) -> list[dict] | None:
    """Ветки, что отказаны или выпали из очереди, — без срока: срок брошенной судит watch_abandoned.
    None — карта не разобралась: открытых тревог не видно, и гасить по такому суду нельзя."""
    try:
        return abandoned.find(ctx.queue_dir, ctx.project, ctx.log_dir / f"{MQ_JOURNAL}.jsonl",
                              ctx.project / "dev-map.yaml", 0, ctx.abandoned_window,
                              marks=set(rebase_marks(ctx)))
    except abandoned.yaml.YAMLError:
        say("карта не разобрана: суд отказанных веток ждёт следующего захода")
        return None


def settle_rebase_alarms(ctx: Context, rejected: list[dict]) -> None:
    """Дежурный: тревога «очередь не перенесла ветку» держится, пока ветка отказана. Слита, снята
    или подана снова — метка снимается, тревога гаснет: гасить её было некому."""
    if not (ctx.project / "scripts" / "alert-task.py").is_file():
        return
    red = {REBASE_KEY_PREFIX + name for item in rejected for name in item["имена"]}
    for key, path in rebase_marks(ctx).items():
        if key not in red:
            path.unlink(missing_ok=True)
    call_alert(ctx, ["--settle", REBASE_KEY_PREFIX, "--red", *sorted(red)])


def watch_abandoned(ctx: Context, rejected: list[dict]) -> None:
    """Дежурный: ветки, отказанные или выпавшие из очереди и не поданные снова, — тревога-карточка
    на каждую, событие и снимок для статуса. Переподачи нет: отказ воротами требует починки."""
    found = [item for item in rejected if time.time() - item["ждёт_с"] > ctx.abandoned_hours * 3600]
    emit = lambda item: events.emit(SRC, "mq.брошена", "error", journal="merge-queue-duty", data=item)  # noqa: E731
    abandoned.watch(ctx.queue_dir, found, lambda argv: call_alert(ctx, argv), emit, rejected)


def requeue_held(ctx: Context, name: str, request: dict) -> None:
    """Лежащая по падению — назад в заявки/ под прежним именем (встанет в голову) по подаче
    ветки. Старый итог снимается: иначе ждущий новой подачи прочёл бы его."""
    # Подача помощника идёт без замка, слиятель — под замком: заявку забирает тот, чей rename
    # успел. Проигравший видит FileNotFoundError и ждёт итог, как при обычной подаче. Временное
    # имя `.tmp-` скрыто от list_names, а файл в держатся/ под прежним именем не пишется.
    held, claim = ctx.queue_dir / HELD / name, ctx.queue_dir / HELD / f".tmp-claim-{name}"
    try:
        os.rename(held, claim)
    except FileNotFoundError:
        return
    if request.pop("причина", None) == "падение":
        # Метки красной master старой пачки: по ним круг после падения прошёл бы без ворот.
        request.pop("красны_на_master", None)
        request.pop("sha_ветки", None)
    request["падений"] = 0
    request["подано"] = now_iso()
    write_json_atomic(claim, request)
    (ctx.queue_dir / "заявки").mkdir(parents=True, exist_ok=True)
    os.rename(claim, ctx.queue_dir / "заявки" / name)
    (ctx.queue_dir / "итоги" / name).unlink(missing_ok=True)


def master_red_names(ctx: Context) -> set[str]:
    """Проверки, которые запомненные итоги master числят красными на нынешнем master."""
    where = ctx.mq_dir / f"mq-{os.getpid()}-held"
    proc = git(ctx.project, "worktree", "add", "--detach", str(where), "master")
    if proc.returncode:
        raise Stop(6, f"временное дерево не создано: {proc.stderr.strip()}")
    try:
        return {name for name, verdict in master_verdicts(ctx, where).items() if verdict["красна"]}
    finally:
        git(ctx.project, "worktree", "remove", "--force", str(where))


QUARANTINE = "harness/config/gates-quarantine.yaml"


def renew_quarantine(ctx: Context) -> None:
    """Срок карантина держит очередь, а не поезд: записи, чей срок кончается в окне, продлеваются
    один раз (gates-quarantine.py --продлить); правка файла уходит коммитом очереди."""
    path = ctx.project / QUARANTINE
    if not path.is_file():
        return
    before = path.read_bytes()
    done = subprocess.run([sys.executable, str(HERE / "gates-quarantine.py"), "--продлить",
                           "--карантин", str(path), "--карта", str(ctx.project / MAP)],
                          capture_output=True, text=True, timeout=120)
    for line in done.stdout.splitlines():
        say(f"карантин: {line.strip()}")
    if path.read_bytes() == before:
        return
    problem = commit_main_files(ctx, [QUARANTINE], "продление карантина",
                                "Карантин ворот: автопродление записей, чей срок кончается в окне\n")
    if problem:
        say(problem)


def held_expired(ctx: Context, request: dict) -> bool:
    return time.time() - requested_at({"подано": request.get("держится_с")}) > ctx.blameless_ttl


def drop_expired(ctx: Context) -> None:
    """Вышедшие по сроку снимаются; ветка и дерево не трогаются. Зовётся в начале слиятеля и
    уборки, а не после пачки: только что удержанную заявку снимать рано. Следом — продление
    записей карантина, чей срок кончается в окне."""
    for name in list_names(ctx.queue_dir / HELD):
        request = read_request(ctx, HELD, name)
        if request and held_expired(ctx, request):
            (ctx.queue_dir / HELD / name).unlink(missing_ok=True)
            unheld(request["ветка"], "срок")
    renew_quarantine(ctx)  # те же сроки: держания снимаются, записи карантина продлеваются


def release_due(ctx: Context, own: str) -> bool:
    """Замок отпускается, когда заявка слиятеля получила итог или пропала либо очередь пуста:
    иначе его вызывающий простаивал бы, а publish и memory-commit голодали."""
    return locate(ctx, own) != "заявки" or not list_names(ctx.queue_dir / "заявки")


@timed("взятие")
def commit_memory(ctx: Context) -> None:
    """Память — до пачки: под замком очереди демон памяти коммит откладывает, и пачки подряд
    держали бы его без конца. Карту коммитит run_pack сам (commit_dirty_map)."""
    demon = ctx.project / "harness" / "demons" / "memory-commit.sh"
    if demon.is_file():
        done = subprocess.run(["bash", str(demon)], cwd=ctx.project, capture_output=True, text=True,
                              env={**git_env(), "MERGE_QUEUE_LOCK_HELD": str(queue_lock.path(ctx.log_dir))})
        say(f"память до пачки: код {done.returncode}")


def serve(ctx: Context, own: str) -> None:
    """Слиятель: пачка за пачкой, пока не получит итог заявка, которую ждёт его вызывающий."""
    beat(ctx)
    settling = start_settling(ctx)
    sweep_old_results(ctx)
    resolve_orphans(ctx)
    drop_expired(ctx)
    while True:
        restart_clock()
        try:
            prepare_pack(ctx)
        except Stop as stop:
            reject_own(ctx, own, stop)
            break
        pause(ctx, "перед_забором")
        pack = [] if release_waits(ctx) else claim_pack(ctx)
        if not pack:
            break
        beat(ctx)
        pause(ctx, "после_забора")
        commit_memory(ctx)
        fast, rest = split_fast(ctx, pack)
        if fast and not fast_lane_safely(ctx, fast, rest):
            rest = []
        if rest:
            if fast:
                restart_clock()
            run_pack_safely(ctx, rest)
        # Новый код — замок отпускаем: его вызывающий перезапустится (await_result).
        if release_due(ctx, own) or code_changed():
            break
    finish_settling(settling)
    pause(ctx, "перед_отпуском")


# ───────────────────────────── предпроверка подачи ─────────────────────────────
# Отказы, которые очередь выносит часами (пачка, ворота), — за секунды до заявки: конфликт с master,
# который очередь не снимает сама, карта и пайплайн по трейлеру, тексты мутаций в коде ветки, следы установки
# в файлах для пакета, неотслеживаемые файлы основного дерева на месте новых файлов ветки. Судьи те же,
# что у ворот очереди (pre-commit-gate.sh --devmap-only, mutation-probe.sh --сверить-тексты,
# check-public-clean.py --файлы), а пайплайн — его трейлерная часть; проверки всего дерева — команды
# gates.sh по списку предпроверка_дерева, сверки реестра — по предпроверка_по_входам, если их входы задеты. Дерево слияния — git merge-tree, файлы — blob'ами, без
# `git worktree`; судьи идут одновременно, каждый под пределом времени.
# Красное и на master ветку не держит, но называется строкой. Судья без вердикта (упал, снят, не уложился) —
# находка, а не «чисто».

MUTATION_TABLES = (("harness/config/invariants.yaml", "инварианты", "HARNESS_INVARIANTS"),
                   ("harness/config/probe-mutations.yaml", "пробы", "HARNESS_PROBE_MUTATIONS"))
PRESUBMIT_TAIL_LINES = 12
TREE_CHECKS_KEY = "предпроверка_дерева"
# Сверки, которые зовутся, только если их берут дешёвые правила выбора по файлам ветки.
INPUT_CHECKS_KEY = "предпроверка_по_входам"
# Собранные документы, которые дерево предпроверки строит заново перед этими сверками, как очередь после rebase.
REBUILT_KEY = "предпроверка_пересобрать"
CODE_SUFFIXES = (".sh", ".py")
# Данные самих проверок дерева (список исключений судьи) лежат здесь: их правка судится, как правка кода.
JUDGE_DATA = ("harness/config/", ".yaml")
EXPIRED_CODE = 124
TEXTS_DONE = "=== сверка текстов: мутаций "
NO_VERDICT = "проверка не исполнилась"


class Finding(NamedTuple):
    kind: str
    where: str
    todo: str

    def line(self) -> str:
        return f"предпроверка: {self.kind} · {self.where} — {self.todo}"


def say_not_judged(what: str) -> None:
    say(f"предпроверка: не судила · {what}")


def merge_preview(project: Path, master: str, tip: str) -> tuple[str, list[str]]:
    """Дерево слияния ветки с master и конфликтные файлы — без дерева и без индекса (git merge-tree)."""
    proc = git(project, "merge-tree", "--write-tree", "--name-only", "-z", "--no-messages", master, tip)
    if proc.returncode not in (0, 1):
        raise Stop(6, f"предпроверка: git merge-tree отказал: {proc.stderr.strip()}")
    tree, *files = [part for part in proc.stdout.split("\0") if part]
    return tree, files


def run_judge(ctx: Context, where: Path, argv: list, env: dict, given: str = "") -> subprocess.CompletedProcess:
    """Судья под пределом времени; истёк — снята вся его группа, код EXPIRED_CODE. Вывод — в файлы:
    трубу держал бы открытой потомок, ушедший из группы, и предел не действовал бы."""
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        source.write(given.encode())
        source.seek(0)
        proc = subprocess.Popen(argv, cwd=where, env=env, stdin=source, stdout=out, stderr=err,
                                start_new_session=True)
        try:
            code, late = proc.wait(timeout=ctx.judge_seconds), ""
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            code, late = EXPIRED_CODE, f"\nне уложилась в {ctx.judge_seconds:g} с"
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read().decode("utf-8", "replace"))
    return subprocess.CompletedProcess(argv, code, texts[0], texts[1] + late)


def judge_tail(proc: subprocess.CompletedProcess) -> str:
    return "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-PRESUBMIT_TAIL_LINES:])


def has_verdict(proc: subprocess.CompletedProcess) -> bool:
    """Вердикт судьи — код 0 или 1; код 1 даёт и упавший python, его выдаёт traceback."""
    crashed = re.search(r"^Traceback \(most recent call last\)", proc.stderr, re.M)
    return proc.returncode == 0 or (proc.returncode == 1 and not crashed)


def is_red(proc: subprocess.CompletedProcess) -> bool:
    return proc.returncode != 0 and has_verdict(proc)


def no_verdict(name: str, proc: subprocess.CompletedProcess) -> Finding:
    return Finding(NO_VERDICT, name, f"вердикта нет, код {proc.returncode}:\n{judge_tail(proc)}")


def read_blobs(where: Path, ref: str, paths: list[str]) -> list[bytes | None]:
    """Файлы ref одним процессом git, в порядке paths; None — файла в ref нет."""
    proc = subprocess.run(["git", "-C", str(where), "cat-file", "--batch"], env=git_env(), capture_output=True,
                          input="".join(f"{ref}:{path}\n" for path in paths).encode())
    if proc.returncode:
        raise Stop(6, f"предпроверка: файлы {ref} не прочитаны: {proc.stderr.decode('utf-8', 'replace').strip()}")
    stream, found = io.BytesIO(proc.stdout), []
    for _ in paths:
        header = stream.readline()
        if header.endswith(b" missing\n"):
            found.append(None)
            continue
        _, kind, size = header.split()
        raw = stream.read(int(size))
        stream.read(1)
        found.append(raw if kind == b"blob" else None)
    return found


def export_blobs(ctx: Context, ref: str, paths, target: Path, package_sha: str | None = None) -> None:
    """Файлы ref (без дерева и индекса) — в каталог target под теми именами, какими их зовут данные.
    Предмет, живущий только в пакете, — из коммита package_sha, как у ворот очереди (package_view):
    незакоммиченное там не судится."""
    own, packaged = {}, {}
    for name in dict.fromkeys(paths):
        path = select_checks.tree_path(name)
        if path is not None:
            own[name] = path
        else:
            packaged[name] = name.removeprefix(select_checks.PACKAGE_ROOT)
    for where, at, names in ((ctx.project, ref, own), (ctx.package, package_sha, packaged)):
        if not (names and at):
            continue
        for name, raw in zip(names, read_blobs(where, at, list(names.values()))):
            if raw is not None:
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                (target / name).write_bytes(raw)


def map_findings(ctx: Context, env: dict, folder: Path, map_raw: bytes, master_map: bytes | None) -> list[Finding]:
    """Карта дерева слияния — судьёй pre-commit (схема и долг хакатона), файлом из blob, без дерева.
    Карта master красна тем же судьёй — беда не ветки."""
    def judged(name: str, raw: bytes) -> subprocess.CompletedProcess:
        (folder / name).write_bytes(raw)
        return run_judge(ctx, ctx.project, ["bash", "scripts/pre-commit-gate.sh", "--devmap-only",
                                            str(folder / name)], env)

    proc = judged("branch-map.yaml", map_raw)
    if proc.returncode == 0:
        return []
    if not has_verdict(proc):
        return [no_verdict("судья карты", proc)]
    if master_map is not None and is_red(judged("master-map.yaml", master_map)):
        say_not_judged(f"{MAP}: красна и на master")
        return []
    return [Finding("карта", MAP, "карта ветки поверх master не проходит судью карты:\n" + judge_tail(proc))]


def card_index(node, found: dict | None = None) -> dict:
    """{id: карточка} любой вложенности карты."""
    found = {} if found is None else found
    if isinstance(node, dict):
        if "id" in node and "status" in node:
            found.setdefault(node["id"], node)
        for value in node.values():
            card_index(value, found)
    elif isinstance(node, list):
        for value in node:
            card_index(value, found)
    return found


def pipeline_findings(trailers: str, map_raw: bytes | None) -> list[Finding]:
    """Трейлер Dev-Map ветки против карты ветки поверх master — та часть суда гейта пайплайна
    (scripts/check-pipeline.py: tasks_to_judge, проверить_взятие), на которой отказали 13 из 16 «пайплайнов»
    13.12: карточка есть в карте, она не в plan и не в беклоге, глубина не заготовка автомата. Целый
    check-pipeline.py на дереве — минуты; полный суд остаётся у ворот очереди."""
    if not trailers:
        return []
    try:
        index = card_index(load_yaml(map_raw))
    except yaml.YAMLError:
        index = {}
    found = []
    for task_id in trailers.split():
        card = index.get(task_id)
        depth = (card or {}).get("глубина")
        if card is None:
            todo = "карточки нет в карте: завести её или поправить трейлер Dev-Map"
        elif card.get("status") in ("plan", "беклог"):
            todo = f"карточка в статусе {card.get('status')}: взять в wip/test с глубиной и spec:, затем подать"
        elif isinstance(depth, dict) and depth.get("кем") == "автомат":
            todo = "глубина — заготовка автомата: переподписать поле «кем» словом «смена»"
        else:
            continue
        found.append(Finding("пайплайн", task_id, todo))
    return found


def table_entries(raw: bytes | None, key: str) -> dict | None:
    """{ключ записи: запись} таблицы мутаций; None — таблица не разобрана."""
    try:
        data = (load_yaml(raw) or {}).get(key) if raw else None
    except yaml.YAMLError:
        return None
    if isinstance(data, list):
        return {str(item.get("id")): item for item in data if isinstance(item, dict)}
    return {str(name): item or {} for name, item in data.items()} if isinstance(data, dict) else {}


def entry_files(item: dict) -> list[str]:
    files = item.get("файл", item.get("механизм"))
    return [str(f) for f in (files if isinstance(files, list) else [files]) if f]


class TextTable(NamedTuple):
    """Выбранные записи одной таблицы мутаций: variable — переменная прибора с её путём."""
    variable: str
    key: str
    master: dict
    branch: dict


def touched_tables(project: Path, master: str, tree: str, changed: set[str],
                   conflicts: list[str]) -> tuple[list[TextTable], list[Finding]]:
    """Записи, чьи файлы ветка тронула или которые ветка сама поменяла: только их сверка — дело ветки.
    Таблица с маркерами конфликта не читается; сломанная веткой — находка."""
    tables, found = [], []
    for path, key, variable in MUTATION_TABLES:
        if path in conflicts:
            say_not_judged(f"тексты мутаций {path}: конфликт в таблице снимает очередь, тексты сверят ворота")
            continue
        old_raw, new_raw = (blob(project, ref, path) for ref in (master, tree))
        new = table_entries(new_raw, key)
        if new is None and old_raw == new_raw:
            say_not_judged(f"тексты мутаций {path}: таблица не разобрана и на master")
            continue
        if new is None:
            found.append(Finding(NO_VERDICT, "тексты мутаций", f"{path} ветки не разобран: исправить YAML"))
            continue
        old = table_entries(old_raw, key) or {}
        picked = [name for name, item in new.items()
                  if item.get("мутация") and (changed & set(map(select_checks.tree_path, entry_files(item)))
                                               or old.get(name) != item)]
        tables.append(TextTable(variable, key, {n: old[n] for n in picked if n in old}, {n: new[n] for n in picked}))
    return tables, found


def text_failures(ctx: Context, ref: str, env: dict, sides: list[tuple[str, str, dict]], where: Path,
                  package_sha: str | None) -> tuple[set[str], subprocess.CompletedProcess | None]:
    """(строки «ПЛОХО» сверки текстов по записям одной стороны, прогон прибора без строки итога или None).
    sides — [(переменная прибора, ключ таблицы, записи)]. Прибор со своими lib/ и файлы механизмов —
    во временный каталог из ref: прибор судит пути относительно своей рабочей папки."""
    entries = [item for _, _, records in sides for item in records.values()]
    if not entries:
        return set(), None
    lib = git(ctx.project, "ls-tree", "-r", "-z", "--name-only", ref, "scripts/lib/").stdout.split("\0")
    where.mkdir()
    export_blobs(ctx, ref, ["scripts/mutation-probe.sh", *filter(None, lib),
                            *(f for item in entries for f in entry_files(item))], where, package_sha)
    # Корень пакета — сам на себя: прибор найдёт предмет в своей папке под именем из реестра, и строка
    # отказа у обеих сторон одна (иначе беда master не вычлась бы из бед ветки).
    variables = {"MECH_STARTER": select_checks.PACKAGE_ROOT.rstrip("/")}
    for variable, key, records in sides:
        target = where.with_name(f"{where.name}-{variable}.yaml")
        target.write_text(yaml.safe_dump({key: records if key == "пробы" else list(records.values())},
                                         allow_unicode=True), encoding="utf-8")
        variables[variable] = str(target)
    proc = run_judge(ctx, where, ["bash", "scripts/mutation-probe.sh", "--сверить-тексты"], {**env, **variables})
    bad = {line.strip()[len("ПЛОХО "):] for line in proc.stdout.splitlines() if line.strip().startswith("ПЛОХО ")}
    return bad, None if TEXTS_DONE in proc.stdout else proc


def text_advice(line: str, package_only: set[str], package_sha: str | None) -> str:
    if any(name in line for name in package_only):
        return (f"предмет живёт только в пакете, сверено с коммитом пакета {(package_sha or 'нет')[:10]}: "
                "уложить заплату до подачи, а без неё — поправить текст")
    return "текст мутации в probe-mutations.yaml (invariants.yaml) — под код ветки, ровно одно вхождение"


def text_findings(ctx: Context, master: str, tree: str, tables: list[TextTable], env: dict,
                  folder: Path) -> list[Finding]:
    # Один коммит пакета на обе стороны: коммит посреди сверки читался бы как беда ветки.
    package_sha = rev(ctx.package, "HEAD")
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        on_master = pool.submit(text_failures, ctx, master, env, [(t.variable, t.key, t.master) for t in tables],
                                folder / "texts-master", package_sha)
        on_branch = pool.submit(text_failures, ctx, tree, env, [(t.variable, t.key, t.branch) for t in tables],
                                folder / "texts-branch", package_sha)
        (known, master_broken), (bad, broken) = on_master.result(), on_branch.result()
    if broken:
        return [no_verdict("тексты мутаций", broken)]
    if master_broken:
        say_not_judged("тексты мутаций master: прибор там не дошёл до итога, из бед ветки ничего не вычтено")
    for line in sorted(bad & known):
        say_not_judged(f"текст мутации стоит и на master: {line}")
    package_only = {name for table in tables for item in table.branch.values() for name in entry_files(item)
                    if select_checks.tree_path(name) is None}
    return [Finding("мутации стоят", line, text_advice(line, package_only, package_sha))
            for line in sorted(bad - known)]


def checkout_copy(ctx: Context, tree: str, tip: str, conflicts: list[str], where: Path) -> None:
    """Дерево tree файлами в where — свой репозиторий на объектах проекта: проверки зовут git ls-files,
    а список деревьев проекта и его замки не тронуты. Реестр с маркерами конфликта — с вершины ветки."""
    objects = git_out(ctx.project, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    git(ctx.project, "init", "-q", str(where))
    (where / ".git/objects/info/alternates").write_text(objects + "\n", encoding="utf-8")
    steps = [("read-tree", "--reset", "-u", tree), *([("checkout", tip, "--", *conflicts)] if conflicts else [])]
    for step in steps:
        proc = git(where, *step)
        if proc.returncode:
            raise Stop(6, f"предпроверка: дерево для проверок не собрано: {proc.stderr.strip()}")


def tree_check_list(project: Path, ref: str, key: str = TREE_CHECKS_KEY) -> list[str] | None:
    """Имена списка key в ref; ключа нет — пусто; None — ключ есть, а списка из него не вышло."""
    raw = blob(project, ref, TRAIN)
    try:
        data = (load_yaml(raw) or {}) if raw else {}
    except yaml.YAMLError:
        return None
    listed = data.get(key, []) if isinstance(data, dict) else None
    return [str(name) for name in listed] if isinstance(listed, list) else None


def declared_checks(where: Path) -> dict[str, str]:
    gates = where / select_checks.GATES
    return {check.name: check.text for check in
            select_checks.parse_checks(gates.read_text(encoding="utf-8") if gates.is_file() else "")}


def run_tree_checks(ctx: Context, where: Path, names: list[str], env: dict) -> dict[str, subprocess.CompletedProcess]:
    """{имя: прогон} проверок, объявленных в gates.sh самого дерева; все одновременно."""
    declared = declared_checks(where)
    names = [name for name in names if name in declared]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(names) or 1) as pool:
        return dict(zip(names, pool.map(lambda name: run_judge(ctx, where, ["bash", "-c", declared[name]], env),
                                        names)))


def missing_findings(missing: list[str], branch_list: list[str] | None, key: str = TREE_CHECKS_KEY) -> list[Finding]:
    """Имени из списка key нет в gates.sh ветки. Снятое веткой и из списка — переименование или вывод проверки."""
    found = []
    for name in missing:
        if branch_list is not None and name not in branch_list:
            say_not_judged(f"{name}: ветка сняла проверку и в {select_checks.GATES}, и в {key}")
        else:
            found.append(Finding("проверка дерева", name, f"проверки нет в {select_checks.GATES}, "
                                 f"а {key} ({TRAIN}) её называет"))
    return found


def touches_code(path: str) -> bool:
    return path.endswith(CODE_SUFFIXES) or (path.startswith(JUDGE_DATA[0]) and path.endswith(JUDGE_DATA[1]))


def rebuild_for_checks(ctx: Context, where: Path, tree: str, docs: list[str]) -> None:
    """Собранные документы docs — заново генератором в дереве where: сверки по входам судят и их, а в дереве
    слияния документ отстаёт от данных обеих сторон, пока его не пересоберёт очередь. Сбой генератора
    скажет сама сверка."""
    generators = built_files(ctx.project, tree)
    for generator in dict.fromkeys(generators[doc] for doc in docs if doc in generators):
        run_generator(where, generator)


def tree_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str], env: dict,
                  folder: Path, changes: list[tuple[str, str]]) -> list[Finding]:
    """Дешёвые проверки всего дерева кода по дереву слияния: очередь находила их красными через час ворот.
    Проверки дерева — при правке кода или данных судей; сверки по входам — те, что берут дешёвые правила
    выбора (данные выбора — дерева слияния). Красная и на master — беда не ветки. Списки — из master:
    ветка не снимает с себя проверку."""
    lists = {key: tree_check_list(ctx.project, master, key) for key in (TREE_CHECKS_KEY, INPUT_CHECKS_KEY, REBUILT_KEY)}
    broken = [key for key, names in lists.items() if names is None]
    if broken:
        return [Finding(NO_VERDICT, "проверки дерева", f"{broken[0]} в {TRAIN} на master — не список имён")]
    changed = [path for _, path in changes]
    listed = lists[TREE_CHECKS_KEY] if any(touches_code(path) for path in changed) else []
    by_inputs = lists[INPUT_CHECKS_KEY]
    if not listed and not by_inputs:
        return []
    checkout_copy(ctx, tree, tip, conflicts, folder / "tree")
    declared = declared_checks(folder / "tree")
    picked = select_checks.picked_cheaply(folder / "tree", by_inputs, changed,
                                          {path for status, path in changes if status == "A"}) if by_inputs else []
    if picked:
        rebuild_for_checks(ctx, folder / "tree", tree, lists[REBUILT_KEY])
    runs = run_tree_checks(ctx, folder / "tree", listed + [name for name in picked if name not in listed], env)
    found = missing_findings([name for name in listed if name not in runs], tree_check_list(ctx.project, tree))
    found += missing_findings([name for name in by_inputs if name not in declared],
                              tree_check_list(ctx.project, tree, INPUT_CHECKS_KEY), INPUT_CHECKS_KEY)
    found += [no_verdict(name, proc) for name, proc in runs.items() if not has_verdict(proc)]
    red = {name: judge_tail(proc) for name, proc in runs.items() if is_red(proc)}
    if red:
        checkout_copy(ctx, master, master, [], folder / "master-tree")
        on_master = run_tree_checks(ctx, folder / "master-tree", list(red), env)
        for name in [name for name, proc in on_master.items() if is_red(proc)]:
            say_not_judged(f"{name}: красна и на master")
            del red[name]
    return found + [Finding("проверка дерева", name, "красна на ветке поверх master:\n" + tail)
                    for name, tail in red.items()]


def trace_findings(ctx: Context, tree: str, carried: list[str], env: dict, folder: Path) -> list[Finding]:
    """Следы установки в файлах для пакета — судьёй judge_traces. Master не вычитается: очередь его
    здесь тоже не вычитает."""
    where = folder / "carried"
    where.mkdir()
    # Рядом с файлами ветки — данные самого судьи: что сборка подменяет и чьи id карточек законны.
    export_blobs(ctx, tree, [*carried, "harness/config/public-build.yaml", "harness/dev-map.yaml"], where)
    proc = run_judge(ctx, where, trace_judge(ctx, where), env, "\n".join(carried))
    if proc.returncode == 0:
        return []
    if not has_verdict(proc):
        return [no_verdict("следы установки", proc)]
    return [Finding("следы установки", "файлы, что едут в пакет", "убрать имена карточек:\n" + judge_tail(proc))]


def untracked_findings(ctx: Context, tree: str, changes: list[tuple[str, str]]) -> list[Finding]:
    """Новые файлы ветки, которые уже лежат неотслеживаемыми в основном дереве: git merge поверх них не
    пишет, и отказ приходил после ворот. Журнал задачи очередь коммитит сама (commit_journals)."""
    fresh = [path for status, path in changes
             if status == "A" and not task_journal(path) and os.path.lexists(ctx.project / path)]
    if not fresh:
        return []
    listing = git(ctx.project, "--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--", *fresh)
    if listing.returncode:
        raise Stop(6, f"предпроверка: неотслеживаемые файлы не прочитаны: {listing.stderr.strip()}")
    lying = [path for path in fresh if path in listing.stdout.split("\0")]
    same = [(ctx.project / path).is_file() and (ctx.project / path).read_bytes() == raw
            for path, raw in zip(lying, read_blobs(ctx.project, tree, lying))]
    return [Finding("мешает слиянию", path, "лежит неотслеживаемым в основном дереве, с файлом ветки "
                    + ("одинаковы: убрать оттуда до подачи" if equal else "разные: сверить и убрать оттуда до подачи"))
            for path, equal in zip(lying, same)]


def preview_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str]) -> list[Finding]:
    """Судьи ветки по дереву слияния, без `git worktree`: файлы — blob'ами из дерева слияния во временный
    каталог. Реестр, конфликт которого снимает очередь, в дереве слияния с маркерами — карта берётся
    с вершины ветки, таблица мутаций не судится, следы ищутся в обеих сторонах. Собранный документ
    с маркерами очередь строит заново — следов в нём не ищут."""
    changes = branch_changes(ctx, master, tree)
    changed = {path for _, path in changes}
    carried = [path for path in carried_to_package(changes) if path not in conflicts or path in UNION_REGISTRIES]
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    map_raw = blob(ctx.project, tip if MAP in conflicts else tree, MAP)
    with tempfile.TemporaryDirectory(prefix="mq-presubmit-") as raw, \
            concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        folder = Path(raw)
        jobs = []
        if MAP in changed and MAP not in conflicts and map_raw is not None \
                and (ctx.project / "scripts/pre-commit-gate.sh").is_file():
            jobs.append(pool.submit(map_findings, ctx, env, folder, map_raw, blob(ctx.project, master, MAP)))
        jobs.append(pool.submit(tree_findings, ctx, master, tip, tree, conflicts, env, folder, changes))
        if carried:
            jobs.append(pool.submit(trace_findings, ctx, tree, carried, env, folder))
        # Таблицы — до разбора карты: два разбора YAML в одном процессе идут по очереди, а прибор ждёт таблиц.
        tables, found = touched_tables(ctx.project, master, tree, changed, conflicts)
        found += untracked_findings(ctx, tree, changes)
        if any(table.branch for table in tables):
            jobs.append(pool.submit(text_findings, ctx, master, tree, tables, env, folder))
        jobs.append(pool.submit(pipeline_findings, branch_trailers(ctx.project, tip, master), map_raw))
        return [finding for job in jobs for finding in job.result()] + found


def presubmit_findings(ctx: Context, tip: str) -> tuple[list[Finding], list[str]]:
    """(находки, конфликтные файлы ветки). Конфликт, который очередь не снимает сама, судится первым:
    дерева слияния без него нет, и прочих судей звать не на чем."""
    master = rev(ctx.project, "master")
    if is_ancestor(ctx.project, tip, master):
        return [], []
    tree, conflicts = merge_preview(ctx.project, master, tip)
    # Разбор мегабайтного реестра ради собранных документов — секунды: без конфликта он не нужен.
    removable = {*built_files(ctx.project, master), *UNION_REGISTRIES} if conflicts else set()
    # Файл, удалённый веткой, очередь не снимет: ни собрать его, ни объединить не из чего.
    own = [path for path in conflicts if path not in removable or rev(ctx.project, f"{tip}:{path}") is None]
    if own:
        return [Finding("конфликт с master", path, "rebase на master в своём дереве, снять конфликт, подать "
                        "снова") for path in own], own
    return preview_findings(ctx, master, tip, tree, conflicts), []


def presubmit(ctx: Context, branch: str, report: Report, skip_reason: str | None) -> None:
    """Предпроверка перед заявкой: находки — отказ QueueStop без заявки (конфликт — код 1, прочее — 3).
    Дверь skip_reason — для ошибок самой предпроверки: строка в журнал с причиной."""
    if skip_reason is not None:
        events.emit(SRC, "mq.предпроверка-обход", "skipped", journal=MQ_JOURNAL,
                    data={"ветка": branch, "причина_обхода": skip_reason})
        return
    if not ctx.presubmit:
        return
    started = time.monotonic()
    found, conflicts = presubmit_findings(ctx, rev(ctx.project, f"refs/heads/{branch}"))
    report.fields["предпроверка_с"] = round(time.monotonic() - started, 1)
    if not found:
        return
    for finding in found:
        say(finding.line())
    raise QueueStop(1 if conflicts else 3, "заявка не поставлена: предпроверка подачи. Ошибается — "
                    "--без-предпроверки '<почему>'",
                    {"причина": "предпроверка", "без_ворот": True, "конфликт": conflicts,
                     "предпроверка": [{"класс": f.kind, "где": f.where, "что_делать": f.todo} for f in found]})


# ───────────────────────────── подача ─────────────────────────────

class QueueStop(Stop):
    """Отказ подачи с полями в объект --json; journal — писать ли строку (отмену заявки, которую
    ждут две подачи, пишет одна)."""

    def __init__(self, code: int, message: str, fields: dict, journal: bool = True):
        super().__init__(code, message)
        self.fields, self.journal = fields, journal


def try_lock(ctx: Context):
    return queue_lock.try_take(ctx.log_dir)


def read_result(ctx: Context, name: str) -> dict | None:
    try:
        return json.loads((ctx.queue_dir / "итоги" / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def stalled_refusal(ctx: Context, requested: float, journal: bool) -> QueueStop:
    return QueueStop(8, f"очередь не двигалась дольше {ctx.wait_seconds / 60:g} мин, заявка снята",
                     {"ожидание_с": round(time.time() - requested, 1), "предел_с": ctx.wait_seconds},
                     journal)


def cancel_request(ctx: Context, name: str) -> bool:
    (ctx.queue_dir / "отменены").mkdir(parents=True, exist_ok=True)
    try:
        os.rename(ctx.queue_dir / "заявки" / name, ctx.queue_dir / "отменены" / name)
    except FileNotFoundError:
        return False
    return True


def stalled(ctx: Context, requested: float) -> bool:
    """Очередь не двигалась дольше предела: от пульса слиятеля, а не от подачи — вернувшиеся
    и стоящие в хвосте за честной пачкой кодом 8 не наказываются."""
    try:
        pulse = (ctx.queue_dir / "пульс").stat().st_mtime
    except FileNotFoundError:
        pulse = 0.0
    return time.time() - max(pulse, requested) > ctx.wait_seconds


def await_result(ctx: Context, name: str, requested: float) -> dict:
    """Итог заявки: ждём, а при свободном замке сливаем сами."""
    while True:
        result = read_result(ctx, name)
        if result is not None:
            return result
        if code_changed():
            # Повторная подача находит эту заявку (find_request) и ждёт её уже новым кодом.
            os.execv(sys.executable, [sys.executable, *sys.argv])
        where = locate(ctx, name)
        if where == "итоги":
            time.sleep(0.05)
            continue
        if where in (None, "битые"):
            raise QueueStop(6, "заявка пропала из очереди", {"причина": "заявка пропала"})
        if where == "отменены":
            raise stalled_refusal(ctx, requested, journal=False)
        handle = None if release_waits(ctx) else try_lock(ctx)
        if handle is not None:
            try:
                serve(ctx, name)
            except Stop:
                raise
            except Exception as exc:  # noqa: BLE001
                # Без перевода трасса ушла бы кодом 1 — зовущий прочёл бы «конфликт».
                trace = "\n".join(traceback.format_exc().splitlines()[-12:])
                raise Stop(6, f"слиятель упал вне пачки:\n{trace}") from exc
            finally:
                handle.close()
            continue
        if where == "заявки" and stalled(ctx, requested):
            if cancel_request(ctx, name):
                raise stalled_refusal(ctx, requested, journal=True)
            continue
        time.sleep(POLL_SECONDS)


def submit(ctx: Context, target: str, report: Report, first: bool = False,
           skip_presubmit: str | None = None) -> dict:
    """Подача: цель разбирает она (у слиятеля другой cwd), заявка — файлом, дальше ждём итог."""
    require_main_on_master(ctx)
    tree = find_tree(ctx, target)
    report.fields["ветка"] = tree["branch"]
    require_clean(tree)
    found = find_request(ctx, tree["branch"])
    if not found or (ctx.queue_dir / HELD / found[0]).exists():
        presubmit(ctx, tree["branch"], report, skip_presubmit)
    if found:
        name, request = found
        if (ctx.queue_dir / HELD / name).exists():
            requeue_held(ctx, name, request)
    else:
        name = f"{time.time_ns()}-{os.getpid()}.json"
        request = {"ветка": tree["branch"], "дерево": str(tree["path"] or ""), "pid": os.getpid(),
                   "подано": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                   "попыток": 0, "одна": False, "сирота": 0, "слиятель": None, "orig_sha": None,
                   "первой": first}
        write_json_atomic(ctx.queue_dir / "заявки" / name, request)
    return await_result(ctx, name, requested_at(request))


def check_only(ctx: Context, target: str, report: Report) -> None:
    """--только-предпроверка: вердикт без заявки; находки — отказ QueueStop из presubmit."""
    ctx.presubmit = True
    tree = find_tree(ctx, target)
    report.fields["ветка"] = tree["branch"]
    presubmit(ctx, tree["branch"], report, None)
    say("предпроверка: чисто")
    report.success = "предпроверка"
    raise QueueStop(0, "", {}, journal=False)


def merge_released(ctx: Context) -> None:
    """Заявки сирот ждать некому (их зовёт дежурный): сливаем сами. Основное не на master —
    заявки остаются в очереди до следующей подачи."""
    while True:
        restart_clock()
        try:
            prepare_pack(ctx)
        except Stop:
            return
        # Знак — как в serve: уступившая пачка вернулась в голову очереди, и без него дежурный
        # брал её снова, не отпуская замок (06.12: 47 возвратов без ворот, поезд отказал по 1800 с).
        pack = [] if release_waits(ctx) else claim_pack(ctx)
        if not pack:
            return
        beat(ctx)
        run_pack_safely(ctx, pack)


def take_duty(ctx: Context):
    """Замок дежурного без ожидания: один на машину. 16.12 cron звал его каждые 10 мин, пока
    прежние ждали тревогу, — 97 копий. Файл держится открытым до выхода процесса."""
    path = ctx.log_dir / "locks" / "merge-queue-duty.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def serve_orphans(ctx: Context) -> int:
    """Дежурный cron: подача — дитя сессии, и с её концом заявки лежат до чужой подачи.
    Свободный замок значит, что живого слиятеля нет; занят — слиятель есть, выходим."""
    # До замка: стоящая пачка держит его сама, и после try_lock дежурный уходил бы молча.
    watch_pack_stall(ctx)
    watch_master_red(ctx)
    rejected = rejected_branches(ctx)
    if rejected is not None:
        settle_rebase_alarms(ctx, rejected)
        watch_abandoned(ctx, rejected)
    watch_queue_alarms(ctx)
    if release_waits(ctx):
        return 0
    handle = try_lock(ctx)
    if handle is None:
        return 0
    try:
        catch_up_package(ctx)
        if any(list_names(ctx.queue_dir / sub) for sub in ("заявки", "взяты")):
            beat(ctx)
            resolve_orphans(ctx)
            drop_expired(ctx)
            merge_released(ctx)
    finally:
        handle.close()
    return 0


def tidy(ctx: Context, report: Report) -> None:
    drop_expired(ctx)
    found = cleanup(ctx, queued_branches(ctx))
    report.fields["оставлено"] = found["оставлено"]
    say("убрано: " + (", ".join(found["убрано"]) or "ничего"))
    for line in found["оставлено"]:
        say(f"оставлено: {line}")
    notes = [line.rsplit(": ", 1)[-1] for line in found["оставлено"]]
    # Оставленные по возрасту — отдельно: `git status` в дереве освежает mtime индекса,
    # и мерило «0 слитых чистых старше срока» без этого числа не сверить.
    say(f"убрано {len(found['убрано'])}, оставлено {len(found['оставлено'])} "
        f"(грязных {notes.count(DIRTY_NOTE)}, неслитых {len(found['неслитых'])}, "
        f"в очереди {notes.count(QUEUED_NOTE)}); не простояли срок: {notes.count(IDLE_NOTE)}")
    say(f"неслитых веток {len(found['неслитых'])}: " + ", ".join(found["неслитых"]))


def run_tidy(ctx: Context, report: Report) -> None:
    lock, waited = take_lock(ctx)
    try:
        report.fields["ожидание_с"] = round(waited, 1)
        tidy(ctx, report)
    finally:
        lock.close()


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="merge-queue.py", description=__doc__.splitlines()[0])
    parser.add_argument("target", nargs="?", help="ветка помощника или путь его дерева")
    parser.add_argument("--убрать", action="store_true", dest="tidy")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--дослужить", action="store_true", dest="duty")
    parser.add_argument("--первой", action="store_true", dest="first",
                        help="заявка встаёт в голову очереди (ускоритель самой очереди)")
    parser.add_argument("--доставить-ключи", nargs=2, metavar=("SHA_ДО", "SHA_ПОСЛЕ"), dest="deliver",
                        help="разовый проход ключей образца для уже влитого изменения, без слияния")
    parser.add_argument("--без-предпроверки", metavar="ПРИЧИНА", dest="skip_presubmit",
                        help="подать без предпроверки (её ошибка); причина — в журнал")
    parser.add_argument("--только-предпроверка", action="store_true", dest="presubmit_only",
                        help="сказать вердикт предпроверки, заявку не ставить")
    args = parser.parse_args(argv)
    if (args.skip_presubmit is not None or args.presubmit_only) and not args.target:
        parser.error("--без-предпроверки и --только-предпроверка — только с веткой")
    if [bool(args.target), args.tidy, args.duty, bool(args.deliver)].count(True) != 1:
        parser.error("нужна ветка (или путь дерева), --убрать, --дослужить или --доставить-ключи — одно из них")
    return args


def hand_to_main_copy(argv: list[str]) -> None:
    """Слияние ведёт копия основного дерева. Копию из дерева помощника или пакета под слиятелем
    снимают вместе с модулями (23.12), и правила она несёт не те, что в master. У проекта без своей
    очереди (стенд пробы) ведёт запущенная."""
    own = Path(config.конфиг().get("PROJECT_DIR", "")) / SRC
    if own.is_file() and own.resolve() != Path(__file__).resolve():
        os.execv(sys.executable, [sys.executable, str(own), *argv])


def main(argv: list[str]) -> int:
    global OUT
    hand_to_main_copy(argv)
    args = parse(argv)
    OUT = sys.stderr if args.as_json else sys.stdout
    ctx = Context()
    if args.duty:
        duty = take_duty(ctx)
        if duty is None:
            print("merge-queue: дежурный уже идёт — второй не нужен")
            return 0
        # Свой журнал: run.* дежурного не мешаются в итоги, которые считают commit-friction и отчёт.
        return events.run(SRC, lambda: serve_orphans(ctx), journal="merge-queue-duty",
                          name="merge-queue-duty", heartbeat="merge-queue")
    if args.deliver:
        refusal = deliver_new_keys(ctx, *args.deliver, Report("-", tidy=True))
        if refusal:
            print(refusal, file=sys.stderr)
        return 1 if refusal else 0
    report = Report("-" if args.tidy else args.target, tidy=args.tidy)
    result, journal = None, True
    try:
        if args.tidy:
            run_tidy(ctx, report)
        elif args.presubmit_only:
            check_only(ctx, args.target, report)
        else:
            result = submit(ctx, args.target, report, args.first, args.skip_presubmit)
    except Stop as stop:
        if stop.message:
            say(stop.message)
        report.fields.update(getattr(stop, "fields", {}))
        if hasattr(stop, "waited"):
            report.fields["ожидание_с"] = round(stop.waited, 1)
        journal = getattr(stop, "journal", True)
        report.finish(stop.code)
    else:
        if result is None:
            report.finish(0)
    if result:
        # Итог и текст ветки писал слиятель (строка журнала — тоже его).
        OUT.write(result["вывод"])
        fields, journal = result["отчёт"], False
    else:
        fields = report.fields
    code = fields["код"]
    if journal:
        events.emit(SRC, f"mq.{fields['итог']}", outcome_of(code), journal=MQ_JOURNAL,
                    data=fields)
    if args.as_json:
        print(json.dumps(fields, ensure_ascii=False), file=sys.stdout)
    else:
        sha = lambda value: (value or "")[:10]  # noqa: E731
        print(f"merge-queue: {fields['итог']} {fields['ветка']} "
              f"{sha(fields['sha_до'])}..{sha(fields['sha_после'])}")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
