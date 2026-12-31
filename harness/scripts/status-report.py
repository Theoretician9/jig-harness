#!/usr/bin/env python3
"""Статус владельцу, собранный КОДОМ: по ЗАДАЧАМ, а под каждой — кто делал и какие этапы.

Слово владельца 06.11 (память/owner-orders-06-11-verbatim.md): дерево помощников с ярлыками
запусков непонятно, нужны задачи, а под ними — кто делал и какие стадии. Форма:

    ✅ СДЕЛАНО
    • выпуск vX опубликован в HH:MM    (шаги машины после среза, по строке на вид; см. ниже)
    • слито веток: N
    • письма копиям: N — <кому>
    1. <короткое название задачи>
       делали: <подпись> (<роль>), <подпись> (<роль> и <роль>)
       этапы: тест ✔ код ✔ проверка ✔ мутации ✔ коммит ✔
       коммитов N, последний: <тема>      (только коммиты «Dev-Map: <id>» семьи после среза)
    прочее N                  (помощники без метки задачи)
    🔄 ДЕЛАЕТСЯ               (пусто — «пока ничего»)
    2. <короткое название задачи>
       делали: <подпись> (<роль>)         (кто уже кончил)
       делают: <подпись> (<роль>)         (идущие; нет идущих — «сейчас никто не работает»)
       этап: <этап последнего идущего запуска>
    ⚠ ПОТЕРЯН                 (только если есть потерянные запуски; иначе блока нет)
    • <описание>, с HH:MM      (не больше 3, остаток — «и ещё N»)
    ⏭ ДАЛЬШЕ
    3. <название карточки очереди>     (одна строка, нумерация сквозная; нет карточки — первая пачка
                                        «пачка из N: <название>», нет и её — «очередь пуста»)

Блок задачи с карточкой судит КАРТА, не запуски: test/done/принято — СДЕЛАНО (даже если запуск идёт),
wip/plan — ДЕЛАЕТСЯ (даже если все запуски кончились). Задача без карточки («дело:…») — по запускам:
есть идущий не потерянный — ДЕЛАЕТСЯ, иначе СДЕЛАНО. В отчёт входит задача только с работой в окне:
свежий запуск или коммит «Dev-Map: <id>» после среза. Строки «📝 коммитов» нет: коммиты — примечание
задачи.
Семья: карточка, чья spec лежит в .tasks/<X>/…, где X — другая карточка, входит в семью X. Семья —
одна строка: член с последней работой (зонтик X — только если у детей работы нет); коммиты — всей
семьи. Потерянный запуск семьи, показанной как сданная, не в ⚠; ДАЛЬШЕ не предлагает показанную
семью и карточки test/done/принято.
Название: поле карточки «коротко»; иначе заголовок, а длиннее строки — его часть до « — » или «: ».
Урезка строки не оставляет служебное слово или тире перед «…».
Задача — id из метки «Часть: <id>#n» в описании запуска; исполнитель без метки наследует задачу
родителя по дереву запусков; запуск без метки и без родителя с задачей, но с русским описанием, —
своя задача (заголовок — описание; ярлык «Оркестратор:» с двоеточием отрезается, без двоеточия остаётся); «прочее» — остальные. «делали/делают» —
только запуски окна; подпись модели — из STATUS_MODEL_LABELS, нет там — id модели как есть. Роль запуска:
harness-lead — «вёл»; описание начинается со слова «ревью»/«review» — «проверка» (помощник,
правящий код по итогам ревью, — «код», хотя хук и ставит ему флаг «ревью»); слова тест/проба/test/probe в
описании — «тесты»; investigate/survey/audit/measure/разбор/замер/исследов — «разведка»; harness-worker —
«код»; иное — «помощник».

    status-report.py [--журнал-вызовов F] [--карта F] [--очередь F] [--пачки F] [--модели F]
                     [--сессия ID] [--с ISO-время]    (сессия по умолчанию пуста: весь журнал установки)
    status-report.py --отметить ISO-время   (пишет метку $LOG_DIR/status-report.last и выходит)
Конфиг (harness.conf): STATUS_STRUCT_MAX_CHARS — потолок всего отчёта (нет ключа — 1400; мягкий потолок
$PROJECT_DIR/память/TONE.md меньше — он: сторож пускает длиннее, а владелец читает до мягкого);
сверх потолка задачи сворачиваются с конца блока в «ещё N задач»,
STATUS_MODEL_LABELS — «модель=подпись;…»,
STATUS_DONE_SINCE_LAST — «1»: СДЕЛАНО судится по концу работы позже метки прошлого доставленного
статуса (явный --с главнее метки; метки нет — окно 12 ч); «0»/нет ключа — окно,
STATUS_LOST_HOURS — часы тишины, после которых запуск без agent.finish потерян (нет ключа или мусор — 2).
Потерянный: самая поздняя запись его жизни (свой launch, запись с data.вызов = его вызов или
data.родитель = его вызов, launch и finish потомков любой глубины, запись его транскрипта) старше
порога. Он не в ДЕЛАЕТСЯ, а в блоке «⚠ ПОТЕРЯН»; был после него запуск той же задачи — работу доделал
другой, и это не потеря: в ⚠ его нет. Задача, где остались только потерянные запуски и законченные, — законченная.
Шаги машины в СДЕЛАНО (после метки или окна): теги PUBLIC_BUILD_DIR (publish.sh ставит тег после отправки
ветки), события «mq.слито» $LOG_DIR/merge-queue.jsonl, письма — файлы почта/<копия>/…, добавленные на
refs/remotes/origin/main клона EVOLUTION_DIR коммитами автора PROJECT_NAME (паспорт установки).
ДАЛЬШЕ: первая карточка `work-queue.py --порядок`, кроме «сейчас делаем», показанных выше и сданных
(начатая тоже); нет — первая пачка `--пачки` с открытыми карточками. --очередь F без --пачки F — пачек нет.
В СДЕЛАНО при STATUS_DONE_SINCE_LAST=1 и пустом блоке: живы помощники — «с HH:MM ничего не сдано, работа
идёт», иначе — «с HH:MM нового нет; последний помощник кончил HH:MM».
Хвост отчёта: «брошено веток: N» из $LOG_DIR/merge-queue/брошены.json (снимок дежурного очереди; нет
брошенных — строки нет), затем строка аккаунта.
--json — вместо текста один JSON-объект version 1 (поле text — тот же текст) для status_widget.py.
Этапы берутся из $PROJECT_DIR/.tasks/<id>/ (журнал.md, harness-code-review.md, мутации.log) и
из git (коммиты со строкой «Dev-Map: <id>»). Вывод в stdout, код 0.
"""
import argparse
import functools
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import release_tags  # noqa: E402

