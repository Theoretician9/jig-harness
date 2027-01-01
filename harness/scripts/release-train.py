#!/usr/bin/env python3
"""Поезд выпусков по заполнению (спека поезда выпусков §5; слово владельца 04.12).

Водитель поверх `publish.sh --поезд`: решает «пора ли», судит «Стоп» владельца (согласия не ждёт),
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
    очереди, ни часа: первый заход с новым срезом master прогоняет на нём красные прошлого хода
    (still_red). Ещё красны — полного хода нет: едет прошлый зелёный срез (ride_green), без него —
    пропуск без вести. Стоячий срез перегоняет их раз в `красное_держит_мин`: выбор починку с красной
    мог не связать. Позеленели или не прогнались — везёт HEAD; короткий путь (зачёт
    зелёного прошлых ходов, повтор типовой копии с красных) — внутри publish.sh --поезд.
Тот же срез после отказа не гоняется по кругу. Слово «перезапусти поезд» (позже прибытия) —
ускоритель: не ждёт очередь и везёт HEAD и без нового среза. «Стоп» судит admit от прибытия.

После выпуска, уже без замка хода, — перепроверка открытых тревог master-red на нынешнем master
(recheck_master_reds): постоянная проверка master выключена, и гасить их больше некому.

Второй сервер поезд и пачки очереди слияния берут по очереди (lib/server_turn.py): ход поезда — от конца
чек-листа (он идёт здесь) до конца ворот; заход, не дошедший до ворот, хода не берёт.

Замок хода — свой (release-train-day.lock): release-train.lock берёт сам publish.sh без
ожидания, и поезд, державший его во время зова, отказал бы своему же ходу.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import functools
import hashlib
import importlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import events  # noqa: E402
import owner_word  # noqa: E402
import queue_lock  # noqa: E402
import release_draft  # noqa: E402
import release_notes  # noqa: E402
import server_turn  # noqa: E402
import train_consent  # noqa: E402
import train_journal  # noqa: E402
import yaml  # noqa: E402
from train_news import (  # noqa: E402
    CHANNEL_LIMIT, OVERRUN_NEWS, SRC, already_told, last_day, own_rows, record, red_names, say, say_overruns,
    say_refusal, tell_refusal)

sys.path.insert(0, str(HERE))
import transliterate  # noqa: E402
import version  # noqa: E402

DAY_LOCK = "release-train-day.lock"
CONFIG = "harness/config/release-train.yaml"
QUARANTINE = "harness/config/gates-quarantine.yaml"
DEFAULT_WINDOW = 20
DEFAULT_QUEUE_WAIT_MIN = 60
DEFAULT_RED_HOLD_MIN = 60
DEFAULT_PER_TURN = 20
# Срок зова publish.sh (ручка TRAIN_PUBLISH_TIMEOUT_SEC) — сигнал, а не обрыв (слово владельца 15.12
# 21:5x: «если время больше ограниченного, надо понять почему»): за сроком — строка train.overrun
# с секундами стадий и тревога. Обрыв — только зависание: publish.sh молчит и журналы поезда
# (release-train* в LOG_DIR: стадии, ворота, живой вывод 6г) не растут TRAIN_PUBLISH_HANG_SEC.
DEFAULT_PUBLISH_TIMEOUT_SEC = 5400
DEFAULT_PUBLISH_HANG_SEC = 2700
HANG_POLL_SEC = 5
# От SIGTERM группе до SIGKILL: trap выхода publish.sh успевает убрать за собой.
KILL_GRACE_SEC = 30
# Вопрос сборке и удалённому после предела: с KILL_GRACE_SEC ход укладывается в предел + 1 мин.
# 10 с: под нагрузкой сам ход съедает ~14 с, а живой ls-remote отвечает за 1–2 с.
REMOTE_QUERY_SEC = 10
BUSY_WORD = "уже идёт"
STOP_REASON = train_consent.STOP_REASON
SHOWN_IDS = 10
NOTES_FILE = release_notes.ИМЯ_ФАЙЛА
# Переписанная человеческим языком история выпусков: поезд подставляет её вместо старых записей базы.
NOTES_HISTORY = "harness/config/release-notes-history.md"
ENTRY_NUMBER = re.compile(r"^## .*?Выпуск (\d+(?:\.\d+)+)")
# Сообщения коммитов поезда в файле заметок пакета: до 06.12 поезд коммитил запись в пакет, эти
# коммиты остались в истории — по ним поезд отличает свою старую запись от записи смены.
NOTES_COMMIT = "Что нового: запись о выпуске"
SHIFT_RENUMBER = "Что нового: номер записи смены"
SHIFT_APPEND = "Что нового: в запись смены — пункты слитого после неё"
# Все коммиты поезда в файле заметок: первый коммит файла НЕ из них — начало записи смены.
TRAIN_NOTES = (NOTES_COMMIT, SHIFT_RENUMBER, SHIFT_APPEND)
# Файл заметок хода: поезд переписывает его каждым ходом, publish.sh кладёт его в сборку выпуска.
NOTES_OUT = "release-train-notes.md"
# Срок записи модели — на все попытки вместе: поезд не ждёт её дольше, сколько бы раз ни переспросил.
# Живой ответ модели укладывается в 36 с, попытке хватает 120 с.
NOTES_TOTAL_SEC = 300
NOTES_ATTEMPT_SEC = 120
NOTES_ATTEMPTS = 3
# Меньше этого на ответ не хватит: последняя попытка не начинается.
NOTES_MIN_SEC = 60
# На столько дверь сдаётся раньше поезда, чтобы успеть назвать причину и записать вызов.
NOTES_DOOR_SPARE_SEC = 20
# Вид работы другой модели (models.yaml): её спрашивают, когда первая не ответила.
NOTES_SPARE_KIND = "дежурный"
# Слово имени копии короче этого — не имя, а обрывок; с COPY_STEM_MIN букв ловятся и падежи.
COPY_WORD_MIN = 3
COPY_STEM_MIN = 5
ASK_CEILING_CODE = 3  # ask-the-model.py: суточный потолок повода исчерпан
RELEASE_DATA = "harness/config/release.yaml"
# Состояние publish.sh (последняя train.step) → состояние дня §4.2.
STATE_OF = {"выпущен": 2, "нечего везти": 1, "красный выбор": 3, "красное ядро": 4, "не дошли": 5}
# Отказ красными ворот (выбор или ядро): после него повтор не копит и не ждёт очередь.
RED_STATES = train_journal.RED_STATES
# Пропуск повтора: красные прошлого хода прогнаны на новом срезе и ещё красны.
STILL_RED = "пропуск: красные прошлого хода ещё красны"
# Дерево среза для этой проверки. Не release-train-*: те publish.sh под своим замком снимает как сирот.
REDS_TREE = "train-reds-"
REDS_LOG = "release-train-reds.log"
# Стадия этой проверки в журнале поезда. Начало, отметки и конец: сторож (train_stall_text) зовёт
# «ход висит» по молчанию журнала дольше TRAIN_STALL_MIN (20 мин), а «обновление i/3» идёт и дольше.
REDS_STAGE = "красные прошлого хода"
# Стадия publish.sh: поезд ждёт конца идущей пачки (train_await_pack в lib/publish_train.sh).
WAIT_STAGE = "ждёт пачку"
CHECK_PULSE_SEC = 300
# Перепроверка открытых master-red после выпуска. Замок, дерево и журнал свои: она идёт без замка хода,
# и следующий ход снёс бы дерево с общей приставкой. Журнал не release-train*: по росту тех publish()
# судит, жив ли publish.sh.
RECHECK_LOCK = "master-reds.lock"
RECHECK_TREE = "master-reds-"
RECHECK_LOG = "master-reds-recheck.log"
RECHECK_JOURNAL = "release-train-run"
RECHECK_LIMIT_SEC = 600    # на всё: дерево, ворота и гашение
RECHECK_QUENCH_SEC = 60    # из них — на гашение после ворот
RECHECK_MAX = 5
# Не под «release-train:»: ту приставку гасит каждый выпуск, а очередь работ берёт её как «поезд стоит».
RECHECK_ALERT = "train-recheck:failed"
# Отказ чек-листа publish.sh и метки его находок, которые судит одна сборка среза: «замок 6» —
# следы установки в сборке и истории, «замок 6г» — красные прошлого стенда на этой сборке. Тот же
# срез даст ту же находку; прочие метки (заметки модели, согласие, карантин, живое) зависят от
# машины и часов — после них заход повторяется.
CHECKLIST_REASON = "publish.sh: чек-лист"
SLICE_BOUND_LOCKS = frozenset({"замок 6", "замок 6г"})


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
        knobs = owner_word.носитель().ручки
        self.train_at = (knobs.get("RELEASE_TRAIN_AT") or "").strip()
        # Ручки harness.conf, а не паспорт: в install.conf этих ключей нет.
        self.build_dir = str(knobs.get("PUBLIC_BUILD_DIR") or keys.get("PUBLIC_BUILD_DIR") or "")
        self.publish_timeout = int(str(knobs.get("TRAIN_PUBLISH_TIMEOUT_SEC") or DEFAULT_PUBLISH_TIMEOUT_SEC))
        self.publish_hang = int(str(knobs.get("TRAIN_PUBLISH_HANG_SEC") or DEFAULT_PUBLISH_HANG_SEC))
        self.master_gates_lag = int(str(knobs.get("TRAIN_SLICE_MASTER_GATES_LAG") or 0))
        self.runner_kinds = str(knobs.get("RUNNER_KINDS") or keys.get("RUNNER_KINDS") or "")
        self.started = time.monotonic()
        self.turns = server_turn.limit_seconds(knobs) > 0
        self.turn, self.turn_rows = None, 0    # взятый ход второго сервера и строк журнала до него
        self.raised: set[str] = set()     # ключи тревог, поднятых этим ходом
        self.released_after: dict | None = None    # прошлый выпуск, если этот ход выпустил следующий
        self.at = (dt.datetime.fromisoformat(argv[argv.index("--на") + 1]) if "--на" in argv
                   else dt.datetime.now().astimezone())
        conf = _read_yaml(self.project / CONFIG)
        self.window = int(conf.get("окно_срезов") or DEFAULT_WINDOW)
        self.queue_wait_min = int(conf.get("ждёт_очередь_мин") or DEFAULT_QUEUE_WAIT_MIN)
        self.per_turn = int(conf.get("прицепов_на_ход") or DEFAULT_PER_TURN)
        self.red_hold_min = float(conf.get("красное_держит_мин") or DEFAULT_RED_HOLD_MIN)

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


RED_PREFIX = "release-train:red-"
RESTARTED = "перезапуск"   # имя хода по слову владельца, с него начинается весть


def red_key(name: str) -> str:
    """Ключ проверки, а не её шарда «имя i/N»: карантин назван проверкой, и шард свою тревогу не нашёл бы."""
    return RED_PREFIX + hashlib.sha1(re.sub(r" \d+/\d+$", "", name).encode("utf-8")).hexdigest()[:12]


def quarantined_gates(ctx: Context) -> set[str] | None:
    """Гейты под карантином; None — файл не разобрался, и кого он прикрывает, не видно."""
    path = ctx.project / QUARANTINE
    if not path.is_file():
        return set()
    data = _read_yaml(path)
    return {str(entry.get("гейт")) for entry in data["карантин"] or []} if "карантин" in data else None


def card(ctx: Context, key: str, title: str, text: str) -> None:
    """Карточка по alert-task.py. Ключ тревоги — латиница (patterns.КЛЮЧ_ТРЕВОГИ), русское имя
    проверки — в заголовке и тексте. Отсоединённо и без ожидания: 16.12 ход 40 мин стоял на
    alert-task.py, ждавшем замок очереди ~99 тревог, и cron-заходы писали «ход поезда уже идёт»."""
    ctx.raised.add(key)
    tool = [sys.executable, str(ctx.project / "scripts" / "alert-task.py")]
    subprocess.Popen([*tool, "--key", key, "--title", title, "--text", text], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def settle_alerts(ctx: Context, prefix: str, step: dict) -> None:
    """Гасит тревоги поезда под `prefix`: снять их некому, кроме поезда, а имя красной проверки в ключе —
    sha1. Не гаснут поднятые этим же ходом и красные под карантином: карантин пускает выпуск, но проверку
    не чинит. Карантин — весь файл, а не прогнанные этим ходом: 23.12 выбор «пайплайн-историю» не взял,
    и выпуск погасил её тревогу. Отложенные намерения писатель гасит тоже: 22.12 тревога, отложенная под
    занятым локом карты, родилась карточкой уже после починки. Зов не ждём, как и в card()."""
    listed = quarantined_gates(ctx)
    if listed is None:
        print(f"{QUARANTINE} не разобран: тревоги поезда не гашу")
        return
    judged = set(train_journal.split_names(step.get("в_карантине_имена")))
    quarantined = {red_key(name) for name in listed | judged}
    still_red = sorted(key for key in ctx.raised | quarantined if key.startswith(prefix))
    subprocess.Popen([sys.executable, str(ctx.project / "scripts" / "alert-task.py"), "--settle", prefix,
                      "--red", *still_red], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def previous_release(ctx: Context) -> dict | None:
    """Прошлый выпуск: тег называет release_tags.last_release, пару среза — журнал (train_journal)."""
    return train_journal.previous_release(ctx.journal, ctx.project, ctx.build, ctx.remote, ctx.branch)


@functools.cache
def coded_around(project: Path, since: str, slice_sha: str) -> tuple[set[str], set[str]]:
    """Карточки с кодом (до прошлого выпуска, между ним и этим срезом). Новость — только второе."""
    return (release_draft.coded_cards(project, since),
            release_draft.coded_cards(project, f"{since}..{slice_sha}"))


def by_novelty(ctx: Context, since: str, slice_sha: str, ids: list[str]) -> tuple[list[str], list[str]]:
    """(новые, дополненные) из законченных карточек: код новой впервые уехал этим выпуском, дополненная
    работала и раньше. Закрытая без кода в диапазоне ни там, ни там: у пользователя ничего не изменилось."""
    if not ids:
        return [], []
    before, now = coded_around(ctx.project, since, slice_sha)
    return ([i for i in ids if i in now and i not in before], [i for i in ids if i in now and i in before])


@functools.cache
def closed_later(project: Path, since: str, slice_sha: str) -> tuple[str, ...]:
    """Карточки, закрытые в диапазоне коммитом карты без их метки: код уехал прошлыми выпусками, пока
    карточка была в работе, и ни один из них её не назвал."""
    closed = release_draft.closed_between(tasks_of(project, since), tasks_of(project, slice_sha))
    if not closed:
        return ()
    before, now = coded_around(project, since, slice_sha)
    return tuple(task_id for task_id in closed if task_id in before | now)


def finished_parts(ctx: Context, since: str, slice_sha: str, ids: list[str]) -> list[str]:
    """Готовые части начатых карточек словами для человека; со следом установки или жаргоном — не идут."""
    if not since:
        return []
    parts = release_draft.done_parts(tasks_of(ctx.project, since), tasks_of(ctx.project, slice_sha), ids,
                                     coded_around(ctx.project, since, slice_sha)[1])
    traces = traces_of(ctx) if parts else None
    return [part for part in parts if not (release_notes.жаргон_в(part) or release_notes.поручение_в(part)
                                           or (traces and traces.search(part)))]


def composition(ctx: Context, since: str, slice_sha: str) -> tuple[list[str], list[str]]:
    """(законченные на срезе задачи диапазона, из них не проверенные владельцем) — трейлеры Dev-Map,
    карта среза, закрытые позже своего кода и разбор замка 3."""
    body = git(ctx.project, "log", "--format=%B", f"{since}..{slice_sha}") if since else ""
    tagged = release_draft.task_ids(body)
    ids = release_draft.finished(tagged, tasks_of(ctx.project, slice_sha)) if tagged else []
    ids = sorted({*ids, *closed_later(ctx.project, since, slice_sha)}) if since else []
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


class Traces:
    """Следы установки в тексте: образцы замка 6 и слова имён копий сети в любом порядке, падеже и
    по-русски — замок знает имя только так, как оно стоит в сети."""

    def __init__(self, pattern: re.Pattern | None, copy_words: set[str]) -> None:
        self.pattern, self.copy_words = pattern, set(map(self.sound, copy_words))

    @staticmethod
    def sound(word: str) -> str:
        """Слово латиницей без разницы записей: имя в сети пишут на слух («ю» — u или yu, «й» — y или j)."""
        return re.sub(r"y(?=[ua])", "", transliterate.перевести(word).lower()).replace("j", "y")

    def search(self, text: str) -> re.Match | None:
        found = self.pattern.search(text) if self.pattern else None
        return found or next((word for word in re.finditer(r"[^\W\d_]+", text) if self.names_copy(word.group(0))), None)

    def names_copy(self, word: str) -> bool:
        latin = self.sound(word)
        # Короткое имя сверяется целиком: началом слова оно встретилось бы в обычной речи.
        return any(latin == name or len(name) >= COPY_STEM_MIN and latin.startswith(name) for name in self.copy_words)


def traces_of(ctx: Context) -> Traces:
    """Следы установки, которыми судится и запись модели, и черновик из названий карточек."""
    judge, passport = version._судья_чистоты(), version._паспорт()
    vocabulary = judge.слова_путей_пакета(str(ctx.package))
    words = {word for name in judge.имена_копий_сети(passport, ctx.package)
             for word in re.split(r"[\W_]+", name.lower()) if len(word) >= COPY_WORD_MIN}
    return Traces(judge.шаблон_слов(judge.образцы(passport, ctx.package, ctx.project)), words - vocabulary)


@functools.cache
def tasks_of(project: Path, slice_sha: str) -> dict:
    """Карта и архив СРЕЗА: рабочий файл уже знает то, чего выпуск не везёт. Разбор стоит ~11 с,
    поэтому только по нужде и один раз на срез."""
    return release_draft.tasks_by_id(*(git(project, "show", f"{slice_sha}:{path}")
                                       for path in ("dev-map.yaml", "docs/dev-map-archive.yaml")))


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
    late = release_draft.merged_after(log, since)
    if not late:
        return [], []
    tasks = tasks_of(ctx.project, cut["срез_проекта"])
    fresh, _ = by_novelty(ctx, prev["срез_проекта"], cut["срез_проекта"], release_draft.finished(late, tasks))
    return release_draft.news(fresh, tasks, traces_of(ctx))[:2]


def published_notes(ctx: Context, prev: dict) -> str | None:
    """Файл заметок, опубликованный в сборке на теге прошлого выпуска: полная история выпусков,
    включая записи поезда, которых в пакете нет. Сборки или файла нет — None."""
    if not ctx.build_dir or not (Path(ctx.build_dir) / ".git").exists():
        return None
    return git(Path(ctx.build_dir), "show", f"{prev['тег']}:{NOTES_FILE}") or None


def bare_title(title: str | None) -> str:
    """Заголовок записи без номера выпуска: номер ставит выпуск, и перенумерованная запись смены
    остаётся той же записью."""
    return re.sub(r"Выпуск [0-9]+(?:\.[0-9]+)+", "Выпуск", title or "")


def shift_entry_on_top(ctx: Context, cut: dict, text: str, released_text: str) -> bool:
    """Верхняя запись пакета — запись смены: ещё не выходила и не написана поездом."""
    if release_draft.top_title(text) is None:
        return False
    released = {bare_title(title) for title, _ in release_notes.записи(released_text)}
    number = entry_number(top_entry(text))
    covered = number is not None and number <= (history_top(ctx.project) or ())
    return (bare_title(release_draft.top_title(text)) not in released and not covered
            and not own_top(ctx, cut["срез_пакета"]))


def top_entry(text: str) -> str:
    start = text.find("\n## ") + 1
    end = text.find("\n## ", start) + 1
    return text[start:end or len(text)].rstrip("\n") + "\n"


def new_top(ctx: Context, prev: dict, cut: dict, text: str, shifted: bool) -> tuple[str, str]:
    """(новая верхняя запись, отказ). Запись смены — её текст под номером поезда и с пунктами
    слитого после неё; иначе запись по составу выпуска. Законченного с кодом этого выпуска нет — модель
    не зовётся: по заголовкам правок она объявила бы незаконченное."""
    number = next_version(ctx, prev)
    if shifted:
        new = release_draft.renumber_top(text, number)
        if release_draft.top_number(new) != number:
            return "", f"верхняя запись {NOTES_FILE} без «Выпуск X.Y.Z» в заголовке: номер {number} не поставить"
        return top_entry(release_draft.append_top(new, *shift_unlisted(ctx, prev, cut))), ""
    ids, _ = composition(ctx, prev["срез_проекта"], cut["срез_проекта"])
    tasks = tasks_of(ctx.project, cut["срез_проекта"])
    parts = finished_parts(ctx, prev["срез_проекта"], cut["срез_проекта"], ids)
    fresh, grown = by_novelty(ctx, prev["срез_проекта"], cut["срез_проекта"], ids)
    written, why = written_by_model(ctx, number, model_question(ctx, prev, cut, fresh, grown, tasks, parts)) \
        if fresh or grown or parts else ("", "законченных задач с кодом этого выпуска нет")
    record(ctx, "train.notes", {"путь": "модель" if written else "черновик", "причина": why},
           "ok" if written else "refused")
    if written:
        return written, ""
    fixed, added, service = release_draft.news(fresh, tasks, traces_of(ctx))
    return release_draft.entry(ctx.at.date().isoformat(), number, fixed, [*added, *release_draft.parts_for_reader(parts)],
                               service + len(grown)), ""


def model_question(ctx: Context, prev: dict, cut: dict, fresh: list[str], grown: list[str], tasks: dict,
                   parts: list[str]) -> str:
    """Что вошло в выпуск: заголовки коммитов пакета, summary новых карточек и готовых частей, новые файлы
    пакета. У дополненной карточки summary рассказывает о вышедшем раньше: модели идут лишь правки диапазона."""
    span = f"{prev['срез_пакета']}..{cut['срез_пакета']}"
    titles = "\n".join(subject for subject in git(ctx.package, "log", "--no-merges", "--format=%s", span).splitlines()
                       if not release_draft.SERVICE_SUBJECT.match(subject))
    summaries = "\n".join(f"- {text}" for text in [
        *(tasks[i].get("summary") or tasks[i]["title"] for i in fresh if i in tasks), *parts])
    project_span = f"{prev['срез_проекта']}..{cut['срез_проекта']}"
    changes = "\n".join(f"- {subject}" for i in grown
                        for subject in release_draft.range_subjects(ctx.project, project_span, i))
    added = git(ctx.package, "-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=A", span)
    return ("Напиши запись «Что нового» для пользователей выпуска. Язык — обычные слова человека, "
            "который пользуется системой: без цитат, без id карточек, без жаргона разработки. "
            "Каждый пункт — одна понятная фраза о том, что изменилось для пользователя. "
            "Новость — только то, что есть в списках «Что закончено» и «Правки в том, что работало и раньше»: "
            "заголовки правок и новые файлы лишь поясняют их, правку вне списков не называй — та работа ещё не "
            "закончена. О том, что работало и раньше, не пиши, что оно появилось или чего в нём ещё нет: скажи "
            "только, что стало лучше для пользователя; пробы, бумаги и ревью пропусти. "
            "Не переноси в запись слова карточек в кавычках. "
            "Не поручай человеку ничего проверять или делать руками (проверить файл, добавить "
            "параметр, запустить команду): это делает система — пиши, что она делает сама. "
            "Поле «при_обновлении» — раздел «Что изменилось для вас»: что после обновления станет для человека "
            "иначе в привычной работе и чего оно от него потребует; называй это фактом, а не приказом. Ответь "
            "по нему явно, просмотрев все пункты обоих списков: есть хоть одно такое — назови каждое; "
            "нет ни одного — верни пустой список [], и в записи будет «Ничего делать не нужно.». "
            "Не уверен — назови пункт, а не пустой список. Пропускать поле нельзя.\n\n"
            f"Заголовки правок пакета:\n{titles}\n\nЧто закончено (карточки):\n{summaries or 'нового нет'}\n\n"
            f"Правки в том, что работало и раньше:\n{changes or 'нет'}\n\n"
            f"Новые файлы пакета:\n{added}\n")


def written_by_model(ctx: Context, number: str, text: str) -> tuple[str, str]:
    """(запись, причина последнего отказа). Отвергнутый судом ответ модель переписывает, зная причину;
    не ответившую модель сменяет другая. Все попытки — в одном сроке."""
    deadline = time.monotonic() + NOTES_TOTAL_SEC
    fix, kind, why, traces = "", [], "", traces_of(ctx)
    for _ in range(NOTES_ATTEMPTS):
        left = min(NOTES_ATTEMPT_SEC, int(deadline - time.monotonic()))
        if left < NOTES_MIN_SEC:
            break
        answer, why, code = ask_for_notes(ctx, text + fix, kind, left)
        if code == ASK_CEILING_CODE:
            break
        if answer is None:
            kind = ["--вид", NOTES_SPARE_KIND]
            continue
        entry = release_draft.written_entry(ctx.at.date().isoformat(), number, answer)
        why = release_draft.written_refusal(entry, number, traces, text)
        if not why:
            return entry, ""
        fix = (f"\nПрошлый ответ не принят, причина: {why}. Напиши запись заново целиком, без этой ошибки; "
               "названное в причине слово или фразу не употребляй, скажи о том же иначе.\n")
    return "", why


def ask_for_notes(ctx: Context, text: str, kind: list[str], limit: int) -> tuple[dict | None, str, int]:
    """(ответ, причина отказа, код двери) одного вопроса модели; ответа нет — None."""
    question = ctx.log / "notes-question.txt"
    question.write_text(text, encoding="utf-8")
    try:
        done = subprocess.run([sys.executable, str(ctx.project / "scripts" / "ask-the-model.py"),
                               "--повод", "запись-что-нового", "--вопрос-файл", str(question),
                               "--таймаут", str(limit - NOTES_DOOR_SPARE_SEC), *kind],
                              capture_output=True, text=True, timeout=limit)
    except subprocess.TimeoutExpired:
        return None, f"модель не ответила за {limit} с", 0
    if done.returncode:
        return None, (done.stderr.strip().splitlines() or [f"код {done.returncode}"])[-1], done.returncode
    try:
        return json.loads(done.stdout), "", 0
    except ValueError:
        return None, "ответ модели не разобрался", 0


def entry_number(chunk: str) -> tuple[int, ...] | None:
    found = ENTRY_NUMBER.match(chunk)
    return tuple(int(part) for part in found.group(1).split(".")) if found else None


def history_top(project: Path) -> tuple[int, ...] | None:
    """Наибольший номер выпуска в файле истории: выпуски до него история уже описала. Файла нет — None."""
    history = project / NOTES_HISTORY
    if not history.is_file():
        return None
    return max((n for n in map(entry_number, re.split(r"(?m)^(?=## )", history.read_text(encoding="utf-8"))) if n),
               default=None)


def apply_history(base: str, history: str) -> str:
    """База, где записи с номером не выше наибольшего в истории и записи без номера заменены записями
    истории; записи новее остаются выше них, шапка базы цела. Истории нет — база как есть."""
    rewritten = [c for c in re.split(r"(?m)^(?=## )", history) if c.startswith("## ")]
    top = max((n for n in map(entry_number, rewritten) if n), default=None)
    if top is None:
        return base
    head, *chunks = re.split(r"(?m)^(?=## )", base)
    newer = [c for c in chunks if (n := entry_number(c)) and n > top]
    return "".join(c.rstrip("\n") + "\n\n" for c in [head, *newer, *rewritten] if c.strip()).rstrip("\n") + "\n"


def train_notes(ctx: Context, prev: dict, cut: dict) -> tuple[str | None, str]:
    """(текст файла заметок выпуска, отказ). Пакета поезд не трогает: база — опубликованный файл
    прошлого выпуска (его нет — файл пакета на срезе), сверху новая запись. None — у среза пакета
    файла заметок нет, поезд его не заводит."""
    text = notes_at(ctx, cut["срез_пакета"])
    if text is None:
        return None, ""
    published = published_notes(ctx, prev)
    released_text = published if published is not None else notes_at(ctx, prev["срез_пакета"]) or ""
    shifted = shift_entry_on_top(ctx, cut, text, released_text)
    entry, why = new_top(ctx, prev, cut, text, shifted)
    if why:
        return None, why
    if published is not None:
        base = published
    elif shifted:
        base = release_draft.drop_top(text)
    else:
        base = text if release_draft.needs_draft(text, released_text) else release_draft.drop_top(text)
    history = ctx.project / NOTES_HISTORY
    if history.is_file():
        base = apply_history(base, history.read_text(encoding="utf-8"))
    new = release_draft.insert_top(base, entry)
    released = {title for title, _ in release_notes.записи(released_text)}
    if refusals := release_notes.отказы(new, released):
        return None, "запись «Что нового» не прошла замок 6в: " + "; ".join(refusals)
    return new, ""


def composition_text(ids: list[str], unverified: list[str]) -> str:
    """Сухой прогон для разработчика: номера карточек нужны ему, владельцу состав называет announce."""
    more = f" и ещё {len(unverified) - SHOWN_IDS}" if len(unverified) > SHOWN_IDS else ""
    tail = f": {', '.join(unverified[:SHOWN_IDS])}{more}" if unverified else ""
    return f"{len(ids)} задач, не проверено тобой {len(unverified)}{tail}"


def release_news(ctx: Context, slice_sha: str, notes: str | None, ids: list[str], unverified: list[str], room: int) -> str:
    """Хвост вести о выпуске, не длиннее room знаков: число законченных задач и «Ждут твоей проверки» — названиями, а не
    номерами карточек (владельцу номер ничего не говорит) — идёт целиком, потому что непроверенное
    нельзя терять (И-4); «Что нового» урезается пунктами до остатка с припиской «и ещё K»."""
    waiting = f"\n\nЗакончено задач: {len(ids)}." if ids else ""
    waiting += (f"\n\nЖдут твоей проверки: "
                f"{release_draft.waiting(unverified, tasks_of(ctx.project, slice_sha), SHOWN_IDS)}.") if unverified else ""
    entries = release_notes.записи(notes or "")
    points = [(name, point) for name, items in (entries[0][1] if entries else {}).items() for point in items]
    for kept in range(len(points), 0, -1):
        news = news_text(points[:kept], len(points) - kept)
        if len(news) + len(waiting) <= room:
            return news + waiting
    return waiting


def news_text(points: list[tuple[str, str]], hidden: int) -> str:
    """«Что нового»: по строке на раздел, пункты через «; »; hidden — сколько пунктов не вошло."""
    by_section: dict[str, list[str]] = {}
    for name, point in points:
        by_section.setdefault(name, []).append(point)
    lines = [f"{name}: {'; '.join(items)}" for name, items in by_section.items()]
    return "\n\nЧто нового:\n" + "\n".join(lines) + (f" и ещё {hidden}" if hidden else "")


def announce(ctx: Context, tag: str, slice_sha: str, notes: str | None, ids: list[str], unverified: list[str]) -> None:
    """Единственная весть владельцу о выпуске: что вышло, сколько задач закончено и что ждёт его проверки. Повтор, срез и красные —
    в журнале хода. Длиннее предела сторож канала не пропускает: «Что нового» подгоняется под остаток."""
    lead = f"Выпуск {tag} вышел."
    news = release_news(ctx, slice_sha, notes, ids, unverified, CHANNEL_LIMIT - len(lead))
    say(ctx, f"Выпуск {tag} вышел.{news}")


def released_notes(ctx: Context, step: dict, ridden: str | None) -> str | None:
    """Запись вышедшего выпуска — из его тега: пока шли ворота, файл заметок могли исправить. Сборки или
    файла на теге нет — запись, с которой ход уехал."""
    return published_notes(ctx, step) or ridden


def session_pids(sid: int) -> list[int]:
    """Живые процессы сеанса sid по /proc; зомби не в счёт — их прибирает родитель."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields = (entry / "stat").read_text().rpartition(")")[2].split()
        except OSError:
            continue
        if int(fields[3]) == sid and fields[0] != "Z":
            found.append(int(entry.name))
    return found


