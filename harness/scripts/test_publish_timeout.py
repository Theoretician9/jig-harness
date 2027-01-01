#!/usr/bin/env python3
"""Пробы П4 разбора выкатов 12.12: предел времени на зов publish.sh из поезда и снятие замков — до кода.

Источник: docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П4 и §5.2 (условие безопасности высокого риска).

Что проба ждёт от кода (договор):
  * release-train.py зовёт publish.sh в СВОЕЙ группе процессов и держит предел ЗАВИСАНИЯ — ручка
    harness.conf TRAIN_PUBLISH_HANG_SEC: нет вывода publish.sh и роста журналов поезда (release-train*
    в LOG_DIR) столько секунд. Срок TRAIN_PUBLISH_TIMEOUT_SEC не обрывает (слово владельца 15.12):
    publish.sh, что говорит дольше срока, доходит до конца, а поезд пишет train.overrun с секундами
    стадий и шлёт тревогу (случай медленный-говорит). По пределу зависания — SIGTERM всей
    группе (trap выхода publish.sh успевает убрать за собой), и не раньше чем через 30 с —
    SIGKILL группе, если в ней кто-то жив. subprocess.run(timeout=) не годится: он убивает только
    bash, дети остаются сиротами и держат замки.
  * После предела ход заново publish.sh не зовёт и не собирает. Состояние — у удалённого
    (ls-remote PUBLIC_REMOTE из PUBLIC_BUILD_DIR): тег нового выпуска на удалённом — ход
    записывает train.day «выпуск» (состояние 2, тег); иначе — состояние 5, в причине «предел».
    Ни ветку, ни тег ход сам не отправляет: повтор push — только обычным путём publish.sh
    следующим ходом (door_subjects «сверить-публикацию» + deploy_guard, без новой двери).
  * Тег ставит один судья scripts/lib/release_tag.py <сборка> <remote> <ветка> <тег>: тег — только
    на HEAD сборки, где VERSION равен номеру тега, и только если HEAD — предок ветки удалённого
    (по ls-remote); существующий тег (удалённый или местный) на другом коммите не двигается —
    отказ; тег уже на HEAD — 0 без изменений; force нет. Код 0 — помечен, 1 — отказ строкой
    «ОТКАЗ: …». publish.sh ставит тег только через него.
  * Тег выпуска — подписанный (П10): судья ставит его через lib/release_signature.py ключом
    RELEASE_SIGNING_KEY_FILE паспорта; ключа нет или подпись не вышла — отказ, ничего не
    отправлено. Местный тег на HEAD без годной подписи не отправляется. Режим
    `release_tag.py --подписать <сборка> <тег>` ставит подписанный тег ДО отправки ветки и
    ничего не отправляет: не вышла подпись — ветка не уходит; publish.sh зовёт его раньше
    отправки ветки.
  * Потолок постановки типовой копии (замок 6г) — ключ harness.conf TYPICAL_COPY_TIMEOUT_SEC,
    не больше 3600 с; check-typical-copy.py читает его функцией update_timeout() -> int.

Двери мутаций: HARNESS_RELEASE_TRAIN (поезд, через test_release_train), RELEASE_TAG_UNDER_TEST,
TYPICAL_COPY_CHECK, PUBLISH_SH_UNDER_TEST, HARNESS_CONF_TEMPLATE.

  python3 scripts/test_publish_timeout.py [--случай <имя>]
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_release_train as base  # noqa: E402  стенд поезда — один на обе пробы
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402
import queue_lock  # noqa: E402  замок очереди — один на харнес

RELEASE_TAG = Path(os.environ.get("RELEASE_TAG_UNDER_TEST") or HERE / "lib" / "release_tag.py")
TYPICAL = Path(os.environ.get("TYPICAL_COPY_CHECK") or HERE / "check-typical-copy.py")
QUEUE_LOCK = HERE / "lib" / "queue_lock.py"
PUBLISH_SH = Path(os.environ.get("PUBLISH_SH_UNDER_TEST") or HERE / "publish.sh")
TEMPLATE = Path(os.environ.get("HARNESS_CONF_TEMPLATE") or HERE.parent / "harness" / "config" / "harness.conf")
LIMIT = 6            # предел пробы, с — ключом TRAIN_PUBLISH_TIMEOUT_SEC: заглушке под нагрузкой хватает на пуш
GRACE = 30           # SIGTERM → SIGKILL не раньше, с (разбор §5.2)
SLACK = 60           # ход кончается за ≤ предел + 1 мин
# Потолок 6г — 1 ч, не 20 мин: самопроверка раскладчика по замеру идёт ~30 мин,
# потолок 1200 с обрывал бы замок посреди честного прогона.
TYPICAL_CEILING = 3600
LOCKS = ("release-train-day.lock", "merge-queue.lock", "release-train.lock")
MARK_VAR = "P4_PROBE_MARK"
STAMPS: list[str] = []

check = base.check


git = base.git


# ── стенд: висящий publish.sh ──────────────────────────────────────────────────
# Метка пробы — в окружении заглушки и всех её потомков: живых ищем по /proc, а не по группе,
# иначе код без своей группы прятал бы сирот от пробы.
HANG_STUB = r"""#!/usr/bin/env bash
export {var}={stamp}
M={marks}
L={logs}
echo "зов $$" >> "$M/calls"
trap 'echo "EXIT $(date +%s.%N)" >> "$M/marks"' EXIT
trap 'echo "TERM $(date +%s.%N)" >> "$M/marks"; exit 143' TERM
# Держатели замков — дети группы, как у боевого publish.sh: замок очереди — тем же держателем
# lib/queue_lock.py в coproc, release-train.lock — flock.
coproc QUEUE_LOCK {{ exec python3 -I {queue_lock} hold "$L" 5 2>&1; }}
read -r -u "${{QUEUE_LOCK[0]}}" taken; [ "$taken" = взят ] || exit 1
# Второй держит release-train.lock и глух к TERM: снять его может только SIGKILL группе.
flock -x "$L/release-train.lock" bash -c 'trap "" TERM; while :; do date +%s.%N > "$1/hb"; sleep 0.2; done' _ "$M" &
# Ворота поезда идут под GNU timeout (judge-slice.sh): timeout уводит себя в СВОЮ группу
# процессов, оставаясь в сеансе, — killpg группы publish.sh его не задевает.
timeout 100000 sleep 100000 &
echo $! > "$M/timeout-pid"
{publish}
{escape}while :; do sleep 1 & wait $!; done
"""

# Коммит сборки — как у publish.sh: «версия от <дата>, пакет <короткий sha среза>»; $2 — срез пакета.
BUILD_COMMIT = 'echo 0.1.1 > VERSION; git commit -qam "версия от 2026-12-13, пакет ${{2:0:12}}"\n'
PUSH_ALL = """cd {build}
""" + BUILD_COMMIT + """git push -q origin HEAD:main
git tag -a v0.1.1 -m "релиз v0.1.1"; git push -q origin refs/tags/v0.1.1
"""
PUSH_BRANCH = """cd {build}
""" + BUILD_COMMIT + """git push -q origin HEAD:main
"""
PUSH_NONE = """cd {build}
""" + BUILD_COMMIT
# Сбежавший из сеанса потомок (setsid) держит трубу вывода publish.sh: снять его поезд не может,
# но и ждать конца его вывода не должен.
ESCAPE_PIPE = "setsid sleep 100000 &\n"


def public_repos(yard: Path) -> tuple[Path, Path]:
    """Удалённый (голый) с прошлым выпуском v0.1.0 на main и сборка — его клон."""
    remote, seed, build = yard / "remote.git", yard / "seed", yard / "сборка"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    (seed / "VERSION").write_text("0.1.0\n", encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "версия v0.1.0")
    git(seed, "tag", "-a", "v0.1.0", "-m", "релиз v0.1.0")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-q", "origin", "main", "refs/tags/v0.1.0")
    subprocess.run(["git", "clone", "-q", "-b", "main", str(remote), str(build)], check=True,
                   env={**os.environ, **base.GIT_ENV})
    return remote, build


def hang_stand(root: Path, name: str, publish: str = "",
               escape: str = "") -> tuple[base.Stand, Path, Path, Path]:
    s = base.Stand(root, name)
    remote, build = public_repos(s.yard)
    marks = s.yard / "метки"
    marks.mkdir()
    stamp = uuid.uuid4().hex
    STAMPS.append(stamp)
    body = HANG_STUB.format(var=MARK_VAR, stamp=stamp, marks=marks, logs=s.logs, queue_lock=QUEUE_LOCK,
                            publish=publish.format(build=build), escape=escape)
    (s.proj / "scripts" / "publish.sh").write_text(body, encoding="utf-8")
    keys = {"PUBLIC_REMOTE": "origin", "PUBLIC_BRANCH": "main", "PUBLIC_BUILD_DIR": str(build)}
    s.passport.update(keys)
    s.env.update(keys)
    s.install.write_text("".join(f'{k}="{v}"\n' for k, v in s.passport.items()), encoding="utf-8")
    s.knobs.update({"TRAIN_PUBLISH_TIMEOUT_SEC": str(LIMIT), "TRAIN_PUBLISH_HANG_SEC": str(LIMIT),
                    "PUBLIC_BUILD_DIR": str(build)})
    s.harness.write_text("".join(f'{k}="{v}"\n' for k, v in s.knobs.items()), encoding="utf-8")
    return s, remote, build, marks


def go_timed(s: base.Stand) -> tuple[float, int, str]:
    begun = time.monotonic()
    s.mark_said()
    rc, out = s.train("--ход", "--на", base.at("12:05"), timeout=LIMIT + SLACK + 5)
    return time.monotonic() - begun, rc, out


def alive(stamp: str) -> list[int]:
    found = []
    needle = f"{MARK_VAR}={stamp}".encode()
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if needle in (proc / "environ").read_bytes().split(b"\0"):
                found.append(int(proc.name))
        except OSError:
            continue
    return found


def alive_pid(pid: int) -> bool:
    """Жив и не зомби: снятый, но ещё не прибранный init потомок не в счёт."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
    except OSError:
        return False
    return state != "Z"


