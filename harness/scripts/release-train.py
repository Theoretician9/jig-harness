#!/usr/bin/env python3
"""Поезд выпусков по заполнению (спека поезда выпусков §5; слово владельца 04.12).

Водитель поверх `publish.sh --поезд`: решает «пора ли», судит согласие и «Стоп» владельца,
берёт прошлый зелёный срез, когда свежий красный, переводит исход publish.sh в состояние 1–5
(§4.2), пишет train.day и шлёт владельцу одну весть — итог хода. Ворота, сборку и публикацию
не повторяет.

  release-train.py --ход [--на ISO]                      заход (cron, каждые 5 минут)
  release-train.py --сухо --на ISO                       срез, состав, решение; ничего не пишет
  release-train.py --согласие [--на ISO]                 суд согласия: код 0 или 1 с причиной
  release-train.py --selftest                            пробы scripts/test_release_train.py

Расписания нет: RELEASE_TRAIN_AT — только выключатель (пусто — поезд выключен). Два режима:
  * новый поезд (прошлый встал: выпустил, нечего везти, отказ не красными) — едет от одной
    правки (срез пакета не тот, что у прошлого выпуска), когда очередь слияния пуста или с
    прибытия прошлого поезда (конец его хода, train.day «конец») прошло `ждёт_очередь_мин`
    release-train.yaml: правки на последних стадиях дожидаются, но не дольше;
  * повтор после красных (прошлый ход отказал красными ворот, состояние 3–4) — не ждёт ни
    очереди, ни часа: первый заход с новым срезом master везёт HEAD; короткий путь (зачёт
    зелёного прошлых ходов, повтор типовой копии с красных) — внутри publish.sh --поезд.
Тот же срез после отказа не гоняется по кругу. Слово «перезапусти поезд» (позже прибытия) —
ускоритель: не ждёт очередь и везёт HEAD и без нового среза. «Стоп» судит admit от прибытия.

Замок хода — свой (release-train-day.lock): release-train.lock берёт сам publish.sh без
ожидания, и поезд, державший его во время зова, отказал бы своему же ходу.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import functools
import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import events  # noqa: E402
import owner_word  # noqa: E402
import release_draft  # noqa: E402
import release_notes  # noqa: E402
import train_consent  # noqa: E402
import train_journal  # noqa: E402
import yaml  # noqa: E402

sys.path.insert(0, str(HERE))
import version  # noqa: E402

SRC = "scripts/release-train.py"
DAY_LOCK = "release-train-day.lock"
CONFIG = "harness/config/release-train.yaml"
DEFAULT_WINDOW = 20
DEFAULT_QUEUE_WAIT_MIN = 60
DEFAULT_PER_TURN = 20
# Метка, которую очередь слияния ставит в коммит пакета: ветка и вершина проекта — пара прицепа.
QUEUE_LABEL = re.compile(r"^Очередь слияния: \S+ ([0-9a-f]{12})$", re.MULTILINE)
# Каталоги заявок merge-queue.py: поданные, ещё не слитые ветки (поданы, в пачке, держатся до
# зелёного master). Недописанные «.tmp-*» — тоже подача.
QUEUE_PENDING = ("заявки", "взяты", "держатся")
BUSY_WORD = "уже идёт"
STOP_REASON = train_consent.STOP_REASON
SHOWN_IDS = 10
NOTES_FILE = release_notes.ИМЯ_ФАЙЛА
# Начало сообщения коммита записи поезда: по нему поезд узнаёт свою запись в пакете.
NOTES_COMMIT = "Что нового: запись о выпуске"
SHIFT_RENUMBER = "Что нового: номер записи смены"
SHIFT_APPEND = "Что нового: в запись смены — пункты слитого после неё"
# Все коммиты поезда в файле заметок: первый коммит файла НЕ из них — начало записи смены.
TRAIN_NOTES = (NOTES_COMMIT, SHIFT_RENUMBER, SHIFT_APPEND)
QUEUE_LOCK_NAME = "merge-queue.lock"
QUEUE_LOCK_WAIT_S = 120
RELEASE_DATA = "harness/config/release.yaml"
# Состояние publish.sh (последняя train.step) → состояние дня §4.2.
STATE_OF = {"выпущен": 2, "нечего везти": 1, "красный выбор": 3, "красное ядро": 4, "не дошли": 5}
# Отказ красными ворот (выбор или ядро): после него повтор не копит и не ждёт очередь.
RED_STATES = (3, 4)


class Context:
    """Корни, ключи и логическое время хода: всё, чего ход не выбирает сам."""

    def __init__(self, argv: list[str]) -> None:
        keys = config.конфиг()
        self.project = Path(keys["PROJECT_DIR"])
        self.log = Path(events.log_dir())
        self.package = config.katalog_paketa()
        self.build = keys.get("PUBLIC_BUILD_DIR") or None
        self.remote, self.branch = keys.get("PUBLIC_REMOTE", ""), keys.get("PUBLIC_BRANCH", "")
        # Выключатель — ручка носителя, как у допуска: ход и замок 2 судят одну правду.
        self.train_at = (owner_word.носитель().ручки.get("RELEASE_TRAIN_AT") or "").strip()
        self.started = time.monotonic()
        self.at = (dt.datetime.fromisoformat(argv[argv.index("--на") + 1]) if "--на" in argv
                   else dt.datetime.now().astimezone())
        conf = _read_yaml(self.project / CONFIG)
        self.window = int(conf.get("окно_срезов") or DEFAULT_WINDOW)
        self.queue_wait_min = int(conf.get("ждёт_очередь_мин") or DEFAULT_QUEUE_WAIT_MIN)
        self.per_turn = int(conf.get("прицепов_на_ход") or DEFAULT_PER_TURN)

    @property
    def journal(self) -> Path:
        return self.log / train_journal.JOURNAL

    def now(self) -> dt.datetime:
        """Логическое «сейчас»: время захода плюс прошедшее с его начала — конец хода."""
        return self.at + dt.timedelta(seconds=time.monotonic() - self.started)


def _read_yaml(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def git(repo: Path, *args: str) -> str:
    return train_journal.git(repo, *args)


def own_rows(ctx: Context, event: str) -> list[dict]:
    return [r for r in train_journal.rows(ctx.journal) if r.get("src") == SRC and r.get("event") == event]


def record(ctx: Context, event: str, data: dict, outcome: str = "ok") -> None:
    # «конец» — прибытие поезда: от него новый поезд ждёт очередь, а допуск судит «Стоп».
    events.emit(SRC, event, outcome, journal="release-train",
                data={"на": ctx.at.isoformat(), "конец": ctx.now().isoformat(), **data})


def say(ctx: Context, text: str) -> bool:
    """Доставлено ли: сторож канала отказывает кодом tg_send.sh, а не исключением."""
    print(text)
    return subprocess.run(["bash", str(ctx.project / "scripts" / "tg_send.sh"), text]).returncode == 0


def red_key(name: str) -> str:
    return "release-train:red-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:12]


def card(ctx: Context, key: str, title: str, text: str) -> None:
    """Карточка по alert-task.py. Ключ тревоги — латиница (patterns.КЛЮЧ_ТРЕВОГИ), русское имя
    проверки — в заголовке и тексте."""
    tool = [sys.executable, str(ctx.project / "scripts" / "alert-task.py")]
    subprocess.run([*tool, "--key", key, "--title", title, "--text", text])


def previous_release(ctx: Context) -> dict | None:
    return train_journal.previous_release(ctx.journal, ctx.project, ctx.build, ctx.remote, ctx.branch)


def composition(ctx: Context, since: str, slice_sha: str) -> tuple[list[str], list[str]]:
    """(все задачи диапазона, не проверенные владельцем) — трейлеры Dev-Map и разбор замка 3."""
    body = git(ctx.project, "log", "--format=%B", f"{since}..{slice_sha}") if since else ""
    ids = sorted(set(re.findall(r"^Dev-Map: *(\S+)", body, re.MULTILINE)))
    if not ids:
        return [], []
    env = {**os.environ, "DEVMAP": str(ctx.project / "dev-map.yaml"),
           "DEVMAP_ARCHIVE": str(ctx.project / "docs" / "dev-map-archive.yaml"), "IDS": " ".join(ids)}
    out = subprocess.run([sys.executable, "-I", str(HERE / "vitrina_status.py")], capture_output=True,
                         text=True, env=env).stdout
    return ids, [line.split()[0] for line in out.splitlines() if line.strip()]


def notes_at(ctx: Context, sha: str) -> str | None:
    """Файл заметок в срезе пакета; None — файла нет, поезд его не заводит."""
    return git(ctx.package, "show", f"{sha}:{NOTES_FILE}") if git(
        ctx.package, "cat-file", "-t", f"{sha}:{NOTES_FILE}") else None


def next_version(ctx: Context, prev: dict) -> str:
    """Номер записи — тем же счётом, что тег выпуска: version.py по пакету от прошлого среза."""
    own = ctx.project / RELEASE_DATA
    data = version.данные(own if own.is_file() else version.ДАННЫЕ_ПО_УМОЛЧАНИЮ)
    added = version.добавленные_механизмы(ctx.package, prev["срез_пакета"], data["минор_если_добавлен"])
    return version.поднять(str(prev["тег"]).lstrip("v"), "минор" if added else "патч")


def own_top(ctx: Context, package_sha: str) -> bool:
    """Верхнюю запись писал поезд: последний коммит файла заметок — его, а не смены."""
    return git(ctx.package, "log", "-1", "--format=%s", package_sha, "--", NOTES_FILE).startswith(NOTES_COMMIT)


@functools.cache
def tasks_of(project: Path) -> dict:
    """Карта и архив: живой разбор стоит ~11 с, поэтому только по нужде и один раз за ход."""
    return release_draft.tasks_by_id(project / "dev-map.yaml", project / "docs" / "dev-map-archive.yaml")


def shift_started(ctx: Context, prev: dict, package_sha: str) -> int:
    """Секунды первого коммита файла заметок не от поезда в диапазоне выпуска; 0 — записи смены нет."""
    log = git(ctx.package, "log", "--reverse", "--format=%ct %s", f"{prev['срез_пакета']}..{package_sha}",
              "--", NOTES_FILE)
    for line in log.splitlines():
        stamp, _, subject = line.partition(" ")
        if not subject.startswith(TRAIN_NOTES):
            return int(stamp)
    return 0


def shift_unlisted(ctx: Context, prev: dict, cut: dict) -> tuple[list[str], list[str]]:
    """(исправлено, добавлено) по карточкам, слитым после начала записи смены: смена их не описала."""
    since = shift_started(ctx, prev, cut["срез_пакета"])
    if not since or not prev["срез_проекта"]:
        return [], []
    log = git(ctx.project, "log", "--format=%x1e%ct%n%B", f"{prev['срез_проекта']}..{cut['срез_проекта']}")
    ids = release_draft.merged_after(log, since)
    return release_draft.sections(ids, tasks_of(ctx.project))[:2] if ids else ([], [])


def notes_missing(ctx: Context, prev: dict, cut: dict) -> bool:
    """В срезе есть файл заметок, а записи нового номера нет: верхняя уже выходила (замок 6в
    откажет) или называет другой номер — свою или смены (до хода влит новый механизм); либо в
    записи смены не хватает пунктов слитого после неё."""
    text, released = notes_at(ctx, cut["срез_пакета"]), notes_at(ctx, prev["срез_пакета"])
    if text is None:
        return False
    if release_draft.needs_draft(text, released or "") or (
            release_draft.top_number(text) != next_version(ctx, prev)):
        return True
    return not own_top(ctx, cut["срез_пакета"]) and release_draft.append_top(
        text, *shift_unlisted(ctx, prev, cut)) != text


def draft_notes(ctx: Context, prev: dict, now: dict) -> tuple[dict, str]:
    """(срез хода, отказ). Записи для нового номера нет — поезд коммитит её поверх HEAD пакета под
    замком очереди слияния (тем же, что берёт выпуск), срез хода — этот коммит. У записи смены
    (верхней, ещё не выходившей) поезд меняет только номер в заголовке."""
    if not notes_missing(ctx, prev, now):
        return now, ""
    # Карту разбирают до замка: очередь слияния ждёт его, пока поезд держит.
    tasks = tasks_of(ctx.project)
    with open(ctx.log / QUEUE_LOCK_NAME, "a") as lock:
        deadline = time.monotonic() + QUEUE_LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    return now, "очередь слияния занята: запись «Что нового» не закоммичена"
                time.sleep(0.2)
        head = heads(ctx)
        if not notes_missing(ctx, prev, head):
            return head, ""
        return write_notes(ctx, prev, head, tasks)


def write_notes(ctx: Context, prev: dict, head: dict, tasks: dict) -> tuple[dict, str]:
    if git(ctx.package, "status", "--porcelain", "--", NOTES_FILE):
        return head, f"в пакете незакоммиченная правка {NOTES_FILE}: поезд её не затирает"
    number = next_version(ctx, prev)
    text, released_text = notes_at(ctx, head["срез_пакета"]), notes_at(ctx, prev["срез_пакета"]) or ""
    if not release_draft.needs_draft(text, released_text) and not own_top(ctx, head["срез_пакета"]):
        # Номер ставит поезд, а не смена: у записи смены меняется только номер в заголовке.
        new = release_draft.renumber_top(text, number)
        if release_draft.top_number(new) != number:
            return head, f"верхняя запись {NOTES_FILE} без «Выпуск X.Y.Z» в заголовке: номер {number} не поставить"
        message = f"{SHIFT_RENUMBER} — {number}" if new != text else f"{SHIFT_APPEND} {number}"
        new = release_draft.append_top(new, *shift_unlisted(ctx, prev, head))
    else:
        ids, _ = composition(ctx, prev["срез_проекта"], head["срез_проекта"])
        if not ids:
            return head, ""
        if not release_draft.needs_draft(text, released_text):
            text = release_draft.drop_top(text)  # своя запись со старым номером — заменяется
        message = f"{NOTES_COMMIT} {number}"
        new = release_draft.insert_top(text, release_draft.entry(ctx.at.date().isoformat(), number,
                                                                 *release_draft.sections(ids, tasks)))
    released = {title for title, _ in release_notes.записи(released_text)}
    if refusals := release_notes.отказы(new, released):
        return head, "запись «Что нового» не прошла замок 6в: " + "; ".join(refusals)
    (ctx.package / NOTES_FILE).write_text(new, encoding="utf-8")
    git(ctx.package, "add", "--", NOTES_FILE)
    git(ctx.package, "commit", "-q", "-m", message, "--", NOTES_FILE)
    after = git(ctx.package, "rev-parse", "HEAD")
    if after == head["срез_пакета"]:
        return head, f"коммит записи «Что нового» в пакет не прошёл: {NOTES_FILE} изменён, не закоммичен"
    return {"срез_проекта": head["срез_проекта"], "срез_пакета": after}, ""


def composition_text(ids: list[str], unverified: list[str]) -> str:
    # Весть обязана влезть в предел сторожа канала (1200 знаков): весь список id его превышал.
    more = f" и ещё {len(unverified) - SHOWN_IDS}" if len(unverified) > SHOWN_IDS else ""
    tail = f": {', '.join(unverified[:SHOWN_IDS])}{more}" if unverified else ""
    return f"{len(ids)} задач, не проверено тобой {len(unverified)}{tail}"


def publish(ctx: Context, package_sha: str = "") -> tuple[dict, str]:
    """Зов publish.sh --поезд. Вердикт — последняя train.step после зова, а не вывод."""
    before = len(train_journal.rows(ctx.journal))
    done = subprocess.run(["bash", str(ctx.project / "scripts" / "publish.sh"), "--поезд",
                           *([package_sha] if package_sha else [])], capture_output=True, text=True)
    output = done.stdout + done.stderr
    print(output, end="" if output.endswith("\n") else "\n")
    steps = [r["data"] for r in train_journal.rows(ctx.journal)[before:] if r.get("event") == "train.step"]
    return (steps[-1] if steps else {"состояние": "отказ"}), output


def heads(ctx: Context) -> dict:
    """Срез на момент захода: его везёт ход, по нему судится, сменилось ли что-то с отказа."""
    return {"срез_проекта": git(ctx.project, "rev-parse", "master"),
            "срез_пакета": git(ctx.package, "rev-parse", "HEAD")}


def labeled_project(ctx: Context, package_sha: str) -> str:
    """Коммит проекта, из которого очередь слияния сделала этот коммит пакета, или ""."""
    label = QUEUE_LABEL.search(git(ctx.package, "log", "-1", "--format=%B", package_sha))
    return git(ctx.project, "rev-parse", "--verify", "-q", f"{label.group(1)}^{{commit}}") if label else ""


def carried(ctx: Context, prev: dict | None, bounded: bool) -> tuple[dict, dict]:
    """(срез хода, строка train.cut). Прицеп — коммит пакета после выпущенного среза пакета: его
    везёт publish.sh. Ход берёт не больше per_turn — последний прицеп с меткой очереди среди
    первых N; его пара (метку очередь ставит под своим замком) идёт в train.cut. Иначе — HEAD
    целиком: heads() читает проект и пакет без замка очереди и пары не даёт, срез проекта
    publish.sh снимает сам под замком; меток нет — в train.cut «без_метки»."""
    head = heads(ctx)
    since = prev["срез_пакета"] if prev else ""
    cars = git(ctx.package, "rev-list", "--reverse", f"{since}..{head['срез_пакета']}").split() if since else []
    cut = {"прицепов": len(cars), "без_метки": False}
    if not bounded or len(cars) <= ctx.per_turn:
        return head, cut
    for package_sha in reversed(cars[:ctx.per_turn]):
        project_sha = labeled_project(ctx, package_sha)
        if project_sha:
            pair = {"срез_проекта": project_sha, "срез_пакета": package_sha}
            return pair, {**cut, **pair}
    return head, {**cut, "без_метки": True}


def overload(ctx: Context, lag: int) -> tuple[bool, bool]:
    """(перегруз, тревога). Перегруз начинается выше 3N и держится, пока отставание не станет ≤ N;
    тревога — только на входе в него."""
    cuts = own_rows(ctx, "train.cut")
    was = bool(cuts and cuts[-1]["data"].get("перегруз"))
    over = lag > 3 * ctx.per_turn or (was and lag > ctx.per_turn)
    return over, over and not was


def last_day(ctx: Context) -> dict:
    """data последнего хода поезда (train.day) или {} — поезда ещё не было."""
    days = own_rows(ctx, "train.day")
    return days[-1]["data"] if days else {}


def same_slice(last: dict, now: dict) -> bool:
    """Прошлый ход не поехал на том же срезе: тот же срез дал бы тот же отказ — круга нет."""
    return last.get("решение") == "не поехал" and (
        (last.get("срез_проекта"), last.get("срез_пакета")) == (now["срез_проекта"], now["срез_пакета"]))


def journal_cut(ctx: Context, now: dict) -> dict:
    """Срез, который повезёт publish.sh: проект — из последней записи журнала с этим срезом пакета
    (его train_journal_find), иначе master. Коммиты проекта мимо пакета (передача, карта) срез не
    меняют: суд по master гонял ворота на том же срезе каждый заход и держал очередь слияния."""
    found = [r["data"]["срез_проекта"] for r in train_journal.rows(ctx.journal)
             if r["data"].get("срез_пакета") == now["срез_пакета"] and r["data"].get("срез_проекта")]
    return {**now, "срез_проекта": found[-1]} if found else now


def after_red(ctx: Context) -> bool:
    """Последний ход с воротами отказал красными и не выпустил: повтор идёт сразу, ничего не копит.

    Отказы до ворот (состояние None: «Стоп», нет согласия, «уже идёт») поезд не останавливали
    полностью — режим судит последний ход, дошедший до вердикта ворот."""
    gated = [r["data"] for r in own_rows(ctx, "train.day") if r["data"].get("состояние") is not None]
    last = gated[-1] if gated else {}
    return last.get("решение") == "не поехал" and last.get("состояние") in RED_STATES


def filled(ctx: Context) -> bool:
    """Новый поезд ждёт правки на последних стадиях (очередь слияния), но не дольше предела
    с прибытия прошлого поезда — вечно занятая очередь иначе морила бы выпуск."""
    came = train_journal.arrival(ctx.journal, gated=True)
    return (not merge_queue_busy(ctx) or came is None
            or ctx.at - came >= dt.timedelta(minutes=ctx.queue_wait_min))


def merge_queue_busy(ctx: Context) -> bool:
    queue = ctx.log / "merge-queue"
    return any(any((queue / sub).iterdir()) for sub in QUEUE_PENDING if (queue / sub).is_dir())


def not_going(ctx: Context, reason: str, now: dict, *, tell: bool = False) -> int:
    """Срез в записи — срез хода now: по нему следующий заход судит «тот же срез — не ехать»."""
    record(ctx, "train.day", {"состояние": None, "решение": "не поехал", "причина": reason, **now},
           "refused")
    print(f"поезд не поехал: {reason}")
    if tell:
        say(ctx, f"Поезд выпусков не пойдёт: {reason}")
    return 0


def restart_moment(ctx: Context) -> float | None:
    """Момент годного слова «перезапусти поезд» (позже прибытия прошлого поезда) или None."""
    holder = owner_word.носитель()
    day_start, came = train_consent.arrival_moment(ctx.at.timestamp(), holder)
    return train_consent.restart_word(day_start, came, ctx.at.timestamp(), holder)


def depart(ctx: Context) -> int:
    """Заход под замком: ехать ли сейчас — новый поезд, повтор после красных или перезапуск."""
    restart = restart_moment(ctx)
    red = after_red(ctx)
    prev = previous_release(ctx)
    # Повтор после красных везёт HEAD: починка, влитая дальше N-го прицепа, иначе не уехала бы.
    now, cut = carried(ctx, prev, bounded=not red)
    last, judged = last_day(ctx), journal_cut(ctx, now)
    if restart is None and same_slice(last, judged):
        record(ctx, "train.skip", {"причина": "пропуск: срез не изменился", "отказ": last.get("причина"),
                                   "состояние": last.get("состояние"), **judged})
        return 0
    if prev is None:
        return refuse(ctx, "прошлого выпуска нет — первая публикация: publish.sh --первая", now)
    if now["срез_пакета"] == prev["срез_пакета"]:
        # Нечего везти — тишина; слово перезапуска гасится записью хода.
        if restart is not None:
            record(ctx, "train.day", {"прошлый_тег": prev["тег"], "состояние": 1, "решение": "нечего везти", **now})
        return 0
    overloaded, alarm = overload(ctx, cut["прицепов"])
    if restart is None and not red and not overloaded and not filled(ctx):
        return 0
    ok, why, _ = train_consent.admit(ctx.at.timestamp(), project=ctx.project)
    if not ok:
        return refuse(ctx, why, now)
    again = "перезапуск" if restart is not None else "повтор после красных" if red else ""
    return run_train(ctx, prev, now, again, cut, (overloaded, alarm))


def run_train(ctx: Context, prev: dict, now: dict, again: str, cut: dict, load: tuple[bool, bool]) -> int:
    """Ход на срезе now; again — имя повтора или перезапуска для владельца. train.cut ложится до
    зова: пару ограниченного среза publish.sh берёт из него (срез проекта по срезу пакета); ход
    HEAD целиком пары не пишет — срез проекта publish.sh снимает сам под замком очереди."""
    if "срез_пакета" in cut and notes_missing(ctx, prev, now):
        # Ограниченный срез без записи: запись ляжет поверх HEAD, поэтому едет HEAD целиком.
        cut = {"прицепов": cut["прицепов"], "без_метки": False, "запись": True}
        now = heads(ctx)
    record(ctx, "train.cut", {**cut, "перегруз": load[0]})
    if load[1]:
        say(ctx, f"Поезд отстаёт на {cut['прицепов']} коммитов: ход везёт по {ctx.per_turn}, ходы идут без паузы.")
    now, why = draft_notes(ctx, prev, now)
    if why:
        return not_going(ctx, why, now, tell=is_news(ctx, why))
    package_head, project_head = now["срез_пакета"], now["срез_проекта"]
    ids, unverified = composition(ctx, prev["срез_проекта"], project_head)
    base = {"прошлый_тег": prev["тег"], "задач": len(ids), "не_проверено": len(unverified)}
    structure = composition_text(ids, unverified)
    if again:
        structure = f"{again} на срезе {package_head[:7]}: {structure}"
    first, output = publish(ctx, package_head)
    if first.get("состояние") == "отказ":
        if BUSY_WORD in output:
            return not_going(ctx, f"поезд {BUSY_WORD}", now)
        if STOP_REASON in output:
            return cancelled(ctx, now)
        reason = (output.strip().splitlines() or ["publish.sh отказал"])[-1]
        carried = {"срез_проекта": project_head, "срез_пакета": package_head}
        return stop_day(ctx, base, None, carried, reason, "release-train:refused")
    return settle(ctx, prev, first, base, structure)


def day_row(ctx: Context, base: dict, state: int | None, decision: str, step: dict, **extra) -> None:
    record(ctx, "train.day", {**base, "состояние": state, "решение": decision,
                              "срез_проекта": step.get("срез_проекта"), "срез_пакета": step.get("срез_пакета"),
                              "тег": step.get("тег") or "", "красные": step.get("красные") or "", **extra},
           "ok" if state in (1, 2, 3) else "refused")


def settle(ctx: Context, prev: dict, first: dict, base: dict, structure: str) -> int:
    """Первый ход дал вердикт: выпущен, нечего везти, не дошли, красный выбор, красное ядро."""
    state = STATE_OF.get(first.get("состояние"))
    if state == 2:
        day_row(ctx, base, 2, "выпуск", first)
        say(ctx, f"Выпуск {first.get('тег')}: {structure}")
        return 0
    if state == 1:
        day_row(ctx, base, 1, "нечего везти", first)
        return 0
    if state == 5:
        return stop_day(ctx, base, 5, first, "ворота не дошли", "release-train:not-finished")
    if state in (3, 4):
        return on_red(ctx, prev, first, base, structure)
    return stop_day(ctx, base, None, first, f"publish.sh: {first.get('состояние')}", "release-train:refused")


def on_red(ctx: Context, prev: dict, first: dict, base: dict, structure: str) -> int:
    """Красно на свежем срезе: прошлый зелёный срез, повтор ядра только на нём (§4.2 п. 3–4)."""
    reds = [name for name in (first.get("красные") or "").split(", ") if name]
    for name in reds:
        card(ctx, red_key(name), f"красная проверка в поезде: {name}",
             f"Срез поезда не поехал: красная проверка «{name}». Починить.")
    green = train_journal.previous_green(ctx.journal, ctx.project, prev["срез_проекта"], ctx.window)
    second = publish(ctx, green["срез_пакета"])[0] if green else None
    if second and second.get("состояние") == "выпущен":
        day_row(ctx, base, 3, "прошлый зелёный", second, красные_свежего=", ".join(reds))
        say(ctx, f"Выпуск {second.get('тег')} на прошлом зелёном срезе: свежий срез красный "
                 f"({', '.join(reds) or first.get('ядро') or 'ядро'}). {structure}")
        return 0
    if second and second.get("состояние") == "не дошли":
        return stop_day(ctx, base, 5, second, "ворота не дошли", "release-train:not-finished")
    if first.get("состояние") == "красное ядро" and (second is None or second.get("состояние") == "красное ядро"):
        return stop_day(ctx, base, 4, first, f"красное ядро — {first.get('ядро')}", "release-train:core")
    why = "прошлого зелёного среза нет" if second is None else f"прошлый зелёный срез: {second.get('состояние')}"
    day_row(ctx, base, 3, "не поехал", {**first, "тег": ""}, причина=why)
    say(ctx, f"Поезд не ушёл: {'красные ' + ', '.join(reds) + '; ' if reds else ''}{why}.")
    return 0


def stop_day(ctx: Context, base: dict, state: int | None, step: dict, why: str, key: str) -> int:
    # Новость судится до записи хода: после неё last_day вернул бы этот же отказ.
    news = is_news(ctx, why)
    day_row(ctx, base, state, "не поехал", {**step, "тег": ""}, причина=why)
    if news:
        say(ctx, f"Поезд не ушёл: {why}.")
    else:
        print(f"поезд не поехал: {why} (повтор — владельцу не шлётся)")
    card(ctx, key, f"поезд выпусков не ушёл: {why}", f"Выпуск остановлен: {why}. Уровень: починка.")
    return 0


def is_news(ctx: Context, why: str) -> bool:
    """Владельцу об отказе говорят при переходе: прошлый ход был или не ехал по другой причине."""
    last = last_day(ctx)
    return last.get("решение") != "не поехал" or last.get("причина") != why


def cancelled(ctx: Context, now: dict) -> int:
    """«Стоп» владельца: его слово, а не поломка — одно сообщение и без карточки. Срез в записи
    держит выход до новой правки: тот же срез после отказа не гоняется."""
    record(ctx, "train.day", {"состояние": None, "решение": "не поехал", "причина": STOP_REASON, **now},
           "refused")
    say(ctx, "Поезд отменён по твоему слову.")
    return 0


def refuse(ctx: Context, why: str, now: dict) -> int:
    """Отказ до зова publish.sh: запись хода на срезе now, при переходе — слово владельцу."""
    if why == STOP_REASON:
        return cancelled(ctx, now)
    return not_going(ctx, why, now, tell=is_news(ctx, why))


def step(ctx: Context) -> int:
    """Заход под замком хода: выход или ничего."""
    with open(ctx.log / DAY_LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ход поезда уже идёт — этот заход ничего не делает")
            return 0
        return depart(ctx)


def dry(ctx: Context) -> int:
    prev = previous_release(ctx)
    project_head, package_head = git(ctx.project, "rev-parse", "master"), git(ctx.package, "rev-parse", "HEAD")
    ids, unverified = composition(ctx, prev["срез_проекта"] if prev else "", project_head)
    print(f"срез: проект {project_head} пакет {package_head}")
    print(f"состав: {composition_text(ids, unverified)}")
    ok, why, _ = train_consent.judge(ctx.at.timestamp(), project=ctx.project)
    if not ok:
        print(f"решение: не ехать — {why}")
    elif prev is None:
        print("решение: не ехать — прошлого выпуска нет")
    elif package_head == prev["срез_пакета"]:
        print("решение: нечего везти")
    else:
        print("решение: ехать")
    return 0


def main(argv: list[str]) -> int:
    if "--selftest" in argv:
        os.execv(sys.executable, [sys.executable, str(HERE / "test_release_train.py")])
    if "--ход" in argv and "--на" in argv and owner_word.носитель.__module__ == "owner_word":
        # Носитель, подменённый пробой, живёт не в owner_word; машинный — всегда в нём.
        print("--на в --ход не принимается: боевой ход судится по часам машины")
        return 2
    ctx = Context(argv)
    if "--согласие" in argv:
        ok, why, _ = train_consent.judge(ctx.at.timestamp(), project=ctx.project)
        print(why)
        return 0 if ok else 1
    if "--сухо" in argv:
        return dry(ctx)
    if "--ход" not in argv:
        print(__doc__)
        return 2
    if not ctx.train_at:
        print("поезд выключен (RELEASE_TRAIN_AT пуст)")
        return 0
    if not re.fullmatch(r"\d{1,2}:\d{2}", ctx.train_at):
        print(f"RELEASE_TRAIN_AT=«{ctx.train_at}» — нужно «ЧЧ:ММ»")
        return 2
    return step(ctx)


if __name__ == "__main__":
    if "--ход" in sys.argv:
        # Заход крона: запуск и метка жизни — в журнал запусков, свой, чтобы журнал срезов не пух.
        sys.exit(events.run(SRC, lambda: main(sys.argv[1:]), journal="release-train-run",
                            name="release-train", heartbeat="release-train"))
    sys.exit(main(sys.argv[1:]))
