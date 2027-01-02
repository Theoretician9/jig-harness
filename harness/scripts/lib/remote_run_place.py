# Часть scripts/remote-run.py: место на runner: очередь, чужие и осиротевшие задания, снятие.
# Исполняется в пространстве имён remote-run.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции клиента в пробе видна каждой части.


def pending_dir(d: Door) -> Path:
    return d.state_dir / "runner" / "идут"


PROBE, GATES, BACKGROUND = "проба", "ворота", "фон"  # содержимое идут/<id>: чьё задание


def owner_of(req: Request) -> str:
    """Дерево называют только пробы и мутации; типовая поезда — тоже вид «пробы», но без дерева."""
    return PROBE if req.tree else BACKGROUND if req.background else GATES


TRAIN_LOCK = "release-train-day.lock"  # DAY_LOCK в release-train.py


def train_running(d: Door) -> bool:
    """Замок хода занят. Читается /proc/locks, а не взятием: взявший на миг сорвал бы заход поезда."""
    lock = log_root(d) / TRAIN_LOCK
    return lock.exists() and bool(layout_lock.holder_pids(
        Path("/proc/locks").read_text(encoding="utf-8"), layout_lock.lock_key(str(lock))))


def running_jobs(d: Door) -> tuple[int, int]:
    """Задания с живым клиентом: (проб, ворот). Пустой файл пишет клиент из дерева помощника старше
    этой метки — тоже проба. Фон (недельный прогон, одна дорожка) не в счёт: он уступает и мест помощникам не убавляет."""
    owners = []
    for path in pending_dir(d).iterdir():
        if not orphan(path.name):
            with contextlib.suppress(FileNotFoundError):  # прогон закончился между списком и чтением
                owners.append(path.read_text(encoding="utf-8"))
    gates = owners.count(GATES)
    return len(owners) - gates - owners.count(BACKGROUND), gates


TICKET_SILENT_SEC = 90  # вшестеро дольше шага опроса: замолчавший ушёл на здешнее место


TICKET_NAME = re.compile(r"[01]-\d+-\d+", re.ASCII)


def line_ahead(line: Path, ticket: Path) -> int:
    """Сколько живых ждущих стоит раньше билета. Мёртвые и замолчавшие билеты убираются, прочие файлы
    пропускаются: чужое не трогаем, а называет его report_aliens."""
    def order(path: Path) -> tuple[int, int]:
        rank, came, _pid = path.name.split("-")
        return int(rank), int(came)

    ahead = 0
    for path in line.iterdir():
        if path == ticket or not TICKET_NAME.fullmatch(path.name):
            continue
        try:
            silent = time.time() - path.stat().st_mtime
        except FileNotFoundError:
            continue  # ждущий ушёл, пока считали
        if not pid_alive(int(path.name.rsplit("-", 1)[1])) or silent > TICKET_SILENT_SEC:
            path.unlink(missing_ok=True)
            continue
        ahead += order(path) < order(ticket)
    return ahead


def report_aliens(line: Path) -> None:
    """Раз на прогон, а не на вопрос: опрос каждые 15 с засыпал бы журнал."""
    aliens = sorted(path.name for path in line.iterdir() if not TICKET_NAME.fullmatch(path.name))
    if aliens:
        emit_runner("runner.line-alien", "skipped", {"каталог": str(line), "файлы": aliens})


def take_probe_place(d: Door, run_id: str, place: Place = Place()) -> float:
    """Записать идут/<id> пробы, если предел оставляет ей место после пришедших раньше; иначе ждать.
    Возврат — сколько секунд ждала. Счёт и запись — под одним замком: две пробы разом не займут
    последнее место обе. Билет назвавшего себя (--билет) остаётся и после отказа: он спросит снова."""
    limits = runner_conf()["пробы_разом"]
    wait = number(d.values, "RUNNER_WAIT_SEC", 120) if place.wait is None else place.wait
    came = place.came or time.time_ns()
    line = d.state_dir / "runner" / "очередь"
    line.mkdir(parents=True, exist_ok=True)
    ticket = line / f"{0 if place.first else 1}-{came}-{place.pid or os.getpid()}"
    deadline = time.monotonic() + wait
    pending_dir(d).mkdir(parents=True, exist_ok=True)
    while True:
        with open(d.state_dir / "runner" / "пробы.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            probes, gates = running_jobs(d)
            train = train_running(d)
            limit = limits["рядом_с_воротами" if train or gates else "без_ворот"]
            ticket.touch()
            if probes + line_ahead(line, ticket) < limit:
                (pending_dir(d) / run_id).write_text(PROBE, encoding="utf-8")
                ticket.unlink()
                report_aliens(line)
                return (time.time_ns() - came) / 1e9
        left = deadline - time.monotonic()
        if wait == 0:
            if not place.pid:  # назвавший себя спросит снова, прочий ушёл совсем
                ticket.unlink(missing_ok=True)
            raise PlaceBusy(f"проб в работе уже {probes}, предел {limit}")
        if left <= 0:
            ticket.unlink(missing_ok=True)
            report_place("skipped", PROBE, (time.time_ns() - came) / 1e9, place)
            if train:
                raise TrainRunning(f"нет места за {wait} с: едет поезд, проб в работе уже {probes}")
            raise Unavailable(f"нет места за {wait} с: проб в работе уже {probes}, предел {limit}")
        time.sleep(min(left, number(d.values, "RUNNER_POLL_SEC", 15)))
        cancel_orphans(d)  # клиент умер, пока ждём: его задание на runner ещё идёт


def report_place(outcome: str, owner: str, waited: float, place: Place) -> None:
    emit_runner("runner.place", outcome, {"кто": owner, "ждал_с": round(waited, 1), "вне_очереди": place.first})


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def orphan(run_id: str) -> bool:
    """Клиент прогона (pid в id) здесь не жив."""
    parts = run_id.rsplit("-", 2)
    return len(parts) == 3 and parts[1].isdigit() and not pid_alive(int(parts[1]))


def cancel(d: Door, run_id: str) -> None:
    """Снять прогон на runner. Файл идут/<id> снимается, только если прогона там больше нет. Код 1 — нет
    юнита, но задание может ещё ждать места: стёртый файл оставил бы его идти до потолка без хозяина."""
    done = ssh_call(d, f"отменить {run_id}", timeout=number(d.values, "RUNNER_SSH_TIMEOUT_SEC", 10))
    if done is None or done.returncode not in (0, 1):
        return
    if done.returncode == 0 or run_state(d, run_id) in ("готов", "нет такого"):
        (pending_dir(d) / run_id).unlink(missing_ok=True)


def cancel_own(d: Door) -> None:
    where = pending_dir(d)
    for name in os.listdir(where) if where.is_dir() else []:
        if name.split("-")[-2:-1] == [str(os.getpid())]:
            cancel(d, name)


def orphans(d: Door) -> list[str]:
    where = pending_dir(d)
    return [name for name in sorted(os.listdir(where)) if orphan(name)] if where.is_dir() else []


def cancel_orphans(d: Door) -> None:
    """Сироты: id, чей pid здесь не жив, — отменить на runner. Каждый запуск, кроме `готов`."""
    for name in orphans(d):
        cancel(d, name)


def run_state(d: Door, run_id: str) -> str | None:
    """«идёт» / «готов» / «нет такого»; None — вход не ответил."""
    done = ssh_call(d, f"состояние {run_id}", timeout=number(d.values, "RUNNER_SSH_TIMEOUT_SEC", 10))
    return done.stdout.strip() if done is not None and done.returncode == 0 else None