def signal_session(sid: int, sig: int) -> None:
    for pid in session_pids(sid):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass


def kill_session(proc: subprocess.Popen) -> None:
    """SIGTERM всему сеансу publish.sh, до KILL_GRACE_SEC ждём его конца, потом SIGKILL. Сеанс, а
    не группа: GNU timeout (ворота в judge-slice.sh) уводит себя в свою группу, оставаясь в сеансе,
    и killpg его не задел бы. subprocess.run(timeout=) убил бы только bash — дети остались бы
    сиротами с замками в руках. Ушедший в свой сеанс (setsid) недосягаем — его предел свой."""
    sid = proc.pid
    signal_session(sid, signal.SIGTERM)
    deadline = time.monotonic() + KILL_GRACE_SEC
    while time.monotonic() < deadline:
        proc.poll()
        if not session_pids(sid):
            break
        time.sleep(0.2)
    signal_session(sid, signal.SIGKILL)
    proc.wait()


def build_git(ctx: Context, *args: str) -> str:
    """Ответ git сборки или пусто. Свой предел: предел publish.sh часто срабатывает оттого, что
    висит удалённый, и ls-remote к нему висел бы так же, держа замок дня."""
    try:
        done = subprocess.run(["git", "-C", ctx.build_dir, *args], capture_output=True, text=True,
                              timeout=REMOTE_QUERY_SEC, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def remote_release_tag(ctx: Context, package_sha: str, prev_tag: str) -> str:
    """Тег выпуска ЭТОГО среза на удалённом (ls-remote), иначе пусто. Номер — из VERSION сборки;
    тег у удалённого обязан стоять на HEAD сборки, а HEAD — быть коммитом среза: publish.sh пишет
    в него «пакет <короткий sha среза>». Без этой сверки ход, снятый до сборки, назвал бы своим
    выпуском тег, поставленный мимо поезда."""
    number = build_git(ctx, "show", "HEAD:VERSION")
    head = build_git(ctx, "rev-parse", "HEAD")
    short = re.search(r"пакет ([0-9a-f]{7,40})\s*$", build_git(ctx, "log", "-1", "--format=%s", "HEAD"))
    if not (number and head and package_sha and short and package_sha.startswith(short.group(1))):
        return ""
    tag = f"v{number}"
    listed = build_git(ctx, "ls-remote", ctx.remote, f"refs/tags/{tag}^{{}}")
    return tag if listed.split("\t")[0] == head and tag != prev_tag else ""


def after_timeout(ctx: Context, package_sha: str, prev_tag: str) -> dict:
    """publish.sh снят по пределу: ни ветку, ни тег ход сам не отправляет (повтор — обычным путём
    publish.sh следующим ходом). Что есть — решает удалённый."""
    tag = remote_release_tag(ctx, package_sha, prev_tag)
    if tag:
        cut = journal_cut(ctx, {"срез_проекта": None, "срез_пакета": package_sha})
        return {"состояние": "выпущен", "тег": tag, **cut}
    return {"состояние": "предел", "срез_пакета": package_sha}


def take_turn(ctx: Context) -> None:
    """Второй сервер — поезду: новая пачка в ворота не входит, вошедшая доводится или уступает."""
    if ctx.turns and ctx.turn is None:
        ctx.turn_rows = len(train_journal.rows(ctx.journal))
        ctx.turn = server_turn.take(ctx.log, server_turn.TRAIN)


def end_turn(ctx: Context) -> None:
    if ctx.turn is None:
        return
    held = server_turn.held_seconds(ctx.log, server_turn.TRAIN)
    ctx.turn.close()
    ctx.turn = None
    stages = stage_seconds(train_journal.rows(ctx.journal)[ctx.turn_rows:])["конец"]
    record(ctx, "train.turn", {"ход_с": round(held), "ждал_с": sum(sec or 0 for name, sec in stages if name == WAIT_STAGE)})


def follow_turn(ctx: Context, before: int) -> None:
    """Ход второго сервера — по стадиям publish.sh: чек-лист кончился — поезду, зелёные ворота кончились — пачке.
    Красные ход не отдают: тем же заходом едет прошлый зелёный срез."""
    stages = [(row["data"].get("стадия"), row["data"].get("фаза"), row["data"].get("код"))
              for row in train_journal.rows(ctx.journal)[before:] if row.get("event") == "train.stage"]
    if ("ворота", "конец", 0) in stages:
        end_turn(ctx)
    elif (WAIT_STAGE, "начало", None) in stages:
        take_turn(ctx)


def publish_progress(ctx: Context, files: tuple) -> int:
    """Мера хода publish.sh: байты его вывода и журналов поезда. Не растёт — publish.sh молчит."""
    return (sum(os.fstat(f.fileno()).st_size for f in files)
            + sum(path.stat().st_size for path in ctx.log.glob("release-train*") if path.is_file()))


def wait_unless_hung(ctx: Context, proc: subprocess.Popen, files: tuple, on_progress=lambda: None) -> bool:
    """Ждать publish.sh до конца, как бы долго он ни шёл; True — завис и снят (kill_session)."""
    seen, still = publish_progress(ctx, files), time.monotonic()
    while True:
        try:
            proc.wait(timeout=HANG_POLL_SEC)
            return False
        except subprocess.TimeoutExpired:
            pass
        now = publish_progress(ctx, files)
        if now != seen:
            seen, still = now, time.monotonic()
            on_progress()
        elif time.monotonic() - still > ctx.publish_hang:
            kill_session(proc)
            return True


def stage_seconds(rows: list) -> dict:
    """Стадии хода из train.stage: {"конец": [(стадия, секунды)…], "открыта": стадия без конца или ""}."""
    ended, opened = [], []
    for row in rows:
        data = row["data"]
        if row.get("event") != "train.stage":
            continue
        if data.get("фаза") == "начало":
            opened.append(data.get("стадия"))
        elif data.get("фаза") == "конец":
            ended.append((data.get("стадия"), data.get("секунды")))
            if data.get("стадия") in opened:
                opened.remove(data.get("стадия"))
    return {"конец": ended, "открыта": opened[-1] if opened else ""}


def warn_publish_overrun(ctx: Context, wall: float, stages: dict) -> None:
    """publish.sh шёл дольше срока: строка train.overrun в журнал поезда, карточка и весть с разбивкой
    по стадиям — вместе с отказом хода, если он будет."""
    split = "; ".join(f"{name} {sec} с" for name, sec in stages["конец"]) or "стадий в журнале нет"
    open_part = f"; не кончилась: {stages['открыта']}" if stages["открыта"] else ""
    text = (f"Поезд: publish.sh шёл {round(wall)} с при сроке {ctx.publish_timeout} с "
            f"(TRAIN_PUBLISH_TIMEOUT_SEC) — по стадиям: {split}{open_part}")
    record(ctx, "train.overrun", {"секунды": round(wall), "срок": ctx.publish_timeout,
                                  "стадии": dict(stages["конец"]), "открыта": stages["открыта"], OVERRUN_NEWS: text})
    card(ctx, "release-train:publish-overrun", "publish.sh шёл дольше срока", text + ". Уровень: разбор времени.")


def publish(ctx: Context, package_sha: str = "", notes: str | None = None,
            prev_tag: str = "") -> tuple[dict, str]:
    """Зов publish.sh --поезд. Вердикт — последняя train.step после зова, а не вывод. Текст заметок
    выпуска (None — у среза файла заметок нет) едет файлом в доводе. Свой сеанс процессов и предел
    TRAIN_PUBLISH_TIMEOUT_SEC: по пределу сеанс снимается, вердикт — по удалённому."""
    before = len(train_journal.rows(ctx.journal))
    args = [package_sha] if package_sha else []
    if notes is not None:
        out = ctx.log / NOTES_OUT
        out.write_text(notes.rstrip("\n") + "\n", encoding="utf-8")
        args += ["--заметки-поезда", str(out)]
    # Вывод — в файлы, не в трубу: ушедший в свой сеанс потомок держал бы трубу, а файл читается сразу.
    # Находки publish.sh режет по байтам: оборванная буква не должна ронять ход до записи дня и вести.
    text = {"mode": "w+", "encoding": "utf-8", "errors": "replace"}
    with tempfile.TemporaryFile(**text) as out, tempfile.TemporaryFile(**text) as err:
        proc = subprocess.Popen(["bash", str(ctx.project / "scripts" / "publish.sh"), "--поезд", *args],
                                stdout=out, stderr=err, text=True, start_new_session=True)
        started = time.monotonic()
        hung = wait_unless_hung(ctx, proc, (out, err), lambda: follow_turn(ctx, before))
        wall = time.monotonic() - started
        out.seek(0)
        err.seek(0)
        output = out.read() + err.read()
    print(output, end="" if output.endswith("\n") else "\n")
    stages = stage_seconds(train_journal.rows(ctx.journal)[before:])
    if wall > ctx.publish_timeout:
        warn_publish_overrun(ctx, wall, stages)
    if hung:
        output += (f"поезд: publish.sh завис на стадии «{stages['открыта'] or 'до первой стадии'}» — нет вывода "
                   f"и роста журналов поезда {ctx.publish_hang} с (предел зависания TRAIN_PUBLISH_HANG_SEC)\n")
        return after_timeout(ctx, package_sha, prev_tag), output
    warn_typical_overrun(ctx, output)
    steps = [r["data"] for r in train_journal.rows(ctx.journal)[before:] if r.get("event") == "train.step"]
    return (steps[-1] if steps else {"состояние": "отказ"}), output


def heads(ctx: Context) -> dict:
    """Срез на момент захода: его везёт ход, по нему судится, сменилось ли что-то с отказа."""
    return (train_journal.cut_slice(ctx.journal, ctx.project, ctx.package)
            or {"срез_проекта": "", "срез_пакета": ""})


def labeled_project(ctx: Context, package_sha: str) -> str:
    """Коммит проекта, из которого очередь слияния сделала этот коммит пакета, или ""."""
    return train_journal.labeled_project(ctx.project, ctx.package, package_sha)


def master_gates_cut(ctx: Context, prev: dict | None, window: list[str]) -> dict | None:
    """Пара последней годной зелёной строки постоянного прогона о прицепе окна, или None.

    Срез по метке N-го прицепа почти никогда не совпадает с парой, которую судил демон, — тень моста
    тогда всегда «неприменим». Ключ TRAIN_SLICE_MASTER_GATES_LAG — предел отставания строки от
    master, 0 — выкл; ворота хода судят срез всё равно."""
    if ctx.master_gates_lag <= 0 or prev is None:
        return None
    row = train_journal.master_gates_cut(ctx.log / train_journal.MASTER_GATES_JOURNAL, ctx.project, ctx.package,
                                         ctx.project / CONFIG, prev["срез_проекта"], train_journal.judge_id(HERE),
                                         ctx.master_gates_lag, set(window))
    return {"срез_проекта": row["sha_проекта"], "срез_пакета": row["sha_пакета"], "ts": row.get("ts")} if row else None


def shipped(ctx: Context, prev: dict, package_sha: str) -> bool:
    """Коммит пакета уже уехал: метка очереди называет коммит проекта из выпущенного среза. Выпуск
    берёт проект master (red_fixed), а пакет — со среза хода: 21.12 v0.23.3 выпустил проект
    6f109ec, а его коммит пакета остался прицепом, и два хода звали publish.sh на выпущенном."""
    project_sha = labeled_project(ctx, package_sha)
    return bool(project_sha) and train_journal.is_ancestor(ctx.project, project_sha, prev["срез_проекта"])


def carried(ctx: Context, prev: dict | None, bounded: bool) -> tuple[dict, dict]:
    """(срез хода, строка train.cut). Прицеп — коммит пакета после выпущенного среза пакета, ещё не
    уехавший с выпущенным проектом (shipped): его везёт publish.sh. Окно хода — первые per_turn прицепов (повтор после красных — все). Пара — та,
    что судил постоянный прогон (master_gates_cut), иначе: пакет — последний прицеп окна, проект — из записанной пары
    этого пакета (journal_cut), без неё — по последней метке очереди (её очередь ставит под своим замком) на коммитах окна,
    и дальше по слияниям очереди без файлов пакета (project_only_tip); прицепом они не считаются. После
    красного отказа проект берётся и мимо метки (red_fix_pair). Меток нет —
    HEAD без пары: master и HEAD пакета читаются без замка очереди и не согласованы, срез проекта
    publish.sh снимает под замком; train.cut называет это «без_метки»."""
    head = heads(ctx)
    since = prev["срез_пакета"] if prev else ""
    after = git(ctx.package, "rev-list", "--reverse", f"{since}..{head['срез_пакета']}").split() if since else []
    cars = [sha for sha in after if not shipped(ctx, prev, sha)]
    window = cars[:ctx.per_turn] if bounded else cars
    cut = {"прицепов": len(cars), "уехало": len(after) - len(cars), "без_метки": False}
    if found := master_gates_cut(ctx, prev, window):
        pair = {"срез_проекта": found["срез_проекта"], "срез_пакета": found["срез_пакета"]}
        return pair, {**cut, **pair, "строка_постоянного_прогона": found["ts"]}
    for package_sha in reversed(window):
        if project_sha := labeled_project(ctx, package_sha):
            pair = journal_cut(ctx, {"срез_проекта": project_sha, "срез_пакета": window[-1]})
            tip = train_journal.project_only_tip(ctx.log / "merge-queue" / "итоги", ctx.project, ctx.package,
                                                 pair["срез_проекта"], window[-1])
            pair = {**pair, "срез_проекта": tip}
            if not bounded:
                pair = red_fix_pair(ctx, prev, pair)
            return pair, {**cut, **pair}
    return head, {**cut, **head, "без_метки": True}


def red_fix_pair(ctx: Context, prev: dict, pair: dict) -> dict:
    """Пара после красного отказа: проект — master, если сдвиг от среза отказа задел красную, иначе сам
    срез отказа (проверенный дважды не проверяется); оба — только новее метки и согласованными с пакетом.

    26.12 починка легла прямым коммитом в проект и пакет без метки: срез брал проект без неё, а пакет с
    ней, и поезд час ждал чужого слияния. Прямой коммит ворот очереди не проходил — его судят красные
    прошлого хода и все ворота этого."""
    last, master = last_refusal(ctx), git(ctx.project, "rev-parse", "--verify", "-q", "master")
    reds, old = set(red_names(last)), last.get("срез_проекта")
    if not (reds and old and last.get("решение") == "не поехал" and last.get("состояние") in RED_STATES):
        return pair
    for sha in dict.fromkeys((master, old)):
        fits = (sha != pair["срез_проекта"] and train_journal.is_ancestor(ctx.project, pair["срез_проекта"], sha)
                and train_journal.coherent(ctx.project, ctx.package, prev, {**pair, "срез_проекта": sha}))
        if fits and (sha == old or train_journal.reds_touched(ctx.project, old, sha, reds)):
            return {**pair, "срез_проекта": sha}
    return pair


def overload(ctx: Context, lag: int) -> tuple[bool, bool]:
    """(перегруз, тревога). Перегруз начинается выше 3N и держится, пока отставание не станет ≤ N;
    тревога — только на входе в него."""
    cuts = own_rows(ctx, "train.cut")
    was = bool(cuts and cuts[-1]["data"].get("перегруз"))
    over = lag > 3 * ctx.per_turn or (was and lag > ctx.per_turn)
    return over, over and not was


def fix_waits_package(ctx: Context, prev: dict | None, last: dict, now: dict) -> dict:
    """Поля пропуска, если красную задел коммит master, который срез не взял из-за пакета: какие файлы
    в нём другие или не лежат. Без них пропуск не говорит, что починке не хватает половины."""
    reds, master = set(red_names(last)), git(ctx.project, "rev-parse", "--verify", "-q", "master")
    if not (prev and reds and last.get("срез_проекта") and last.get("состояние") in RED_STATES
            and master and master != now["срез_проекта"]):
        return {}
    apart = train_journal.unmatched(ctx.project, ctx.package, prev, {**now, "срез_проекта": master})
    if not apart or not train_journal.reds_touched(ctx.project, last["срез_проекта"], master, reds):
        return {}
    why = f"master {master[:9]} задел красную, но пакет с ним расходится"
    print(f"{why}: {', '.join(apart)}")
    return {"починка_ждёт": why, "пакет_расходится": apart[:10]}


def last_refusal(ctx: Context) -> dict:
    """Последний ход, чьи красные стоят на срезе их последней проверки (STILL_RED): тот же срез
    второй раз не проверяется, сдвиг судится от него. «Конец» и «на» — тоже последней проверки: от
    первого считается красное_держит_мин, от второго судится правка harness.conf."""
    last: dict = {}
    for row in train_journal.rows(ctx.journal):
        if row.get("src") != SRC:
            continue
        data = row["data"]
        if row.get("event") == "train.day":
            last = data
        elif row.get("event") == "train.skip" and data.get("причина") == STILL_RED:
            last = {**last, **{key: data.get(key) for key in ("на", "конец", "срез_проекта", "срез_пакета", "красные")}}
    return last


def same_slice(last: dict, now: dict) -> bool:
    """Прошлый ход не поехал на том же срезе красными его ворот: тот же срез дал бы тот же отказ.
    Отказ не от среза (замок, чек-лист, очередь) держал срез 20 ч — после него заход; чек-лист
    только находками сборки (SLICE_BOUND_LOCKS) — от среза. «Стоп» — слово владельца: держит срез
    до новой правки, иначе каждый заход слал бы «отменён»."""
    reds = set(red_names(last))
    held = (last.get("состояние") in RED_STATES or last.get("причина") == STOP_REASON
            or ((last.get("причина") or "").startswith(CHECKLIST_REASON) and bool(reds) and reds <= SLICE_BOUND_LOCKS))
    return held and last.get("решение") == "не поехал" and (
        (last.get("срез_проекта"), last.get("срез_пакета")) == (now["срез_проекта"], now["срез_пакета"]))


def reds_untouched(ctx: Context, last: dict, now: dict) -> bool:
    """Прошлый ход не поехал красными, а сдвиг его срез..новый срез проекта не задел ни одной из них
    (выбор select-checks.py): новый срез дал бы тот же отказ. 17.12 три таких повтора по 20–30 мин
    кончились «прошлого зелёного среза нет». Нет красных, пары или ответа выбора — судить нечем, идём;
    нераскрытый файл сдвига задевает любую (train_journal.reds_touched)."""
    reds = set(red_names(last))
    old, new = last.get("срез_проекта"), now.get("срез_проекта")
    if not (reds and old and new and last.get("решение") == "не поехал" and last.get("состояние") in RED_STATES):
        return False
    if old == new and last.get("срез_пакета") != now.get("срез_пакета"):
        return False  # сдвинут только пакет: выбор по сдвигу проекта пуст и о починке в пакете молчит
    return train_journal.reds_touched(ctx.project, old, new, reds) is False


def red_hold_over(ctx: Context, last: dict) -> bool:
    """Последний суд красных старше красное_держит_мин — пора перегнать их (still_red), хотя сдвиг их
    будто не задел: выбор мог не связать починку с красной. «Стоп» и замки чек-листа — не красные
    ворот, предел их не снимает."""
    ended = last.get("конец") or last.get("на")
    return (last.get("состояние") in RED_STATES and bool(ended)
            and ctx.at - dt.datetime.fromisoformat(ended) >= dt.timedelta(minutes=ctx.red_hold_min))


def slice_tree(ctx: Context, sha: str, prefix: str) -> Path | None:
    """Дерево проекта на sha для проверки красных; оставшееся от убитой снимается: под замком
    вызывающего другого живого с этой приставкой нет."""
    where = ctx.project / ".claude" / "worktrees"
    where.mkdir(parents=True, exist_ok=True)
    for stale in where.glob(prefix + "*"):
        git(ctx.project, "worktree", "remove", "--force", str(stale))
    tree = Path(tempfile.mkdtemp(prefix=prefix, dir=where))
    added = subprocess.run(["git", "-C", str(ctx.project), "worktree", "add", "-q", "--detach", str(tree), sha],
                           capture_output=True, text=True)
    if added.returncode == 0:
        return tree
    print(f"дерево для проверки красных не собрано: {added.stderr.strip()[-300:]}")
    # Упав на выкладке файлов, git каталог снимает сам, упав раньше — оставляет.
    shutil.rmtree(tree, ignore_errors=True)
    return None


@contextlib.contextmanager
def sigterm_unwinds():
    """SIGTERM внутри — выход с кодом 143 через finally: по умолчанию он убил бы один поезд, а ворота в
    своём сеансе остались бы сиротой. Второй SIGTERM уборку не обрывает."""
    def leave(signum: int, _frame) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        sys.exit(128 + signum)

    before = signal.signal(signal.SIGTERM, leave)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def wait_marked(ctx: Context, proc: subprocess.Popen, limit: float, stage: str) -> int | None:
    """Код proc или None — вышел limit, с; раз в CHECK_PULSE_SEC отметка стадии в журнал поезда. Без stage
    отметок нет: перепроверка идёт рядом с чужим ходом, и её отметки прятали бы его зависание."""
    deadline = time.monotonic() + limit
    while (left := deadline - time.monotonic()) > 0:
        try:
            return proc.wait(timeout=min(left, CHECK_PULSE_SEC))
        except subprocess.TimeoutExpired:
            if stage:
                record(ctx, "train.stage", {"стадия": stage, "фаза": "идёт"})
    return None


def judge_names(ctx: Context, prev: dict, now: dict, names: list[str], limit: float, *, tree_prefix: str = REDS_TREE,
                log_name: str = REDS_LOG, stage: str = REDS_STAGE, extra: dict | None = None) -> tuple[int | None, Path]:
    """(код судьи среза judge-slice.sh по названным проверкам, его журнал); None — не прогнаны: нет судьи
    или дерева, вышел предел (выкладка дерева — в нём же). Окружение, runner и вид пакета — те же, что у
    ворот хода."""
    deadline = time.monotonic() + limit
    log, judge = ctx.log / log_name, ctx.project / "scripts" / "judge-slice.sh"
    log.write_text("", encoding="utf-8")
    tree = slice_tree(ctx, now["срез_проекта"], tree_prefix) if judge.is_file() else None
    if tree is None:
        return None, log
    # Соло после общего прогона здесь — та же проверка второй раз.
    alone = "|".join(sorted({re.sub(r" \d+/\d+$", "", name) for name in names}))
    with tempfile.TemporaryDirectory(prefix="train-reds-") as views:
        env = {**os.environ, "JUDGE_PACKAGE_REPO": str(ctx.package), "JUDGE_VIEW_PARENT": views,
               "RUNNER_KINDS": ctx.runner_kinds, "HARNESS_GATES_NO_RECHECK": alone, **(extra or {})}
        proc = subprocess.Popen(
            ["bash", str(judge), "--дерево", str(tree), "--пакет-sha", now["срез_пакета"], "--журнал", str(log),
             "--диапазон", f"{prev['срез_проекта']}..{now['срез_проекта']}", "--имена", "|".join(names), "--всё"],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        try:
            return wait_marked(ctx, proc, deadline - time.monotonic(), stage), log
        finally:
            if proc.poll() is None:
                kill_session(proc)
            git(ctx.project, "worktree", "remove", "--force", str(tree))


def check_reds(ctx: Context, prev: dict, now: dict, names: list[str], limit: float) -> tuple[int | None, Path]:
    """judge_names стадией журнала поезда. «код» — дошла ли проверка до вердикта (по нему сторож мерит обычную
    длину стадии), «судья» — сам вердикт, «позеленели» читают already_told и known_reds (train_journal.py)."""
    record(ctx, "train.stage", {"стадия": REDS_STAGE, "фаза": "начало", "предел_с": round(limit)})
    started, code = time.monotonic(), None
    try:
        with sigterm_unwinds():
            code, log = judge_names(ctx, prev, now, names, limit)
        return code, log
    finally:
        green, red = train_journal.gate_verdicts(ctx.log / REDS_LOG)
        record(ctx, "train.stage", {"стадия": REDS_STAGE, "фаза": "конец", "код": 0 if code in (0, 1) else 2,
                                    "судья": code, "секунды": round(time.monotonic() - started),
                                    "позеленели": train_journal.join_names([n for n in names if n in green - red])})


class RecheckFailed(Exception):
    """Перепроверка не состоялась: причина — в журнал, гашения нет."""


@contextlib.contextmanager
def recheck_limit(seconds: float):
    """Общий предел перепроверки сигналом: срок у каждого зова пропустил бы git внутри train_journal.
    Прерванный subprocess.run своего ребёнка снимает сам."""
    def over(_signum: int, _frame) -> None:
        raise RecheckFailed(f"вышел предел {seconds:g} с")

    before = signal.signal(signal.SIGALRM, over)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


def recheck_rows(ctx: Context) -> list[dict]:
    return [r for r in train_journal.rows(ctx.log / f"{RECHECK_JOURNAL}.jsonl") if r.get("event") == "train.recheck"]


def recheck_batch(ctx: Context, names: list[str]) -> list[str]:
    """Не больше RECHECK_MAX имён, давно не гонявшиеся первыми: красные иначе держали бы места вечно.
    После недошедшей — одно: медленная проверка не даёт погаснуть только себе."""
    tried = [r["data"] for r in recheck_rows(ctx) if r["data"].get("имена")]
    last = {name: number for number, row in enumerate(tried) for name in row["имена"]}
    unfinished = bool(tried) and tried[-1]["судья"] not in (0, 1)
    return sorted(names, key=lambda name: last.get(name, -1))[:1 if unfinished else RECHECK_MAX]


def machine_checks(ctx: Context) -> set[str]:
    """Проверки, судящие эту машину (живое: gates-live.yaml), — тем же чтением, что у выбора и очереди."""
    select = importlib.import_module("select-checks")
    gates = (ctx.project / "scripts" / "gates.sh").read_text(encoding="utf-8")
    return select.live_names(ctx.project, {check.name for check in select.parse_checks(gates)})


def recheck_master_reds(ctx: Context, prev: dict, facts: dict) -> None:
    """Открытые master-red гаснут узким прогоном на нынешнем master (последний коммит, который очередь
    отвезла в пакет): MASTER_GATES=0, а выбор поезда берёт только задетое выпуском. Не дошла — не гаснет
    ничего. Карантинные не гоняются: карантин не чинит. Живые тоже: на втором сервере они зелёные
    вхолостую. Кэш не читается: зелёная из него — не прогон. facts — данные строки журнала: они целы и
    тогда, когда перепроверку оборвал предел."""
    started = time.monotonic()
    tool = [sys.executable, str(ctx.project / "scripts" / "stop-line.py")]
    listed = subprocess.run([*tool, "--открытые"], capture_output=True, text=True)
    if listed.returncode:
        raise RecheckFailed(f"открытые тревоги не названы: {listed.stderr.strip()[-300:]}")
    if not listed.stdout:
        return
    quarantined, live = quarantined_gates(ctx), machine_checks(ctx)
    pair = train_journal.queue_pair(ctx.project, ctx.package)
    if quarantined is None or pair is None:
        raise RecheckFailed("карантин не разобран" if quarantined is None else "у пакета нет метки очереди — пары среза нет")
    names = recheck_batch(ctx, [name for name in listed.stdout.splitlines()
                                if re.sub(r" \d+/\d+$", "", name) not in quarantined | live])
    if not names:
        return
    begun = time.monotonic()
    facts.update(имена=names, судья=None, срез_проекта=pair[0])
    code, log = judge_names(ctx, prev, {"срез_проекта": pair[0], "срез_пакета": pair[1]}, names,
                            started + RECHECK_LIMIT_SEC - RECHECK_QUENCH_SEC - begun, tree_prefix=RECHECK_TREE,
                            log_name=RECHECK_LOG, stage="", extra={"GATES_NO_CACHE": "1"})
    facts.update(судья=code, секунды=round(time.monotonic() - begun))
    print(f"перепроверка master-red ({', '.join(names)}): код судьи {code}")
    if code not in (0, 1):
        raise RecheckFailed(f"проверки не дошли, код судьи {code}")
    done = subprocess.run([*tool, "--только-гасить", "--журнал", str(log)], capture_output=True, text=True)
    print(done.stdout, end="")
    if done.returncode:
        raise RecheckFailed(f"гашение, код {done.returncode}: {done.stderr.strip()[-300:]}")


def close_recheck(ctx: Context, facts: dict, trouble: str) -> None:
    """Одна строка журнала на перепроверку; удача без открытых пишется только после беды — она рвёт счёт.
    Тревога — со второй беды подряд: разовую закрывает следующий выпуск, а повторная оставляет
    master-red открытыми, и видно это было бы только в журнале."""
    failed_before = any(row["outcome"] != "ok" for row in recheck_rows(ctx)[-1:])
    if trouble:
        print(f"открытые master-red не перепроверены: {trouble}")
        facts = {**facts, "беда": trouble}
    if facts or failed_before:
        events.emit(SRC, "train.recheck", "refused" if trouble else "ok", journal=RECHECK_JOURNAL, data=facts)
    if trouble and failed_before:
        card(ctx, RECHECK_ALERT, "перепроверка красных master после выпуска не удаётся",
             f"Вторая беда подряд, открытые master-red не гаснут: {trouble}. Уровень: починка.")


def recheck_after_release(ctx: Context, prev: dict) -> None:
    """Перепроверка под своим замком и общим пределом; её беда хода не роняет: выпуск уже состоялся."""
    with open(ctx.log / RECHECK_LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("перепроверка master-red уже идёт")
            return
        facts, trouble = {}, ""
        try:
            with sigterm_unwinds(), recheck_limit(RECHECK_LIMIT_SEC):
                recheck_master_reds(ctx, prev, facts)
                subprocess.run([sys.executable, str(ctx.project / "scripts" / "alert-task.py"), "--resolve", RECHECK_ALERT],
                               stdout=subprocess.DEVNULL)
        except SystemExit:
            trouble = "снята сигналом"
            raise
        except Exception as error:  # noqa: BLE001 — любая беда здесь не должна ронять вышедший ход
            trouble = str(error) if isinstance(error, RecheckFailed) else f"{type(error).__name__}: {error}"
        finally:
            close_recheck(ctx, facts, trouble)


def still_red(ctx: Context, prev: dict, last: dict, now: dict) -> list[str]:
    """Красные прошлого хода, красные и на срезе now; проверка — не дольше красное_держит_мин. Пусто —
    позеленели, прощены карантином, не определены или не прогнались: идёт обычный ход, срез судят его
    ворота. Красны, но под другим именем (проверку разбили на части) — держат они: отказ дешевле хода."""
    names = [name for name in red_names(last) if not name.endswith("(не прогнано)")]
    if not names or last.get("состояние") not in RED_STATES:
        return []
    code, log = check_reds(ctx, prev, now, names, ctx.red_hold_min * 60)
    if code != 1:
        print(f"красные прошлого хода ({', '.join(names)}): код судьи {code} — обычный ход")
        return []
    text = log.read_text(encoding="utf-8", errors="replace")
    forgiven = set(re.findall(r"^  карантин · (.+) — красный, ", text, re.M))
    red = {name for name in train_journal.gate_verdicts(log)[1]
           if re.sub(r" \d+/\d+$", "", name) not in forgiven}
    held = [name for name in names if name in red]
    if not held:
        print(f"красные прошлого хода ({', '.join(names)}): код судьи 1, но прошлых имён среди красных нет — "
              + (f"держат {', '.join(sorted(red))}" if red else "непрощённых красных нет, обычный ход"))
    return held or sorted(red)


def passport_moved(ctx: Context, last: dict) -> bool:
    """harness.conf изменён после начала последнего суда красных: красную могла починить настройка
    машины, а срез от неё не меняется. От начала, а не конца: правку посреди хода ворота могли не застать.
    Время файла позже захода — ещё не правка: оно было бы новее каждого суда и гнало бы красные каждый заход."""
    judged = last.get("на")
    if last.get("состояние") not in RED_STATES or not judged:
        return False
    changed = Path(config.путь_harness_conf()).stat().st_mtime
    return dt.datetime.fromisoformat(judged).timestamp() < changed <= ctx.at.timestamp()


def held_reason(ctx: Context, last: dict, now: dict) -> str | None:
    """Почему заход пропускает срез now, или None — идти."""
    if red_hold_over(ctx, last) or passport_moved(ctx, last):
        return None
    if same_slice(last, now):
        return "пропуск: срез не изменился"
    if reds_untouched(ctx, last, now):
        return "пропуск: сдвиг не задел красные"
    return None


def journal_cut(ctx: Context, now: dict) -> dict:
    """Записанная пара пакета now — тот же выбор, что у publish.sh (train_journal.cut_slice). Коммиты
    проекта мимо пакета (передача, карта) её не меняют: суд по master гонял ворота на том же срезе
    каждый заход и держал очередь слияния. Дальше записанной пары срез двигает только carried()."""
    if not train_journal.journal_pair(ctx.journal, now["срез_пакета"]):
        return now  # пары нет: ход отказал до суда, срез проекта — тот, что дал вызывающий
    cut = train_journal.cut_slice(ctx.journal, ctx.project, ctx.package, now["срез_пакета"])
    return {**now, **cut} if cut else now


def after_red(ctx: Context) -> bool:
    """Последний ход с воротами отказал красными и не выпустил: повтор идёт сразу, ничего не копит.

    Отказы до ворот (состояние None: «Стоп», нет согласия, «уже идёт») поезд не останавливали
    полностью — режим судит последний ход, дошедший до вердикта ворот."""
    gated = [r["data"] for r in own_rows(ctx, "train.day") if r["data"].get("состояние") is not None]
    last = gated[-1] if gated else {}
    return last.get("решение") == "не поехал" and last.get("состояние") in RED_STATES


def filled(ctx: Context) -> bool:
    """Новый поезд ждёт правки на последних стадиях (очередь слияния занята, queue_lock.busy), но
    не дольше предела с прибытия прошлого поезда — вечно занятая очередь иначе морила бы выпуск.
    Прибытие в будущем (часы шли вперёд) предела не держит: иначе поезд ждал бы, пока часы его догонят."""
    came = train_journal.arrival(ctx.journal, gated=True)
    return (not queue_lock.busy(ctx.log) or came is None
            or came > ctx.at
            or ctx.at - came >= dt.timedelta(minutes=ctx.queue_wait_min))


def not_going(ctx: Context, reason: str, now: dict, *, tell: bool = False) -> int:
    """Срез в записи — срез хода now: по нему следующий заход судит «тот же срез — не ехать»."""
    record(ctx, "train.day", {"состояние": None, "решение": "не поехал", "причина": reason,
                              "владелец_знает": not tell, **now}, "refused")
    print(f"поезд не поехал: {reason}")
    if tell:
        tell_refusal(ctx, f"Поезд выпусков не пойдёт: {reason}")
    return 0


def depart(ctx: Context) -> int:
    """Заход под замком: ехать ли сейчас — новый поезд, повтор после красных или перезапуск."""
    # Допуск судится один раз за ход: слово «перезапусти поезд» и окно «Стопа» (since) уходят в
    # train.cut, замок 2 publish.sh пересчитывает от них только «Стоп».
    admission = train_consent.admission(ctx.at.timestamp())
    restart = admission.restart
    red = after_red(ctx)
    prev = previous_release(ctx)
    # Повтор после красных везёт HEAD: починка, влитая дальше N-го прицепа, иначе не уехала бы.
    now, cut = carried(ctx, prev, bounded=not red)
    last = last_refusal(ctx)
    skip = None if restart is not None else held_reason(ctx, last, now)
    if skip:
        record(ctx, "train.skip", {"причина": skip, "отказ": last.get("причина"),
                                   "состояние": last.get("состояние"), **now,
                                   **fix_waits_package(ctx, prev, last, now)})
        return 0
    if prev is None:
        return refuse(ctx, "прошлого выпуска нет — первая публикация: publish.sh --первая", now)
    if not cut["прицепов"]:
        # Нечего везти — тишина владельцу; слово перезапуска гасится записью хода, уехавшие
        # коммиты пакета — пропуском: иначе журнал молчит, почему сдвинутый HEAD не повезён.
        if restart is not None:
            record(ctx, "train.day", {"прошлый_тег": prev["тег"], "состояние": 1, "решение": "нечего везти", **now})
        elif cut["уехало"]:
            record(ctx, "train.skip", {"причина": "нечего везти: прицепы уехали с выпуском",
                                       "прошлый_тег": prev["тег"], "уехало": cut["уехало"], **now})
        return 0
    overloaded, alarm = overload(ctx, cut["прицепов"])
    if restart is None and not red and not overloaded and not filled(ctx):
        return 0
    if not admission.ok:
        return refuse(ctx, admission.why, now)
    again = RESTARTED if restart is not None else "повтор после красных" if red else ""
    permit = {"годно": True, "с": admission.since, "причина": admission.why}
    if restart is None and red and (reds := still_red(ctx, prev, last, now)):
        return stay(ctx, prev, last, now, reds)
    return run_train(ctx, prev, now, again, {**cut, "допуск": permit}, (overloaded, alarm))


def stay(ctx: Context, prev: dict, last: dict, now: dict, reds: list[str]) -> int:
    """Срез now заведомо красен: полный ход отказал бы. Есть прошлый зелёный — едет он; весть о красной
    не доставлена — она повторяется отказом. Иначе пропуск, а не ход: ни train.cut (пара среза залипла бы
    на нём), ни заметок модели, ни вести."""
    red = {"состояние": "красный выбор", "красные": train_journal.join_names(reds), **now}
    if green_slice(ctx, prev) or not last_day(ctx).get("владелец_знает", True):
        return ride_green(ctx, prev, red, {"прошлый_тег": prev["тег"]})
    record(ctx, "train.skip", {**red, "причина": STILL_RED, "отказ": last.get("причина"),
                               "состояние": last.get("состояние"), **fix_waits_package(ctx, prev, last, now)})
    print(f"{STILL_RED}: {', '.join(reds)}")
    return 0


def run_train(ctx: Context, prev: dict, now: dict, again: str, cut: dict, load: tuple[bool, bool]) -> int:
    """Ход на срезе now; again — имя повтора или перезапуска для владельца. train.cut ложится до
    зова: пару среза publish.sh берёт из него и замка очереди слияния не просит."""
    record(ctx, "train.cut", {**cut, "перегруз": load[0]})
    if load[1]:
        say(ctx, f"Поезд отстаёт на {cut['прицепов']} коммитов: ход везёт по {ctx.per_turn}, ходы идут без паузы.")
    notes, why = train_notes(ctx, prev, now)
    if why:
        return not_going(ctx, why, now, tell=not already_told(ctx, why))
    package_head, project_head = now["срез_пакета"], now["срез_проекта"]
    ids, unverified = composition(ctx, prev["срез_проекта"], project_head)
    parts = finished_parts(ctx, prev["срез_проекта"], project_head, ids)
    base = {"прошлый_тег": prev["тег"], "задач": len(ids), "частей": len(parts), "не_проверено": len(unverified), "ход": again}
    first, output = publish(ctx, package_head, notes, prev["тег"])
    # Отказ чек-листа publish.sh пишет до среза, без пары: запись хода несёт пару этого хода,
    # иначе same_slice не узнал бы тот же срез.
    first = {**first, "срез_проекта": first.get("срез_проекта") or project_head,
             "срез_пакета": first.get("срез_пакета") or package_head}
    if first.get("состояние") == "отказ":
        # Судится строка отказа, а не весь вывод: «стоп владельца» и «уже идёт» печатают и пробы ворот.
        reason = refusal_line(output)
        if BUSY_WORD in reason:
            return not_going(ctx, f"поезд {BUSY_WORD}", now)
        if STOP_REASON in reason:
            return cancelled(ctx, now)
        carried = {"срез_проекта": project_head, "срез_пакета": package_head}
        return stop_day(ctx, base, None, carried, reason, "release-train:refused")
    return settle(ctx, prev, first, base, (ids, unverified, parts), notes)


def refusal_line(output: str) -> str:
    """Причина отказа publish.sh: последняя строка «ОТКАЗ: …». Последняя строка вывода ею бывает
    не всегда: судья замка 6г идёт рядом с воротами и допечатывает свой итог после отказа (15.12)."""
    lines = output.strip().splitlines()
    refusals = [line for line in lines if line.startswith("ОТКАЗ")]
    return (refusals or lines or ["publish.sh отказал"])[-1]


def day_row(ctx: Context, base: dict, state: int | None, decision: str, step: dict, **extra) -> None:
    record(ctx, "train.day", {**base, "состояние": state, "решение": decision,
                              "срез_проекта": step.get("срез_проекта"), "срез_пакета": step.get("срез_пакета"),
                              "тег": step.get("тег") or "", "красные": step.get("красные") or "", **extra},
           "ok" if state in (1, 2, 3) else "refused")


def settle(ctx: Context, prev: dict, first: dict, base: dict,
           content: tuple[list[str], list[str], list[str]], notes: str | None) -> int:
    """Первый ход дал вердикт: выпущен, нечего везти, не дошли, красный выбор, красное ядро. О выпуске
    без новостей владельцу не пишем: он в журнале — train.day с «весть»: false. На слово «перезапусти»
    ответ идёт всегда."""
    state = STATE_OF.get(first.get("состояние"))
    if state == 2:
        ids, unverified, parts = content
        notes = released_notes(ctx, first, notes)
        told = bool(ids or parts or release_draft.has_news(notes) or base["ход"] == RESTARTED)
        day_row(ctx, base, 2, "выпуск", first, весть=told)
        ctx.released_after = prev
        settle_alerts(ctx, "release-train:", first)
        if told:
            announce(ctx, first.get("тег"), first["срез_проекта"], notes, ids, unverified)
        return 0
    if state == 1:
        day_row(ctx, base, 1, "нечего везти", first)
        return 0
    if state == 5:
        return stop_day(ctx, base, 5, first, "ворота не дошли", "release-train:not-finished")
    if first.get("состояние") == "предел":
        return stop_day(ctx, base, 5, first, "publish.sh завис (предел зависания TRAIN_PUBLISH_HANG_SEC)", "release-train:timeout")
    if state in (3, 4):
        return on_red(ctx, prev, first, base)
    return stop_day(ctx, base, None, first, refusal_reason(first), "release-train:refused")


def refusal_reason(step: dict) -> str:
    """Причина отказа хода: состояние publish.sh и первая находка — канал узнаёт, почему, а не только где."""
    findings = step.get("находки") or []
    return f"publish.sh: {step.get('состояние')}" + (f" — {findings[0]}" if findings else "")


# Строки шагов 6г в выводе publish.sh: срок стенда — сигнал, а не обрыв (слово владельца 15.12 21:5x).
TYPICAL_STEP = re.compile(r"^замок 6г · (типовая копия: (?:шаг «|превышение срока: ).*)$", re.M)


def warn_typical_overrun(ctx: Context, output: str) -> None:
    """6г шла дольше срока — тревога поезда (канал и карточка) с разбивкой по шагам; в срок — молчание."""
    lines = TYPICAL_STEP.findall(output)
    overrun = [line for line in lines if "превышение срока: " in line]
    if not overrun:
        return
    text = "Поезд: стенд 6г шёл дольше срока — " + "; ".join(
        [overrun[-1], *(line for line in lines if line not in overrun)])
    record(ctx, "train.typical-overrun", {OVERRUN_NEWS: text})
    card(ctx, "release-train:typical-overrun", "стенд 6г шёл дольше срока", text + ". Уровень: разбор времени.")


def green_slice(ctx: Context, prev: dict) -> dict | None:
    return train_journal.previous_green(ctx.journal, ctx.project, prev["срез_проекта"], ctx.window)


def on_red(ctx: Context, prev: dict, first: dict, base: dict) -> int:
    """Ворота хода красны на свежем срезе: карточки красным, гашение прочих, затем прошлый зелёный срез."""
    reds = red_names(first)
    for name in reds:
        card(ctx, red_key(name), f"красная проверка в поезде: {name}",
             f"Срез поезда не поехал: красная проверка «{name}». Починить.")
    # Пустой список красных — красное ядро: выбор не судился, и гасить нечем.
    if reds:
        settle_alerts(ctx, RED_PREFIX, first)
    return ride_green(ctx, prev, first, base)


def ride_green(ctx: Context, prev: dict, first: dict, base: dict) -> int:
    """Свежий срез first красен: едет прошлый зелёный, повтор ядра только на нём (§4.2 п. 3–4)."""
    reds, green = red_names(first), green_slice(ctx, prev)
    second, notes_why = None, ""
    if green:
        notes, notes_why = train_notes(ctx, prev, green)
        # Уедет зелёный срез: состав и непроверенное — его, а не свежего красного. Состав считается до
        # publish.sh: он зовёт соседний скрипт, а правка поезда может лечь в master посреди хода.
        ids, unverified = composition(ctx, prev["срез_проекта"], green["срез_проекта"])
        second = None if notes_why else publish(ctx, green["срез_пакета"], notes, prev["тег"])[0]
    if second and second.get("состояние") == "выпущен":
        day_row(ctx, base, 3, "прошлый зелёный", second, красные_свежего=", ".join(reds))
        ctx.released_after = prev
        announce(ctx, second.get("тег"), green["срез_проекта"], released_notes(ctx, second, notes), ids, unverified)
        return 0
    if second and second.get("состояние") == "не дошли":
        return stop_day(ctx, base, 5, second, "ворота не дошли", "release-train:not-finished")
    if second and second.get("состояние") == "предел":
        return stop_day(ctx, base, 5, second, "publish.sh завис (предел зависания TRAIN_PUBLISH_HANG_SEC)", "release-train:timeout")
    if first.get("состояние") == "красное ядро" and (second is None or second.get("состояние") == "красное ядро"):
        return stop_day(ctx, base, 4, first, f"красное ядро — {first.get('ядро')}", "release-train:core")
    why = notes_why or ("прошлого зелёного среза нет" if second is None
                        else f"прошлый зелёный срез: {second.get('состояние')}")
    refusal_day(ctx, base, 3, first, why, reds)
    return 0


def refusal_day(ctx: Context, base: dict, state: int | None, step: dict, why: str, reds: list[str] | tuple = ()) -> None:
    """Запись хода, который не поехал, и весть владельцу, если это новость."""
    # Судится до записи: после неё last_day вернул бы этот же отказ.
    known = already_told(ctx, why, reds)
    day_row(ctx, base, state, "не поехал", {**step, "тег": ""}, причина=why, владелец_знает=known)
    if known:
        print(f"поезд не поехал: {why} (повтор — владельцу не шлётся)")
    else:
        tell_refusal(ctx, f"Поезд не ушёл: {'красные ' + ', '.join(reds) + '; ' if reds else ''}{why}.")


def stop_day(ctx: Context, base: dict, state: int | None, step: dict, why: str, key: str) -> int:
    refusal_day(ctx, base, state, step, why)
    card(ctx, key, f"поезд выпусков не ушёл: {why}", f"Выпуск остановлен: {why}. Уровень: починка.")
    return 0


def cancelled(ctx: Context, now: dict) -> int:
    """«Стоп» владельца: его слово, а не поломка — одно сообщение и без карточки. Срез в записи
    держит выход до новой правки: тот же срез после отказа не гоняется."""
    record(ctx, "train.day", {"состояние": None, "решение": "не поехал", "причина": STOP_REASON, **now},
           "refused")
    say_refusal(ctx, "Поезд отменён по твоему слову.")
    return 0


def refuse(ctx: Context, why: str, now: dict) -> int:
    """Отказ до зова publish.sh: запись хода на срезе now, при переходе — слово владельцу."""
    if why == STOP_REASON:
        return cancelled(ctx, now)
    return not_going(ctx, why, now, tell=not already_told(ctx, why))


def step(ctx: Context) -> int:
    """Заход под замком хода: выход или ничего. Очередь и перепроверка master-red — после замка: следующий
    ход их не ждёт."""
    with open(ctx.log / DAY_LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ход поезда уже идёт — этот заход ничего не делает")
            return 0
        try:
            code = depart(ctx)
        finally:
            end_turn(ctx)
            say_overruns(ctx)
    queue_lock.wake_merger(ctx.log, ctx.project)
    if ctx.released_after:
        recheck_after_release(ctx, ctx.released_after)
    return code


def dry(ctx: Context) -> int:
    prev = previous_release(ctx)
    project_head, package_head = git(ctx.project, "rev-parse", "master"), git(ctx.package, "rev-parse", "HEAD")
    ids, unverified = composition(ctx, prev["срез_проекта"] if prev else "", project_head)
    print(f"срез: проект {project_head} пакет {package_head}")
    print(f"состав: {composition_text(ids, unverified)}")
    ok, why, _ = train_consent.admit(ctx.at.timestamp())
    if not ok:
        print(f"решение: не ехать — {why}")
    elif prev is None:
        print("решение: не ехать — прошлого выпуска нет")
    elif not carried(ctx, prev, bounded=True)[1]["прицепов"]:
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
        ok, why, _ = train_consent.judge(ctx.at.timestamp())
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