LINE_MAX = 80
MIN_WIDTH = 40
DEFAULT_WINDOW = timedelta(hours=12)
NOTHING = "пока ничего"
NOTHING_NEW = "пока нового нет"
# Простой виден как простой: с какого часа тихо и когда кончил последний помощник журнала.
IDLE_SINCE = "с {since} нового нет; последний помощник кончил {last}"
# Помощники живы — «нового нет» читается как «стоим» (находка копии сети 12.11): сказать, что работа идёт.
STILL_WORKING = "с {since} ничего не сдано, работа идёт"
COMMITS_NOTE = "коммитов {count}, последний: {subject}"
NOBODY_NOTE = "сейчас никто не работает"
ORCHESTRATOR_NOTE = "сейчас: оркестратор, помощников нет"
MAP_FILE = "dev-map.yaml"
GIT_TIMEOUT = 30
QUEUE_EMPTY = "очередь пуста"
QUEUE_UNAVAILABLE = "очередь недоступна"
# ДАЛЬШЕ — одна строка: владельцу нужен следующий шаг, а не список.
NEXT_MAX = 1
WHAT_MAX = 140
WAITING_MAX = 5
BATCH_LINE = "пачка из {count}: {title}"
DEFAULT_LOST_HOURS = 2
LOST_MAX = 3
# Блок потерянных: по строке на запуск, остаток одной строкой.
LOST_HEADER = "⚠ ПОТЕРЯН"
LOST_LINE = "• {title}, {model}, с {clock}"
LOST_UNNAMED = "работа без названия"
# Шаги машины в СДЕЛАНО (отчёт 19.11: выпуск, слияния и письма копиям не видели карточки).
STEP_RELEASE = "• выпуск {tags} опубликован в {clock}"
STEP_MERGED = "• слито веток: {count}"
STEP_LETTERS = "• письма копиям: {count} — {whom}"
MERGED_EVENT = "mq.слито"
MERGE_JOURNAL = "merge-queue.jsonl"
ABANDONED_SNAPSHOT = "merge-queue/брошены.json"
MAIL_ROOT = "почта"
TONE_FILE = "память/TONE.md"
TONE_SOFT = re.compile(r"<!--\s*потолки:\s*мягкий=(\d{3,5})")
LOST_MORE = "и ещё {count}"
MARK_NAME = "status-report.last"
# Что не влезло в потолок: сборка пишет PENDING, --отметить после доставки переводит его в CARRY.
# Свёрнутая сделанная задача так приходит в следующем статусе, хотя метка уже ушла вперёд.
PENDING_NAME = "status-report.pending"
CARRY_NAME = "status-report.carry"
SYNTHETIC_PREFIX = "дело:"
# Карточка в этих статусах — работа сделана: оборванный помощник задачи уже не потерян.
FINISHED_CARD_STATUSES = ("test", "done", "принято")
H_DONE, H_DOING, H_NEXT = config.STATUS_HEADERS

