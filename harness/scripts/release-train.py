#!/usr/bin/env python3
"""Поезд выпусков по заполнению (спека поезда выпусков §5; слово владельца 04.12).

Водитель поверх `publish.sh --поезд`: решает «пора ли», судит согласие и «Стоп» владельца,
берёт прошлый зелёный срез, когда свежий красный, переводит исход publish.sh в состояние 1–5
(§4.2), пишет train.day и шлёт владельцу «Поезд ушёл: …» и итог. Ворота, сборку и публикацию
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
import train_consent  # noqa: E402
import train_journal  # noqa: E402
import yaml  # noqa: E402

SRC = "scripts/release-train.py"
DAY_LOCK = "release-train-day.lock"
CONFIG = "harness/config/release-train.yaml"
DEFAULT_WINDOW = 20
DEFAULT_QUEUE_WAIT_MIN = 60
# Каталоги заявок merge-queue.py: поданные, ещё не слитые ветки (поданы, в пачке, держатся до
# зелёного master). Недописанные «.tmp-*» — тоже подача.
QUEUE_PENDING = ("заявки", "взяты", "держатся")
BUSY_WORD = "уже идёт"
STOP_REASON = train_consent.STOP_REASON
SHOWN_IDS = 10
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


def last_day(ctx: Context) -> dict:
    """data последнего хода поезда (train.day) или {} — поезда ещё не было."""
    days = own_rows(ctx, "train.day")
    return days[-1]["data"] if days else {}


def same_slice(last: dict, now: dict) -> bool:
    """Прошлый ход не поехал на том же срезе: тот же срез дал бы тот же отказ — круга нет."""
    return last.get("решение") == "не поехал" and (
        (last.get("срез_проекта"), last.get("срез_пакета")) == (now["срез_проекта"], now["срез_пакета"]))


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
    came = train_journal.arrival(ctx.journal)
    return (not merge_queue_busy(ctx) or came is None
            or ctx.at - came >= dt.timedelta(minutes=ctx.queue_wait_min))


def merge_queue_busy(ctx: Context) -> bool:
    queue = ctx.log / "merge-queue"
    return any(any((queue / sub).iterdir()) for sub in QUEUE_PENDING if (queue / sub).is_dir())


def not_going(ctx: Context, reason: str, *, tell: bool = False) -> int:
    record(ctx, "train.day", {"состояние": None, "решение": "не поехал", "причина": reason, **heads(ctx)},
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
    last, now = last_day(ctx), heads(ctx)
    if restart is None and same_slice(last, now):
        return 0
    prev = previous_release(ctx)
    if prev is None:
        return refuse(ctx, "прошлого выпуска нет — первая публикация: publish.sh --первая")
    if now["срез_пакета"] == prev["срез_пакета"]:
        # Нечего везти — тишина; слово перезапуска гасится записью хода.
        if restart is not None:
            record(ctx, "train.day", {"прошлый_тег": prev["тег"], "состояние": 1, "решение": "нечего везти", **now})
        return 0
    red = after_red(ctx)
    if restart is None and not red and not filled(ctx):
        return 0
    ok, why, _ = train_consent.admit(ctx.at.timestamp(), project=ctx.project)
    if not ok:
        return refuse(ctx, why)
    return run_train(ctx, prev, now, "перезапуск" if restart is not None else "повтор после красных" if red else "")


def run_train(ctx: Context, prev: dict, now: dict, again: str) -> int:
    """Ход на срезе захода now (master линеен: HEAD несёт и починки, и новые правки);
    again — имя повтора или перезапуска для владельца."""
    package_head, project_head = now["срез_пакета"], now["срез_проекта"]
    ids, unverified = composition(ctx, prev["срез_проекта"], project_head)
    base = {"прошлый_тег": prev["тег"], "задач": len(ids), "не_проверено": len(unverified)}
    structure = composition_text(ids, unverified)
    if again:
        structure = f"{again} на срезе {package_head[:7]}: {structure}"
    say(ctx, f"Поезд ушёл: {structure}")
    first, output = publish(ctx, package_head)
    if first.get("состояние") == "отказ":
        if BUSY_WORD in output:
            return not_going(ctx, f"поезд {BUSY_WORD}")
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
    day_row(ctx, base, state, "не поехал", {**step, "тег": ""}, причина=why)
    say(ctx, f"Поезд не ушёл: {why}.")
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


def refuse(ctx: Context, why: str) -> int:
    """Отказ до зова publish.sh: запись хода, при переходе — слово владельцу."""
    if why == STOP_REASON:
        return cancelled(ctx, heads(ctx))
    return not_going(ctx, why, tell=is_news(ctx, why))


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