def busy_locks(logs: Path) -> list[str]:
    busy = ["merge-queue.lock"] if queue_lock.holders(logs) else []
    for name in LOCKS:
        if name == queue_lock.LOCK_NAME:
            continue
        with open(logs / name, "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                busy.append(name)
    return busy


def marks_of(marks: Path) -> list[tuple[str, float]]:
    path = marks / "marks"
    if not path.exists():
        return []
    return [(w, float(t)) for w, t in (line.split() for line in path.read_text().splitlines() if line.strip())]


def calls(marks: Path) -> int:
    path = marks / "calls"
    return len(path.read_text().splitlines()) if path.exists() else 0


def remote_ref(remote: Path, ref: str) -> str:
    out = subprocess.run(["git", "ls-remote", str(remote), ref], capture_output=True, text=True).stdout
    return out.split("\t")[0] if out.strip() else ""


def reap() -> None:
    """Пробы убирают за собой: заглушки без кода живут вечно."""
    for stamp in STAMPS:
        for pid in alive(stamp):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


# ── поезд: предел, группа, замки ───────────────────────────────────────────────
def case_hang_group_killed(root: Path) -> None:
    # Поломки, которые ловит: нет предела (ход висит, day-lock занят бессрочно);
    # subprocess.run(timeout=) — убит только bash, держатели замков живы; SIGKILL сразу — trap
    # выхода publish.sh не срабатывает; SIGKILL раньше 30 с; TERM лидеру, а не группе; после
    # смерти лидера группу не добили — глухой к TERM держатель release-train.lock жив.
    s, _, _, marks = hang_stand(root, "висит")
    took, rc, out = go_timed(s)
    time.sleep(0.5)
    check("висит: ход кончился за ≤ предел + 1 мин", True, rc != -9 and took <= LIMIT + SLACK)
    check("висит: живых процессов заглушки нет", [], alive(STAMPS[-1]))
    held = int((marks / "timeout-pid").read_text()) if (marks / "timeout-pid").exists() else 0
    check("висит: потомок в своей группе (timeout ворот) снят — снимается сеанс, не группа", (True, False),
          (held > 0, alive_pid(held)))
    check("висит: day-lock, merge-queue.lock, release-train.lock свободны", [], busy_locks(s.logs))
    seen = [w for w, _ in marks_of(marks)]
    check("висит: сначала SIGTERM (trap заглушки), затем выход с уборкой", ["TERM", "EXIT"], seen[:2])
    term = next((t for w, t in marks_of(marks) if w == "TERM"), None)
    hb = float((marks / "hb").read_text()) if (marks / "hb").exists() else None
    check(f"висит: SIGKILL не раньше {GRACE} с после SIGTERM (глухой к TERM жил до него)", True,
          term is not None and hb is not None and hb - term >= GRACE - 1)
    check("висит: publish.sh зван один раз — после предела не пересобирает", 1, calls(marks))
    day = s.day()
    check("висит: train.day — состояние 5, в причине «предел»", (5, True),
          (day.get("состояние"), "предел" in str(day.get("причина") or "")))


def case_timeout_tag_on_remote(root: Path) -> None:
    # publish.sh отправил ветку и тег и завис после (уборка, 6г, журнал). Поломки: ход не
    # смотрит удалённый и пишет «не поехал» выпуску, который у всех уже есть; ход зовёт publish.sh
    # ещё раз (вторая сборка, вторая версия); ход принимает за выпуск прошлый тег v0.1.0.
    s, remote, _, marks = hang_stand(root, "тег-у-удалённого", PUSH_ALL)
    took, rc, _ = go_timed(s)
    reap()
    check("тег-у-удалённого: ход кончился за ≤ предел + 1 мин", True, rc != -9 and took <= LIMIT + SLACK)
    check("тег-у-удалённого: тег v0.1.1 у удалённого (стенд жив)", True, bool(remote_ref(remote, "refs/tags/v0.1.1")))
    check("тег-у-удалённого: publish.sh зван один раз", 1, calls(marks))
    day = s.day()
    check("тег-у-удалённого: train.day — выпуск v0.1.1 по ls-remote", (2, "v0.1.1"),
          (day.get("состояние"), day.get("тег")))


def case_timeout_branch_without_tag(root: Path) -> None:
    # Ветка ушла, тег — нет. Поломки: ход ставит тег сам (ветвь «тег следующим ходом» убрана
    # разбором); ход считает выпуском прошлый тег; ход пересобирает.
    s, remote, build, marks = hang_stand(root, "ветка-без-тега", PUSH_BRANCH)
    took, rc, _ = go_timed(s)
    reap()
    check("ветка-без-тега: ход кончился за ≤ предел + 1 мин", True, rc != -9 and took <= LIMIT + SLACK)
    check("ветка-без-тега: ход тег не ставит", "", remote_ref(remote, "refs/tags/v0.1.1"))
    check("ветка-без-тега: publish.sh зван один раз", 1, calls(marks))
    day = s.day()
    check("ветка-без-тега: train.day — состояние 5, тега нет", (5, ""), (day.get("состояние"), day.get("тег")))


def case_timeout_push_not_landed(root: Path) -> None:
    # Коммит сборки есть, push не ушёл. Поломки: ход сам дожимает push в обход
    # door_subjects и deploy_guard; ход читает локальную ссылку вместо ls-remote и пишет «выпуск».
    s, remote, build, marks = hang_stand(root, "push-не-ушёл", PUSH_NONE)
    before = remote_ref(remote, "refs/heads/main")
    took, rc, _ = go_timed(s)
    reap()
    check("push-не-ушёл: ход кончился за ≤ предел + 1 мин", True, rc != -9 and took <= LIMIT + SLACK)
    check("push-не-ушёл: ветка удалённого не тронута ходом", before, remote_ref(remote, "refs/heads/main"))
    check("push-не-ушёл: тега нет", "", remote_ref(remote, "refs/tags/v0.1.1"))
    day = s.day()
    check("push-не-ушёл: train.day — состояние 5", 5, day.get("состояние"))


def case_timeout_old_tag_not_release(root: Path) -> None:
    # Выпуск v0.1.1 уже стоит у удалённого (руками, по адресу, мимо журнала поезда: ссылка
    # origin/main сборки осталась на v0.1.0, и прошлым выпуском поезд считает v0.1.0); ход завис
    # до сборки. Поломка: ход судит «выпущен» по одному тегу из VERSION сборки, не сверив, что
    # HEAD сборки — коммит ЭТОГО среза пакета, и пишет владельцу выпуск, которого не делал (И-4).
    s, remote, build, _ = hang_stand(root, "чужой-тег")
    (build / "VERSION").write_text("0.1.1\n", encoding="utf-8")
    git(build, "commit", "-qam", "версия от 2026-12-12, пакет 0123456789ab")
    git(build, "tag", "-a", "v0.1.1", "-m", "релиз v0.1.1")
    git(build, "push", "-q", str(remote), "HEAD:refs/heads/main", "refs/tags/v0.1.1")
    took, rc, _ = go_timed(s)
    reap()
    check("чужой-тег: ход кончился за ≤ предел + 1 мин", True, rc != -9 and took <= LIMIT + SLACK)
    day = s.day()
    check("чужой-тег: train.day — состояние 5, не «выпуск v0.1.1»", (5, ""),
          (day.get("состояние"), day.get("тег") or ""))


def case_timeout_remote_hangs(root: Path) -> None:
    # Предел сработал оттого, что удалённый висит (push не отвечает). Поломка: суд «по ls-remote»
    # после снятия идёт к тому же висящему удалённому без своего предела — и ход висит дальше,
    # держа day-lock. upload-pack удалённого спит 100 с: дольше предела + 1 мин, но сам кончится.
    # Коммит среза в сборке есть (PUSH_NONE): иначе суду незачем спрашивать удалённый.
    s, _, build, _ = hang_stand(root, "удалённый-висит", PUSH_NONE)
    git(build, "config", "remote.origin.uploadpack", "sleep 100; git-upload-pack")
    took, rc, _ = go_timed(s)
    reap()
    check("удалённый-висит: ход кончился за ≤ предел + 1 мин", True, rc != -9 and took <= LIMIT + SLACK)
    check("удалённый-висит: day-lock, merge-queue.lock, release-train.lock свободны", [], busy_locks(s.logs))
    check("удалённый-висит: train.day — состояние 5", 5, s.day().get("состояние"))


def case_escaped_pipe_holder(root: Path) -> None:
    # Потомок ушёл в свой сеанс и держит трубу вывода. Поломка: после снятия группы ход ждёт конца
    # вывода без предела (communicate()) и висит, пока жив сбежавший, — day-lock держится бессрочно.
    s, _, _, _ = hang_stand(root, "сбежавший", escape=ESCAPE_PIPE)
    took, rc, _ = go_timed(s)
    reap()
    check("сбежавший: ход кончился за ≤ предел + 1 мин", True, rc != -9 and took <= LIMIT + SLACK)
    check("сбежавший: day-lock, merge-queue.lock, release-train.lock свободны", [], busy_locks(s.logs))
    check("сбежавший: train.day — состояние 5", 5, s.day().get("состояние"))


# Медленный, но живой publish.sh: говорит каждые 0,5 с дольше срока и предела зависания, пишет стадию.
STAGE_ROW = ('{"v": 1, "ts": "2026-12-16T00:00:00+05:00", "src": "scripts/publish.sh", "event": "train.stage", '
             '"outcome": "ok", "data": {"стадия": "6г", "фаза": "конец", "код": 0, "секунды": 7}}\n')
SLOW_TALKER = r"""#!/usr/bin/env bash
M={marks}
echo "зов $$" >> "$M/calls"
trap 'echo "TERM 0" >> "$M/marks"; exit 143' TERM
cat "$M/строка-стадии" >> "{journal}"
for i in $(seq 1 {ticks}); do echo "стадия идёт $i"; sleep 0.5; done
echo "конец 0" >> "$M/marks"
"""


def case_slow_talker_not_killed(root: Path) -> None:
    # Поломки: срок снова обрывает живой publish.sh; превышение срока не пишется в журнал поезда;
    # тревога без разбивки по стадиям.
    s, _, _, marks = hang_stand(root, "медленный-говорит")
    (marks / "строка-стадии").write_text(STAGE_ROW, encoding="utf-8")
    (s.proj / "scripts" / "publish.sh").write_text(
        SLOW_TALKER.format(marks=marks, journal=s.logs / "release-train.jsonl", ticks=4 * LIMIT), encoding="utf-8")
    took, rc, out = go_timed(s)
    seen = [w for w, _ in marks_of(marks)]
    check("медленный-говорит: дольше срока и предела зависания, но с выводом — дошёл до конца, не снят",
          (True, False), ("конец" in seen, "TERM" in seen))
    over = s.rows("train.overrun")
    check("медленный-говорит: train.overrun — секунды больше срока и стадия 6г с секундами", True,
          bool(over) and over[-1]["data"].get("секунды", 0) > LIMIT
          and over[-1]["data"].get("стадии", {}).get("6г") == 7)
    check("медленный-говорит: отказ и превышение — одна весть с разбивкой по стадиям", [True],
          [m.startswith("Поезд не ушёл") and "при сроке" in m and "6г 7 с" in m for m in s.said()])


def case_slow_release_overrun_under_hood(root: Path) -> None:
    # Поломка: о сроке вышедшего выпуска пишут владельцу, хотя делать ему нечего; разбивка по стадиям
    # не дошла до журнала поезда.
    s, _, _, marks = hang_stand(root, "медленный-выпуск")
    step = {"v": 1, "ts": "2026-12-16T00:00:00+05:00", "src": "scripts/publish.sh", "event": "train.step",
            "outcome": "ok", "data": {"состояние": "выпущен", "тег": "v0.2.0", "срез_проекта": s.s2,
                                      "срез_пакета": s.p2, "ворота": "зелёные"}}
    (marks / "строка-стадии").write_text(STAGE_ROW + json.dumps(step, ensure_ascii=False) + "\n", encoding="utf-8")
    (s.proj / "scripts" / "publish.sh").write_text(
        SLOW_TALKER.format(marks=marks, journal=s.logs / "release-train.jsonl", ticks=4 * LIMIT), encoding="utf-8")
    go_timed(s)
    said = s.said()
    check("медленный-выпуск: владельцу — только весть о выпуске", [True],
          [m.startswith("Выпуск v0.2.0") for m in said])
    check("медленный-выпуск: разбивка по стадиям — в журнале поезда", [7],
          [r["data"].get("стадии", {}).get("6г") for r in s.rows("train.overrun")])


def case_template_train_key(root: Path) -> None:
    # Поломка: ключа нет в образце — копии не видят ручку, предел живёт только в коде.
    text = TEMPLATE.read_text(encoding="utf-8")
    found = re.search(r'^TRAIN_PUBLISH_TIMEOUT_SEC="?(\d+)"?\s*$', text, re.MULTILINE)
    check("образец: TRAIN_PUBLISH_TIMEOUT_SEC объявлен, 0 < значение ≤ 5400", True,
          bool(found) and 0 < int(found.group(1)) <= 5400)


# ── тег: один судья ────────────────────────────────────────────────────────────
def tag_repos(yard: Path) -> tuple[Path, Path, Path]:
    """Удалённый с v0.1.0, сборка с коммитом VERSION 0.1.1 (ещё не отправлен), чужой клон."""
    yard.mkdir(parents=True)
    remote, build = public_repos(yard)
    other = yard / "чужой"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(remote), str(other)], check=True,
                   env={**os.environ, **base.GIT_ENV})
    (build / "VERSION").write_text("0.1.1\n", encoding="utf-8")
    git(build, "commit", "-qam", "версия v0.1.1")
    return remote, build, other