# Этап — слово для владельца; для идущего запуска он выводится из его роли.
STAGE_OF_ROLE = {"вёл": "ведение задачи", "разведка": "разведка", "тесты": "тест", "код": "код",
                 "проверка": "проверка", "помощник": "работа"}
DEFAULT_TITLE = "работа"

TASK_MARK = re.compile(r"Часть:\s*((?:hr|pr)\.[\w.-]*\w)")
CARD_ID = re.compile(r"\b(?:hr|pr)\.[\w.-]*\w(?:#\d+)?")
EMPTY_BRACKETS = re.compile(r"\(\s*[,;]?\s*\)")
# Служебное слово или тире в хвосте читается как оборванная мысль: «…, а не…», «… — с…».
FUNCTION_WORDS = "для|по|в|на|из|к|ко|с|со|и|а|но|не|от|за|о|об|у|что|как|или|при|без|до|во|—|-"
DANGLING_TAIL = re.compile(rf"(?:\s+(?:{FUNCTION_WORDS}))+\s*$")
# Начало с служебного слова или одно слово после выкидывания латиницы — обрубок, не название задачи.
STUB_HEAD = re.compile(rf"(?:{FUNCTION_WORDS})(?:\s|$)", re.IGNORECASE)
EVOLUTION_TITLE = re.compile(r"^(\S+) от (\S+): [a-z0-9-]+$")
EVOLUTION_KIND_UNKNOWN = "?"
TITLE_SPLITS = (" — ", ": ")
# Место под «N. » перед заголовком в строке LINE_MAX.
NUMBER_ROOM = 4
NOTE_INDENT = 3   # отступ примечания под задачей
SPEC_FOLDER = re.compile(r"\.tasks/([^/]+)/")
DEV_MAP_TRAILER = re.compile(r"^Dev-Map:\s*(\S+)\s*$", re.MULTILINE)
CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
LATIN_TOKEN = re.compile(r"\S*[A-Za-z]\S*")
# Порядок ролей в «делали/делают»: вёл → тесты → код → проверка.
ROLE_ORDER = {"вёл": 0, "разведка": 1, "тесты": 2, "код": 3, "проверка": 4, "помощник": 5}
# «ревью» только в начале описания: слово посреди («правки по ревью») отмечает того, кто правит код.
TEST_WORD = re.compile(r"\b(?:тест\w*|проб(?:а|ы|у|ой|е)|tests?|probes?)\b|test_", re.IGNORECASE)
SCOUT_WORD = re.compile(r"investigat|survey|audit|measur|разбор|замер|исследов", re.IGNORECASE)
REVIEW_START = re.compile(r"(?:ревью|review)\b", re.IGNORECASE)

