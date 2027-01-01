#!/usr/bin/env python3
"""Очередь слияния: ветки помощников → master основного дерева, пачкой под одним замком.

    python3 scripts/merge-queue.py <ветка|путь-дерева> [--json]
    python3 scripts/merge-queue.py <ветка> --готова [--после <ветка>] [--первой]   # подаст дежурный, срочную — сразу
    python3 scripts/merge-queue.py --убрать [--json]

Помощник работает в своём дереве `<проект>/.claude/worktrees/agent-*`; сюда он
приходит с готовой веткой и встаёт заявкой в `$LOG_DIR/merge-queue/заявки/`. Слиятель —
тот, кто держит замок: берёт от MERGE_QUEUE_BATCH_MIN до MERGE_QUEUE_BATCH_MAX заявок, складывает их цепочкой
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
import functools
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
# Тело очереди — части lib/merge_queue_<имя>.py. Все прочитаны здесь, до работы: слияние меняет код на
# диске под идущим процессом, и часть, взятая позже, была бы уже другой версии.
PARTS = ("context", "trees", "rebase", "gates", "runner", "master", "package", "watch", "requests",
         "chain", "speculative", "pack", "held", "fast", "serve", "presubmit", "quick", "ready", "submit")
PART_FILES = tuple(LIB_DIR / f"merge_queue_{part}.py" for part in PARTS)
RUNNING_CODE = sys._getframe().f_code
try:
    PART_TEXTS = {path: path.read_text(encoding="utf-8") for path in PART_FILES}
except FileNotFoundError as gone:
    print(f"merge-queue.py: нет части {gone.filename}: раскладка не закончена, повтори позже", file=sys.stderr)
    sys.exit(6)
sys.path.insert(0, str(LIB_DIR))
import config  # noqa: E402
import queue_lock  # noqa: E402
from roots import project_root  # noqa: E402
import server_turn  # noqa: E402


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
split_proof = _load("split_proof_lib", LIB_DIR / "split_proof.py")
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
pipeline_gate = _load_beside("pipeline_gate", HERE / "check-pipeline.py")
external_callers = _load_beside("external_callers", HERE / "check-external-callers.py")
# Соседи, которых модули выше тянут по первому зову (events, select-checks, hackathon): взятый посреди
# хода сосед был бы уже другой версии, чем они сами.
for _name, _home in (("patterns", LIB_DIR), ("gates_cache", HERE)):
    _load_beside(_name, _home / f"{_name}.py")
del _name, _home
LATE_MODULES = ([select_checks.package_map()] if compare else []) + ([hackathon._pipeline()] if hackathon else []) \
    + ([pipeline_gate._модуль_цены()] if pipeline_gate else [])

# Python читает код один раз, а слиятель и ждущий живут часами: правка очереди на диске
# не действовала бы до их конца. Сверяем mtime своего файла, частей и загруженных модулей проекта.
CODE_FILES = sorted({Path(__file__), *PART_FILES, *(Path(module.__file__) for module in LATE_MODULES)} | {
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
# Весть смене о прощённых красных: {проверка: {"узнана", "ветки", "отдана"}}.
FORGIVEN_FILE = "прощённые.json"
HUNK_LINES = 200
STALE_TEMP_SECONDS = 3600
# Уборка перед пачкой идёт под замком очереди: не больше стольких `git status` за раз, остальные
# деревья — следующим уборкам. Грязное помнится столько часов (или до сдвига ветки либо индекса).
SWEEP_LOOKS = 10
SWEEP_DIRTY_HOURS = 24
LOCK_RETRY_SECONDS = 2
LOCK_RETRY_TIMES = 5
# С какого возраста пустой .git/index.lock без держателя — брошенный.
INDEX_LOCK_STALE_SECONDS = 60
REMEMBERED_PATHS = 500
CC_LOCK_NOTE = "держит Claude Code, уберёт --убрать"
DIRTY_NOTE = "есть незакоммиченное"
QUEUED_NOTE = "ждёт заявка очереди тяжёлых прогонов"
IDLE_NOTE = "ещё не простаивает"
MQ_JOURNAL = "merge-queue"
HELD = "держатся"
# Отметки готовности (--готова): ветку с отметкой подаёт дежурный.
READY = "готовы"
# Столько отказанных пачек подряд без слияния — простой раньше порога минут.
DROUGHT_PACKS = 3
READY_KEY_PREFIX = "merge-queue:ready:"
# Отметка ждёт зависимость дольше — тревога: ветки, ждущие друг друга, иначе молчали бы вечно.
READY_WAIT_ALARM_SECONDS = 6 * 3600
MERGED_RESULTS = {RESULTS[0], RESULTS[9], RESULTS[10]}
# Причина возврата в очередь → счётчик заявки: по счётчику очередь меняет путь ветки, а не гонит
# её по кругу.
RETURN_COUNTERS = {"хвост": "возвратов_хвостом", "выпуск": "уступок_выпуску", "исключение": "падений",
                   "лок-карты": "уступок_локу_карты", "сосед": "уступок_соседу",
                   "замок-индекса": "отказов_замком_индекса", "срочная": "уступок_срочной", "поезд": "уступок_поезду",
                   "мешают-правки": "отказов_помехой"}
# Причина возврата, с которой заявка сразу ложится в держатся/, → код итога её подаче.
BLOCKED = "мешают-правки"
HELD_AT_ONCE = {"замок-индекса": 6, BLOCKED: 4}
# Знак «выпуск ждёт замок» кладёт publish.sh: «<pid> <время>».
RELEASE_SIGN = "выпуск-ждёт"
# Знак «встала срочная заявка»: имя её файла в заявки/. Снимает забор пачки.
URGENT_SIGN = "срочная-ждёт"
WEED_DETAILS = "docs/dev-map-подробности.yaml"
QUEUE_DIRS = ("заявки", "взяты", "итоги", "отменены", "битые", HELD)
POLL_SECONDS = 0.5
# Генератор собранного документа гоняется дважды на конфликтный файл; зависший держал бы слиятеля
# под замком очереди, поэтому предел с запасом на самый тяжёлый генератор.
GENERATOR_TIMEOUT_SECONDS = 300
# Реестры, что не делят пачку: соседей сводит слияние по записям. Карты здесь нет: спор за неё
# решает перенос ветки.
PACK_REGISTRIES = (record_merge.MECHANISMS, record_merge.MUTATIONS)
# Реестры, чьи конфликты с master очередь снимает сама при переносе ветки.
UNION_REGISTRIES = (*record_merge.CARD_FILES, *PACK_REGISTRIES)
REBASED_PREFIX = "rb-"
# Свой сторож у тревог переноса: их бывает десятки, и под общим потолком merge-queue-duty
# они не пускали в карту тревогу о красном master.
REBASE_KEY_PREFIX, REBASE_WATCHER = abandoned.REBASE_KEY_PREFIX, "merge-queue-rebase"
ALERT_CEILING = 5   # код alert-task.py: у сторожа открыто карточек по потолок
LEGACY_BRANCH_PREFIX = "worktree-agent-"
# Итог и отмена живут дольше любого ожидания: оно ограничено пульсом слиятеля.
RESULT_TTL_SECONDS = 86400
PAUSE_MAX_SECONDS = 60
# Слиятель, убитый на заявке дважды, — возможно, его роняет она: дальше судится одна, чтобы соседи не
# гибли с ней. Смерть и на одиночной — итог 6: каждый такой круг в голове очереди — ещё одни ворота.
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


# Части исполняются здесь, в пространстве имён этого модуля, по порядку кортежа PARTS: подмена
# функции или константы очереди в пробе видна каждой части.
for _part, _text in PART_TEXTS.items():
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="merge-queue.py", description=__doc__.splitlines()[0])
    parser.add_argument("target", nargs="?", help="ветка помощника или путь его дерева")
    parser.add_argument("--убрать", action="store_true", dest="tidy")
    parser.add_argument("--json", action="store_true", dest="as_json")
    parser.add_argument("--дослужить", action="store_true", dest="duty")
    parser.add_argument("--первой", action="store_true", dest="first",
                        help="срочная: встаёт в голову очереди, едет одна и прерывает молодую пачку")
    parser.add_argument("--доставить-ключи", nargs=2, metavar=("SHA_ДО", "SHA_ПОСЛЕ"), dest="deliver",
                        help="разовый проход ключей образца для уже влитого изменения, без слияния")
    parser.add_argument("--без-предпроверки", metavar="ПРИЧИНА", dest="skip_presubmit",
                        help="подать без предпроверки (её ошибка); причина — в журнал")
    parser.add_argument("--только-предпроверка", action="store_true", dest="presubmit_only",
                        help="сказать вердикт предпроверки, заявку не ставить")
    parser.add_argument("--готова", action="store_true", dest="ready",
                        help="отметить ветку готовой и выйти: предпроверку и подачу сделает дежурный")
    parser.add_argument("--после", metavar="ВЕТКА", dest="after",
                        help="с --готова: подать, когда эта ветка слита")
    args = parser.parse_args(argv)
    if (args.ready or args.after) and (not args.target or not args.ready or args.presubmit_only
                                       or args.skip_presubmit is not None):
        parser.error("--готова — только с веткой, --после — только с --готова; предпроверку делает дежурный")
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
            print("merge-queue: дежурный уже идёт — второй только сливает стоящее")
            return merge_waiting(ctx) if list_names(ctx.queue_dir / "заявки") else 0
        # Свой журнал: run.* дежурного не мешаются в итоги, которые считают commit-friction и отчёт.
        return events.run(SRC, lambda: serve_orphans(ctx, duty), journal="merge-queue-duty",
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
        elif args.ready:
            mark_ready(ctx, args.target, args.after, args.first)
            return 0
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


def started_on_other_code() -> bool:
    """Слияние легло на диск, пока процесс поднимался: точка входа и части могли прийти из разных
    версий. Точка входа сверяется исполняемым кодом: Python прочёл её раньше любой отметки времени."""
    try:
        return (compile(Path(__file__).read_text(encoding="utf-8"), __file__, "exec") != RUNNING_CODE
                or any(path.read_text(encoding="utf-8") != text for path, text in PART_TEXTS.items()))
    except (FileNotFoundError, SyntaxError):    # файл как раз переписывают
        return True


if __name__ == "__main__":
    if started_on_other_code():
        os.execv(sys.executable, [sys.executable, *sys.argv])
    sys.exit(main(sys.argv[1:]))