def stand_passport(yard: Path, *, with_key: bool = True) -> Path:
    """Паспорт двора: свой ключ подписи и свой файл подписантов; ключа машины проба не касается."""
    key = yard / "ключ-выпуска"
    if not key.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "proba", "-f", str(key)],
                       check=True, stdin=subprocess.DEVNULL, capture_output=True)
        pub = Path(f"{key}.pub").read_text().split()
        (yard / "подписанты").write_text(f'harness-release namespaces="git" {pub[0]} {pub[1]}\n')
    passport = yard / ("паспорт.conf" if with_key else "паспорт-без-ключа.conf")
    lines = [f'RELEASE_SIGNERS_FILE="{yard / "подписанты"}"', f'LOG_DIR="{yard}"']
    if with_key:
        lines.append(f'RELEASE_SIGNING_KEY_FILE="{key}"')
    passport.write_text("\n".join(lines) + "\n")
    return passport


def tag_env(build: Path, with_key: bool = True) -> dict:
    env = {**os.environ, **base.GIT_ENV,
           "HARNESS_INSTALL_CONF": str(stand_passport(build.parent, with_key=with_key))}
    env.pop("SSH_AUTH_SOCK", None)   # агент подписал бы и без ключа паспорта
    return env


def tag(build: Path, name: str, *args: str, with_key: bool = True) -> tuple[int, str]:
    doors = [*args, str(build)] + ([name] if args else ["origin", "main", name])
    proc = subprocess.run([sys.executable, "-I", str(RELEASE_TAG), *doors],
                          capture_output=True, text=True, env=tag_env(build, with_key), timeout=60)
    return proc.returncode, proc.stdout + proc.stderr