PARTS = ("records", "launches", "families", "entries", "sections", "sources", "report")
PART_FILES = tuple(Path(__file__).resolve().parent / "lib" / f"status_report_{part}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"status-report.py: нет части {_part}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--журнал-вызовов", dest="journal")
    parser.add_argument("--карта", dest="map")
    parser.add_argument("--очередь", dest="queue")
    parser.add_argument("--пачки", dest="batches")
    # Форма по задачам моделей из файла не берёт; ключ принят, чтобы прежние вызовы не падали.
    parser.add_argument("--модели", dest="models")
    parser.add_argument("--сессия", dest="session")
    parser.add_argument("--с", dest="since")
    parser.add_argument("--отметить", dest="mark")
    parser.add_argument("--json", dest="as_json", action="store_true")
    args = parser.parse_args()

    conf = config.из_файла(config.путь_harness_conf())
    labels = parse_labels(conf.get("STATUS_MODEL_LABELS", ""))
    log_dir = os.environ.get("LOG_DIR") or config.log_dir()
    passport = config.конфиг()
    project = os.environ.get("PROJECT_DIR") or passport.get("PROJECT_DIR", "")
    # Сторож канала пускает до STATUS_STRUCT_MAX_CHARS, а владелец читает до мягкого потолка TONE.md.
    ceiling = min(filter(None, (config.status_ceiling(conf), tone_ceiling(project))))
    mark_path = Path(log_dir) / MARK_NAME
    if args.mark:
        if parse_iso(args.mark) is None:
            print(f"--отметить: не ISO-время «{args.mark}»", file=sys.stderr)
            return 2
        write_mark(mark_path, args.mark)
        commit_carry(log_dir)
        return 0
    journal = Path(args.journal or f"{log_dir}/вызовы-агентов.jsonl")
    map_path = Path(args.map or f"{project}/dev-map.yaml")
    # Пустая сессия — весь журнал: работа прошлой сессии оркестратора иначе пропадает из статуса.
    session = args.session or ""
    since = parse_time(args.since) if args.since else datetime.now(timezone.utc) - DEFAULT_WINDOW
    since_last = conf.get("STATUS_DONE_SINCE_LAST") == "1"
    # Явный --с главнее метки; метки нет — прежнее окно.
    mark = read_mark(mark_path) if since_last and not args.since else None
    cut = Cut(since, mark)

    dev_map = yaml.safe_load(map_path.read_text(encoding="utf-8")) or {}
    cards = card_index(dev_map)
    rows = list(read_rows(journal))
    lost_after = lost_threshold(conf)
    launches = parse_launches(rows, session, cut, lost_after)
    assign_keys(launches)
    containers = container_keys(launches)
    lost, gone = split_lost(launches, rows, cut, lost_after, project)
    lost = [n for n in lost if n.call not in containers]
    tasks, loose = group_by_task(launches, containers)
    quiet_from = mark or since
    commits = card_commits(project, quiet_from)
    titles = {key: title_of(key, tasks.get(key, []), cards) for key in list(tasks) + list(commits)}
    attach_containers(tasks, launches, containers)
    carry = read_keys(Path(log_dir) / CARRY_NAME) if mark else set()
    shown = one_per_family(window_tasks(tasks, gone, carry, commits, cards), cards, commits)
    done, doing = split_tasks(shown, cards)
    shown_roots = {family_root(t.key, cards) for t in shown}
    taken = {cid for cid in cards if family_root(cid, cards) in shown_roots}
    upcoming, fallback = upcoming_lines(args, map_path, dev_map, taken)
    sessions = {r["session"] for r in rows if r.get("session")}
    orchestrating = orchestrator_alive(project, sessions, lost_after)
    working = orchestrating or any(not n.done and n.call not in gone for n in launches.values())
    done_empty = idle_phrase(quiet_from, last_finish(rows), working) if since_last else NOTHING
    fresh_loose = [n for n in loose if n.fresh and n.call not in gone]
    commits_of = lambda t: family_commits(family_root(t.key, cards), cards, commits)
    sections = [
        Section(H_DONE, [done_entry(t, titles, labels, project, commits_of(t)) for t in done],
                sum(n.done for n in fresh_loose), done_empty,
                work_steps(conf, log_dir, passport.get("PROJECT_NAME", ""), quiet_from)),
        Section(H_DOING, [doing_entry(t, titles, labels, commits_of(t), orchestrating) for t in doing], sum(not n.done for n in fresh_loose), NOTHING),
    ]
    umbrellas_done = {root for t in done if (root := family_root(t.key, cards)) != t.key}
    finished = lambda n: task_finished(n, cards, project, umbrellas_done)
    continued = lambda n: continued_by_other(n, launches)
    account = account_line()
    tail = "".join("\n" + line for line in (abandoned_line(log_dir), unanswered_line(project), account) if line)
    text = assemble(Report(sections, lost_items(lost, titles, labels, finished, continued), upcoming, fallback),
                    ceiling - len(tail))
    text += tail
    if args.as_json:
        parts, lines = direction_names(dev_map), line_titles(dev_map)
        make = lambda t: task_json(t, titles, cards, labels, parts, lines)
        waiting, waiting_total = waiting_json(dev_map)
        report = {"version": 1, "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                  "text": text, "doing": [make(t) for t in doing], "doing_more": 0,
                  "delivered": [make(t) for t in done], "delivered_more": 0, "other": len(fresh_loose),
                  "waiting_owner": waiting, "waiting_total": waiting_total, "next": upcoming, "account": account}
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(text)
    write_atomic(Path(log_dir) / PENDING_NAME, json.dumps(sections[0].hidden_keys(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
