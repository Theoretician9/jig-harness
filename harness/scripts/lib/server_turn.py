"""Ход второго сервера: ворота поезда и ворота пачки очереди слияния идут по очереди, а не рядом.

Два замка в $LOG_DIR, по одному на сторону: берёт замок только его сторона, вторая лишь смотрит держателя
по /proc/locks. Владение — flock процесса: убитый держатель свободен сразу, отметки после него нет.
  TRAIN — поезд, от взятия среза до зелёного конца ворот (красный — до конца захода): и ждёт, и едет;
  PACK  — слиятель, от входа пачки в ворота до её итога.
Замок хода поезда (release-train-day.lock) не годится: его берёт каждый заход, и пустой тоже, и держит до
публикации. Замок очереди тоже: слиятель держит его от пачки к пачке, а берут его и писатели карты.

CLI: await-pack <log_dir> — поезду: ждать конца идущей пачки; код 0 — сервер свободен, 1 — предел вышел.
"""
import fcntl
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import layout_lock  # noqa: E402

TRAIN, PACK = "server-turn-train.lock", "server-turn-pack.lock"
KEY, DEFAULT_MIN = "RUNNER_TURN_WAIT_MIN", "20"
# Сверх предела поезд ждёт, пока уступившая пачка погасит ворота и отпустит замок.
YIELD_GRACE_SEC = 60
STEP = 1


def limit_seconds(values: dict) -> float:
    """Сколько поезд ждёт идущую пачку; 0 — расписания нет, ворота идут рядом."""
    return float(str(values.get(KEY) or DEFAULT_MIN)) * 60


def take(log_dir, side: str):
    """Файл взятого замка со временем взятия внутри; None — замок держит другой процесс."""
    handle = open(Path(log_dir) / side, "a+", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    handle.truncate(0)
    handle.write(str(time.time()))
    handle.flush()
    return handle


def holders(log_dir, side: str) -> list:
    """pid живых держателей; пусто — свободен."""
    lock = Path(log_dir) / side
    if not lock.exists():
        return []
    return layout_lock.holder_pids(Path("/proc/locks").read_text(encoding="utf-8"), layout_lock.lock_key(str(lock)))


def held_seconds(log_dir, side: str) -> float:
    """Сколько держатель держит замок; свободен — 0."""
    if not holders(log_dir, side):
        return 0.0
    since = (Path(log_dir) / side).read_text(encoding="utf-8")
    return time.time() - float(since) if since else 0.0  # пусто — взят в этот миг, время ещё не записано


def await_pack(log_dir, limit: float) -> bool:
    """Поезд: дождаться конца пачки. Срок — от взятия среза: им же пачка меряет, пора ли уступить."""
    deadline = time.monotonic() + limit + YIELD_GRACE_SEC - held_seconds(log_dir, TRAIN)
    while holders(log_dir, PACK):
        if time.monotonic() >= deadline:
            return False
        time.sleep(STEP)
    return True


def main(argv: list) -> int:
    if len(argv) != 2 or argv[0] != "await-pack":
        print(__doc__, file=sys.stderr)
        return 2
    limit = limit_seconds(config.конфиг(config.путь_harness_conf()))
    return 0 if not limit or await_pack(argv[1], limit) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
