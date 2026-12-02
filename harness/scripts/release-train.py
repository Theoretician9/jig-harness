#!/usr/bin/env python3
"""Поезд выпусков по расписанию (спека поезда выпусков §5, фаза 2).

Водитель расписания поверх `publish.sh --поезд`: решает «пора ли», судит согласие владельца,
оповещает за RELEASE_TRAIN_NOTICE_MIN, берёт прошлый зелёный срез, когда свежий красный,
переводит исход publish.sh в состояние 1–5 (§4.2), пишет train.day и шлёт ОДНО сообщение.
Ворота, сборку и публикацию не повторяет.

  release-train.py --ход [--на ISO]                      заход расписания (cron, каждые 5 минут)
  release-train.py --сухо --на ISO                       срез, состав, решение; ничего не пишет
  release-train.py --согласие [--на ISO]                 суд согласия: код 0 или 1 с причиной
  release-train.py --selftest                            пробы scripts/test_release_train.py

Замок дня — свой (release-train-day.lock): release-train.lock берёт сам publish.sh без
ожидания, и поезд, державший его во время зова, отказал бы своему же ходу.

Второй ход дня — только по слову владельца «перезапусти поезд», сказанному позже последнего
train.day: перезапуск везёт свежий HEAD пакета, а не срез оповещения.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import os
import re
import subprocess
import sys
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
DEFAULT_NOTICE_MIN = 60
BUSY_WORD = "уже идёт"
STOP_REASON = train_consent.STOP_REASON
NO_NOTICE_REASON = "не было оповещения"
# Состояние publish.sh (последняя train.step) → состояние дня §4.2.
STATE_OF = {"выпущен": 2, "нечего везти": 1, "красный выбор": 3, "красное ядро": 4, "не дошли": 5}


class Context:
    """Корни, ключи и логическое время хода: всё, чего ход не выбирает сам."""

    def __init__(self, argv: list[str]) -> None:
        keys = config.конфиг()
        self.project = Path(keys["PROJECT_DIR"])
        self.log = Path(events.log_dir())
        self.package = config.katalog_paketa()
        self.build = keys.get("PUBLIC_BUILD_DIR") or None
        self.remote, self.branch = keys.get("PUBLIC_REMOTE", ""), keys.get("PUBLIC_BRANCH", "")
        # Расписание — ручки носителя, как у допуска: ход и замок 2 судят одну правду.
        knobs = owner_word.носитель().ручки
        self.train_at = (knobs.get("RELEASE_TRAIN_AT") or "").strip()
        notice = (knobs.get("RELEASE_TRAIN_NOTICE_MIN") or "").strip()
        self.notice_min = int(notice) if notice.isdigit() else DEFAULT_NOTICE_MIN
        self.at = (dt.datetime.fromisoformat(argv[argv.index("--на") + 1]) if "--на" in argv
                   else dt.datetime.now().astimezone())
        conf = _read_yaml(self.project / CONFIG)
        self.window = int(conf.get("окно_срезов") or DEFAULT_WINDOW)

    @property
    def journal(self) -> Path:
        return self.log / train_journal.JOURNAL

    def departure(self) -> dt.datetime:
        hour, minute = self.train_at.split(":")
        return self.at.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)

    def day_start(self) -> dt.datetime:
        return self.at.replace(hour=0, minute=0, second=0, microsecond=0)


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


def moment(row: dict) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(row["data"]["на"])
    except (KeyError, ValueError, TypeError):
        return None


def today(ctx: Context, event: str) -> list[dict]:
    """Строки события за логический день хода (день — по «на» строки, не по её ts)."""
    return [r for r in own_rows(ctx, event)
            if (m := moment(r)) is not None and m.astimezone(ctx.at.tzinfo).date() == ctx.at.date()]


def record(ctx: Context, event: str, data: dict, outcome: str = "ok") -> None:
    events.emit(SRC, event, outcome, journal="release-train", data={"на": ctx.at.isoformat(), **data})


def say(ctx: Context, text: str) -> None:
    print(text)
    subprocess.run(["bash", str(ctx.project / "scripts" / "tg_send.sh"), text], check=False)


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
    tail = f": {', '.join(unverified)}" if unverified else ""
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


def not_going(ctx: Context, reason: str, *, tell: bool = False) -> int:
    record(ctx, "train.day", {"состояние": None, "решение": "не поехал", "причина": reason}, "refused")
    print(f"поезд не поехал: {reason}")
    if tell:
        say(ctx, f"Поезд выпусков дня не пойдёт: {reason}")
    return 0


def announced(ctx: Context) -> dict | None:
    """Последнее оповещение дня: владелец решал «Стоп» по его составу, поезд везёт этот срез."""
    rows = today(ctx, "train.notice")
    return rows[-1] if rows else None


def restart_moment(ctx: Context) -> float | None:
    """Момент годного слова «перезапусти поезд» (позже последнего train.day дня) или None."""
    last = max((m.timestamp() for r in today(ctx, "train.day") if (m := moment(r)) is not None), default=0.0)
    return train_consent.restart_word(ctx.day_start(), last, ctx.at.timestamp(), owner_word.носитель())


def clearance(ctx: Context, restart: float | None) -> tuple[dict | None, str]:
    """(прошлый выпуск, причина отказа): всё, что останавливает поезд до зова publish.sh."""
    ok, why, _ = train_consent.admit(ctx.at.timestamp(), project=ctx.project)
    if not ok:
        return None, why
    if restart is None and announced(ctx) is None:
        return None, NO_NOTICE_REASON
    prev = previous_release(ctx)
    if prev is None:
        return None, "прошлого выпуска нет — первая публикация: publish.sh --первая"
    return prev, ""


def run_train(ctx: Context, prev: dict, restart: float | None) -> int:
    # Перезапуск везёт срез на момент хода: оповещение было про прежний состав, владелец сказал
    # «Стоп» по нему, а теперь велел ехать заново.
    cut = {} if restart is not None else (announced(ctx) or {"data": {}})["data"]
    package_head = cut.get("срез_пакета") or git(ctx.package, "rev-parse", "HEAD")
    project_head = cut.get("срез_проекта") or git(ctx.project, "rev-parse", "master")
    ids, unverified = composition(ctx, prev["срез_проекта"], project_head)
    base = {"прошлый_тег": prev["тег"], "задач": len(ids), "не_проверено": len(unverified)}
    if package_head and package_head == prev["срез_пакета"]:
        record(ctx, "train.day", {**base, "состояние": 1, "решение": "нечего везти",
                                  "срез_проекта": project_head, "срез_пакета": package_head})
        return 0
    first, output = publish(ctx, cut.get("срез_пакета", ""))
    if first.get("состояние") == "отказ":
        if BUSY_WORD in output:
            return not_going(ctx, f"поезд {BUSY_WORD}")
        if STOP_REASON in output:
            return cancelled(ctx)
        reason = (output.strip().splitlines() or ["publish.sh отказал"])[-1]
        return stop_day(ctx, base, None, {}, reason, "release-train:refused")
    structure = composition_text(ids, unverified)
    if restart is not None:
        structure = f"перезапуск на срезе {package_head[:7]}: {structure}"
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
    say(ctx, f"Поезд дня не ушёл: {'красные ' + ', '.join(reds) + '; ' if reds else ''}{why}.")
    return 0


def stop_day(ctx: Context, base: dict, state: int | None, step: dict, why: str, key: str) -> int:
    day_row(ctx, base, state, "не поехал", {**step, "тег": ""}, причина=why)
    say(ctx, f"Поезд дня не ушёл: {why}.")
    card(ctx, key, f"поезд выпусков не ушёл: {why}", f"Выпуск дня остановлен: {why}. Уровень: починка.")
    return 0


def is_news(ctx: Context, why: str) -> bool:
    """Владельцу об отказе говорят при переходе: вчера поезд был или не ехал по другой причине."""
    earlier = [r for r in own_rows(ctx, "train.day")
               if (m := moment(r)) is not None and m.astimezone(ctx.at.tzinfo).date() < ctx.at.date()]
    last = max(earlier, key=moment)["data"] if earlier else None
    return last is None or last.get("решение") != "не поехал" or last.get("причина") != why


def cancelled(ctx: Context) -> int:
    """«Стоп» владельца: его слово, а не поломка — одно сообщение и без карточки."""
    record(ctx, "train.day", {"состояние": None, "решение": "не поехал", "причина": STOP_REASON}, "refused")
    say(ctx, "Поезд дня отменён по твоему слову.")
    return 0


def refuse(ctx: Context, why: str) -> int:
    """Отказ расписания до зова publish.sh: запись дня, при переходе — слово владельцу."""
    if why == STOP_REASON:
        return cancelled(ctx)
    if why == NO_NOTICE_REASON:
        card(ctx, "release-train:no-notice", f"поезд выпусков не ушёл: {why}",
             f"Выпуск дня остановлен: {why} — владелец не мог сказать «Стоп» по составу. Уровень: починка.")
    return not_going(ctx, why, tell=is_news(ctx, why))


def notice(ctx: Context) -> int:
    """Оповещение за NOTICE_MIN: одно на день, и только если согласие годно."""
    if today(ctx, "train.notice") or not train_consent.judge(ctx.at.timestamp(), project=ctx.project)[0]:
        return 0
    prev = previous_release(ctx) or {"срез_проекта": ""}
    project_head, package_head = git(ctx.project, "rev-parse", "master"), git(ctx.package, "rev-parse", "HEAD")
    ids, unverified = composition(ctx, prev["срез_проекта"], project_head)
    say(ctx, f"В {ctx.train_at} выпуск: {composition_text(ids, unverified)}; "
             "ответь «Стоп» — поезд дня не пойдёт.")
    record(ctx, "train.notice", {"срез_проекта": project_head, "срез_пакета": package_head,
                                 "задач": len(ids), "не_проверено": len(unverified)})
    return 0


def step(ctx: Context) -> int:
    """Заход расписания под замком дня: оповещение, ход или ничего."""
    with open(ctx.log / DAY_LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("ход поезда уже идёт — этот заход ничего не делает")
            return 0
        departure = ctx.departure()
        if ctx.at >= departure:
            restart = restart_moment(ctx)
            if today(ctx, "train.day") and restart is None:
                return 0
            prev, why = clearance(ctx, restart)
            if prev:
                return run_train(ctx, prev, restart)
            return refuse(ctx, why)
        if ctx.at >= departure - dt.timedelta(minutes=ctx.notice_min):
            return notice(ctx)
        return 0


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