def signed_by_stand(build: Path, name: str) -> bool:
    """Тег у сборки проверяется публичной частью ключа двора — подписью, а не наличием."""
    head = git(build, "rev-parse", f"refs/tags/{name}^{{commit}}")
    proc = subprocess.run([sys.executable, "-I", str(RELEASE_TAG.parent / "release_signature.py"),
                           "--verify", str(build), name, head],
                          capture_output=True, text=True, env=tag_env(build), timeout=60)
    return proc.returncode == 0


def peeled(remote: Path, name: str) -> str:
    out = subprocess.run(["git", "ls-remote", str(remote), f"refs/tags/{name}^{{}}"],
                         capture_output=True, text=True).stdout
    return out.split("\t")[0] if out.strip() else ""


def case_tag_on_public_head(root: Path) -> None:
    remote, build, _ = tag_repos(root / "тег-годный")
    git(build, "push", "-q", "origin", "HEAD:main")
    head = git(build, "rev-parse", "HEAD")
    rc, out = tag(build, "v0.1.1")
    check("тег-годный: код 0, тег у удалённого на HEAD сборки", (0, head), (rc, peeled(remote, "v0.1.1")))


def case_tag_ancestor_ok(root: Path) -> None:
    # HEAD — предок ветки удалённого (ветка ушла дальше): тег на HEAD годен.
    remote, build, other = tag_repos(root / "тег-предок")
    git(build, "push", "-q", "origin", "HEAD:main")
    head = git(build, "rev-parse", "HEAD")
    git(other, "fetch", "-q", "origin")
    git(other, "merge", "-q", "--ff-only", "origin/main")
    git(other, "commit", "-q", "--allow-empty", "-m", "дальше")
    git(other, "push", "-q", "origin", "HEAD:main")
    rc, _ = tag(build, "v0.1.1")
    check("тег-предок: код 0, тег на HEAD сборки", (0, head), (rc, peeled(remote, "v0.1.1")))


