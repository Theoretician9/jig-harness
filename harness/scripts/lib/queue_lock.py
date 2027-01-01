"""Замок очереди слияния: единственное место, где есть имя файла и способ его брать.

Файл $LOG_DIR/merge-queue.lock берут очередь (merge-queue.py), публикация (publish.sh),
писатель карты (lib/cards.py) и демоны master-gates.sh и memory-commit.sh. Режим открытия,
ожидание и отказ у всех одни — здесь; «w» обнулил бы файл у чужого держателя.

CLI (держатель — отдельный процесс, чтобы замок не унаследовали дети оболочки):
    hold <log_dir> <предел_с>   «занято» (один раз), «взят», держит до закрытия stdin;
                                за пределом «ОТКАЗ: …» и код 1
    who <log_dir>               «держатель <pid>[, <pid>]» | «свободен», код 0
    path <log_dir>              путь файла замка
"""
import datetime as dt
import fcntl
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout_lock  # noqa: E402  (под python -I каталог скрипта в sys.path не входит)

LOCK_NAME = "merge-queue.lock"
STEP = 0.2
# Дежурный (раз в 10 мин) подаёт отметку за ход-два. Старше — её держит зависимость, и ждать её поезду нечего.
FRESH_MARK_SEC = 1800


class Busy(Exception):
    """Замок не взят за предел; waited — сколько секунд ждали."""

    def __init__(self, waited: float):
        super().__init__(f"замок очереди занят {waited:.1f} с")
        self.waited = waited


def path(log_dir) -> Path:
    return Path(log_dir) / LOCK_NAME


def _open(log_dir):
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    return open(path(log_dir), "a")


def _flock_nb(handle) -> bool:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def try_take(log_dir):
    """Файл замка или None — занят."""
    handle = _open(log_dir)
    if _flock_nb(handle):
        return handle
    handle.close()
    return None


def take_blocking(log_dir, wait_seconds: float):
    """Файл замка; за предел — Busy. Ждёт в ядре, а не опросом: между пачками очереди доли секунды, и тот,
    кто спрашивает раз в секунду, их просыпает."""
    handle = _open(log_dir)
    waited = subprocess.run(["flock", "-w", f"{wait_seconds:.0f}", str(handle.fileno())], pass_fds=[handle.fileno()])
    if waited.returncode:
        handle.close()
        raise Busy(wait_seconds)
    return handle


def take(log_dir, wait_seconds: float, on_busy=lambda: None):
    """(файл замка, секунд ожидания); за предел — Busy. on_busy зовётся один раз, при первом отказе."""
    handle = _open(log_dir)
    started, told = time.monotonic(), False
    while not _flock_nb(handle):
        waited = time.monotonic() - started
        if not told:
            told = True
            on_busy()
        if waited > wait_seconds:
            handle.close()
            raise Busy(waited)
        time.sleep(STEP)
    return handle, time.monotonic() - started


def holders(log_dir) -> list:
    """pid держателей по /proc/locks; пусто — свободен."""
    target = path(log_dir)
    if not target.exists():
        return []
    with open("/proc/locks", encoding="utf-8") as table:
        return layout_lock.holder_pids(table.read(), layout_lock.lock_key(str(target)))


def _soon_submitted(mark: Path) -> bool:
    """Отметку «готова» дежурный вот-вот подаст: она свежая, и предпроверка её не отказала."""
    try:
        row = json.loads(mark.read_text(encoding="utf-8"))
        age = time.time() - dt.datetime.fromisoformat(row["когда"]).timestamp()
    except (OSError, ValueError, KeyError, TypeError):    # подана в этот миг или битая
        return False
    # Отметка из будущего (часы шли вперёд) иначе оставалась бы свежей, пока часы её не догонят.
    return not row.get("причина") and abs(age) < FRESH_MARK_SEC


def waiting(log_dir) -> bool:
    """Очереди есть что слить: лежит заявка или отметка, которую подаст ближайший ход дежурного."""
    queue = Path(log_dir) / "merge-queue"
    return any((queue / "заявки").glob("[!.]*.json")) or any(map(_soon_submitted, (queue / "готовы").glob("[!.]*.json")))


def busy(log_dir) -> bool:
    """Очередь занята — у замка живой держатель или есть что слить. Мёртвый держатель, удержанные заявки
    и отказанные отметки не занимают её: их никто не двигает, а ждать нечего."""
    return bool(holders(log_dir)) or waiting(log_dir)


def wake_merger(log_dir, project) -> None:
    """Есть что слить, а слиятеля нет — дежурный зовётся сейчас, а не ходом крона: выпуск держал замок, и
    второй сервер стоял бы до десяти минут. Своей сессией: слияние переживает зовущего. Через обёртку
    фоновых: владелец мог погасить их, пока шёл выпуск."""
    if holders(log_dir) or not waiting(log_dir):
        return
    scripts = Path(project) / "scripts"
    with (Path(log_dir) / "merge-queue-duty.log").open("a", encoding="utf-8") as log:
        subprocess.Popen(["bash", str(scripts / "run-background.sh"), "merge-queue-duty", "--",
                          sys.executable, str(scripts / "merge-queue.py"), "--дослужить"],
                         cwd=project, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


def _hold(log_dir: str, limit: float) -> int:
    try:
        handle = _open(log_dir)
    except OSError as error:
        print(f"ОТКАЗ: файл замка очереди слияния не открыт: {error}", flush=True)
        return 1
    try:
        started, told = time.monotonic(), False
        while not _flock_nb(handle):
            if not told:
                told = True
                print("занято", flush=True)
            if time.monotonic() - started > limit:
                print(f"ОТКАЗ: очередь слияния занята дольше {limit:g} с — публикация не начата", flush=True)
                return 1
            time.sleep(STEP)
        print("взят", flush=True)
        sys.stdin.read()
        return 0
    finally:
        handle.close()


def main(argv: list) -> int:
    if len(argv) == 3 and argv[0] == "hold":
        return _hold(argv[1], float(argv[2]))
    if len(argv) == 2 and argv[0] == "who":
        pids = holders(argv[1])
        print("держатель " + ", ".join(map(str, pids)) if pids else "свободен")
        return 0
    if len(argv) == 2 and argv[0] == "path":
        print(path(argv[1]))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