def case_tag_not_ancestor_refused(root: Path) -> None:
    # Поломка: тег на неотправленный коммит — «версия, которой нет ни у кого».
    remote, build, other = tag_repos(root / "тег-не-предок")
    git(other, "commit", "-q", "--allow-empty", "-m", "чужая вершина")
    git(other, "push", "-q", "origin", "HEAD:main")
    rc, out = tag(build, "v0.1.1")
    check("тег-не-предок: отказ, тега у удалённого нет", (1, "", True),
          (rc, peeled(remote, "v0.1.1"), "ОТКАЗ" in out))


def case_tag_version_mismatch_refused(root: Path) -> None:
    # Поломка: тег берёт номер из довода, не сверив VERSION коммита.
    remote, build, _ = tag_repos(root / "тег-не-та-версия")
    git(build, "push", "-q", "origin", "HEAD:main")
    rc, out = tag(build, "v0.1.2")
    check("тег-не-та-версия: отказ, тега у удалённого нет", (1, ""), (rc, peeled(remote, "v0.1.2")))


def case_tag_remote_existing_not_moved(root: Path) -> None:
    # Поломка: тег двигается (force или удаление и новый) — у склонировавших метка версии врёт.
    remote, build, other = tag_repos(root / "тег-удалённый-стоит")
    git(build, "push", "-q", "origin", "HEAD:main")
    old = git(other, "rev-parse", "HEAD")
    git(other, "tag", "-a", "v0.1.1", "-m", "чужой тег", old)
    git(other, "push", "-q", "origin", "refs/tags/v0.1.1")
    rc, out = tag(build, "v0.1.1")
    check("тег-удалённый-стоит: отказ, тег у удалённого не сдвинут", (1, old), (rc, peeled(remote, "v0.1.1")))


def case_tag_local_existing_not_pushed(root: Path) -> None:
    # Нынешний publish.sh: «тег уже стоит» → push местного тега, куда бы он ни смотрел.
    remote, build, _ = tag_repos(root / "тег-местный-стоит")
    old = git(build, "rev-parse", "HEAD~1")
    git(build, "tag", "-a", "v0.1.1", "-m", "старый местный", old)
    git(build, "push", "-q", "origin", "HEAD:main")
    rc, out = tag(build, "v0.1.1")
    check("тег-местный-стоит: отказ, тег у удалённого не появился, местный не сдвинут",
          (1, "", old), (rc, peeled(remote, "v0.1.1"), git(build, "rev-parse", "v0.1.1^{}")))


def case_tag_already_same(root: Path) -> None:
    # Повтор после предела: тег уже на HEAD — 0 и ничего не меняется.
    remote, build, _ = tag_repos(root / "тег-уже-стоит")
    git(build, "push", "-q", "origin", "HEAD:main")
    git(build, "tag", "-a", "v0.1.1", "-m", "релиз v0.1.1")
    git(build, "push", "-q", "origin", "refs/tags/v0.1.1")
    before = remote_ref(remote, "refs/tags/v0.1.1")
    rc, _ = tag(build, "v0.1.1")
    check("тег-уже-стоит: код 0, объект тега тот же", (0, before), (rc, remote_ref(remote, "refs/tags/v0.1.1")))


def case_tag_signed(root: Path) -> None:
    # Поломка: судья ставит тег `tag -a` без подписи — копия такой выпуск не примет.
    remote, build, _ = tag_repos(root / "тег-подписан")
    git(build, "push", "-q", "origin", "HEAD:main")
    rc, out = tag(build, "v0.1.1")
    check("тег-подписан: код 0, тег у удалённого, подпись сходится с ключом двора", (0, True, True),
          (rc, bool(peeled(remote, "v0.1.1")), rc == 0 and signed_by_stand(build, "v0.1.1")))


def has_local_tag(build: Path, name: str) -> str:
    return subprocess.run(["git", "-C", str(build), "rev-parse", "-q", "--verify", f"refs/tags/{name}"],
                          capture_output=True, text=True).stdout.strip()


def case_tag_no_key_refused(root: Path) -> None:
    # Поломка: ключа в паспорте нет — тег всё равно ставится и уходит неподписанным.
    remote, build, _ = tag_repos(root / "тег-без-ключа")
    git(build, "push", "-q", "origin", "HEAD:main")
    rc, out = tag(build, "v0.1.1", with_key=False)
    check("тег-без-ключа: отказ строкой ОТКАЗ, тега нет ни у удалённого, ни в сборке", (1, "", "", True),
          (rc, peeled(remote, "v0.1.1"), has_local_tag(build, "v0.1.1"), "ОТКАЗ" in out))


def case_tag_unsigned_local_refused(root: Path) -> None:
    # Поломка: местный тег на HEAD отправляется как есть — неподписанный выпуск уходит людям.
    remote, build, _ = tag_repos(root / "тег-местный-без-подписи")
    git(build, "tag", "-a", "v0.1.1", "-m", "релиз v0.1.1")
    git(build, "push", "-q", "origin", "HEAD:main")
    rc, out = tag(build, "v0.1.1")
    check("тег-местный-без-подписи: отказ, тега у удалённого нет", (1, ""), (rc, peeled(remote, "v0.1.1")))


def case_tag_sign_before_branch(root: Path) -> None:
    # Порядок П10: подпись до отправки ветки. --подписать ставит подписанный тег и ничего не шлёт;
    # судья после отправки ветки отправляет тот же объект тега, не переподписывая.
    remote, build, _ = tag_repos(root / "тег-подпись-до-ветки")
    before = remote_ref(remote, "refs/heads/main")
    rc, out = tag(build, "v0.1.1", "--подписать")
    check("подпись-до-ветки: код 0, местный тег подписан, у удалённого ни ветки, ни тега не прибавилось",
          (0, True, before, ""), (rc, rc == 0 and signed_by_stand(build, "v0.1.1"),
                                  remote_ref(remote, "refs/heads/main"), peeled(remote, "v0.1.1")))
    tag_object = has_local_tag(build, "v0.1.1")
    git(build, "push", "-q", "origin", "HEAD:main")
    rc2, _ = tag(build, "v0.1.1")
    check("подпись-до-ветки: судья отправил тот же объект тега", (0, True),
          (rc2, bool(tag_object) and remote_ref(remote, "refs/tags/v0.1.1") == tag_object))
    _, keyless, _ = tag_repos(root / "тег-подпись-до-ветки-без-ключа")
    rc3, out3 = tag(keyless, "v0.1.1", "--подписать", with_key=False)
    check("подпись-до-ветки: без ключа отказ строкой ОТКАЗ, тега нет", (1, True, ""),
          (rc3, "ОТКАЗ" in out3, has_local_tag(keyless, "v0.1.1")))


def case_publish_signs_before_branch(root: Path) -> None:
    # Поломка: publish.sh шлёт ветку, не подписав тег, — подпись не вышла, а выпуск уже у людей.
    text = demon_parts.text_at(PUBLISH_SH)
    sign = text.find('release_tag.py" --подписать')
    branch = text.find('push_retry "$sborka" --quiet "$PUBLIC_REMOTE" "HEAD:$PUBLIC_BRANCH"')
    check("publish.sh: release_tag.py --подписать зовётся раньше отправки ветки (места в тексте)",
          (True, True), (sign >= 0, sign < branch))


def case_publish_uses_tag_judge(root: Path) -> None:
    # Поломка: в publish.sh остался свой тег мимо судьи — правила тега живут в двух местах.
    text = demon_parts.text_at(PUBLISH_SH)
    check("publish.sh: тег — только через lib/release_tag.py, своего `tag -a` нет", (True, []),
          ('release_tag.py" "$sborka" "$PUBLIC_REMOTE"' in text, re.findall(r".*\btag -a\b.*", text)))


# ── потолок 6г ─────────────────────────────────────────────────────────────────
TYPICAL_READ = r"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("typical", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print(mod.update_timeout())
"""


def typical_ceiling(root: Path, conf: str) -> str:
    path = root / f"harness-{uuid.uuid4().hex[:6]}.conf"
    path.write_text(conf, encoding="utf-8")
    proc = subprocess.run([sys.executable, "-I", "-c", TYPICAL_READ, str(TYPICAL)], capture_output=True,
                          text=True, env={**os.environ, "HARNESS_CONF": str(path)}, timeout=60)
    return proc.stdout.strip() if proc.returncode == 0 else f"код {proc.returncode}: {proc.stderr.strip()[-200:]}"


def case_typical_ceiling_key(root: Path) -> None:
    # Поломки: потолок 4 ч зашит константой; ключ не читается; умолчание больше 1 ч.
    check("6г: потолок читается из TYPICAL_COPY_TIMEOUT_SEC", "7",
          typical_ceiling(root, 'TYPICAL_COPY_TIMEOUT_SEC="7"\n'))
    got = typical_ceiling(root, "")
    check(f"6г: без ключа потолок ≤ {TYPICAL_CEILING} с", True, got.isdigit() and 0 < int(got) <= TYPICAL_CEILING)
    text = TEMPLATE.read_text(encoding="utf-8")
    found = re.search(r'^TYPICAL_COPY_TIMEOUT_SEC="?(\d+)"?\s*$', text, re.MULTILINE)
    check(f"образец: TYPICAL_COPY_TIMEOUT_SEC объявлен, 0 < значение ≤ {TYPICAL_CEILING}", True,
          bool(found) and 0 < int(found.group(1)) <= TYPICAL_CEILING)


CASES = (case_hang_group_killed, case_timeout_tag_on_remote, case_timeout_branch_without_tag,
         case_timeout_push_not_landed, case_timeout_old_tag_not_release, case_timeout_remote_hangs,
         case_escaped_pipe_holder, case_slow_talker_not_killed, case_slow_release_overrun_under_hood,
         case_template_train_key,
         case_tag_on_public_head, case_tag_ancestor_ok, case_tag_not_ancestor_refused,
         case_tag_version_mismatch_refused, case_tag_remote_existing_not_moved,
         case_tag_local_existing_not_pushed, case_tag_already_same, case_publish_uses_tag_judge,
         case_tag_signed, case_tag_no_key_refused, case_tag_unsigned_local_refused,
         case_tag_sign_before_branch, case_publish_signs_before_branch,
         case_typical_ceiling_key)


def main(argv: list[str]) -> int:
    only = argv[argv.index("--случай") + 1] if "--случай" in argv else None
    chosen = [c for c in CASES if only is None or c.__name__ in (only, f"case_{only}")]
    if not chosen:
        print(f"нет случая «{only}» — разбор пуст, это провал")
        return 1
    with tempfile.TemporaryDirectory(prefix="проба-п4-") as raw:
        for case in chosen:
            print(f"— {case.__name__}")
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                base.checked += 1
                base.failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
            finally:
                reap()
                while base.STUBS:
                    base.STUBS.pop().close()
    print(f"SELFTEST: {'зелёный' if not base.failed else 'КРАСНЫЙ'} ({base.checked} проверок, "
          f"{len(chosen)} случаев, неудач {base.failed})")
    return 1 if base.failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
