# Часть scripts/remote-run.py: ожидание итога, приём и сверка архива.
# Исполняется в пространстве имён remote-run.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции клиента в пробе видна каждой части.


# Потолок ожидания итога: чуть выше самой долгой ступени (типовая — 5400 с) с запасом на очередь
# мест runner. Ключ RUNNER_WAIT_SEC занят иным смыслом (паспорт машины), поэтому свой — из окружения.
RESULT_WAIT_SEC = 7200
OVERRUN_KEY = "runner-entry:overrun"


def report_overrun(run_id: str, seconds: float, ceiling: float) -> None:
    """Превышение срока — сигнал, не обрыв (слово владельца 15.12): строка в журнал runner и тревога,
    чтобы кто-то понял почему. Ключ тревоги один на все прогоны: повтор — строка журнала, не карточка."""
    emit_runner("runner.overrun", "ok", {"id": run_id, "секунд": round(seconds), "потолок_с": ceiling})
    alert("--key", OVERRUN_KEY, "--watcher", "runner-entry",
          "--title", "Прогон на runner идёт дольше потолка ожидания",
          "--text", f"Прогон {run_id} отвечает «идёт» {round(seconds)} с при потолке {ceiling:g} с "
                    "(HARNESS_RUNNER_WAIT_SEC). Работа не снята и ждёт итога: понять, почему долго "
                    "(места runner, поезд, ступень), и решить.")


def wait_for_result(d: Door, run_id: str) -> None:
    """Ждать итог. Снимает прогон только потеря связи: опрос молчит дольше RUNNER_LOST_SEC. «Идёт» за
    потолком HARNESS_RUNNER_WAIT_SEC — превышение: сигнал один раз, ожидание дальше. Признака хода у
    входа нет (состояние — только «идёт»/«готов»/«нет такого»), поэтому зависшее «идёт» не отличить
    от долгой работы — его ловит тревога превышения, а не обрыв."""
    poll = number(d.values, "RUNNER_POLL_SEC", 15)
    lost = number(d.values, "RUNNER_LOST_SEC", 300)
    ceiling = number(os.environ, "HARNESS_RUNNER_WAIT_SEC", RESULT_WAIT_SEC)
    started = time.monotonic()
    silent_since = None
    overrun = False
    while True:
        waited = time.monotonic() - started
        if not overrun and waited > ceiling:
            overrun = True
            report_overrun(run_id, waited, ceiling)
        answer = run_state(d, run_id)
        if answer == "готов":
            return
        if answer == "нет такого":
            raise Unavailable("итог runner битый: прогон исчез на runner")
        if answer == "идёт":
            silent_since = None
        else:
            silent_since = silent_since or time.monotonic()
            if time.monotonic() - silent_since > lost:
                cancel(d, run_id)
                raise Unavailable("связь потеряна на прогоне")
        time.sleep(poll)


def result_limit(d: Door) -> int:
    return number(d.values, "RUNNER_RESULT_MAX_MB", 200) * 2**20


def fetch_result(d: Door, run_id: str) -> bytes:
    limit = result_limit(d)
    proc = subprocess.Popen(ssh_argv(d, f"итог {run_id}"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    watchdog = threading.Timer(RESULT_READ_TIMEOUT_SEC, proc.kill)
    watchdog.start()
    try:
        data = proc.stdout.read(limit + 1)
        if len(data) > limit:
            proc.kill()
            raise Unavailable(f"итог runner битый: больше {limit // 2**20} МБ")
    finally:
        watchdog.cancel()
        proc.stdout.close()
        proc.wait()
    if proc.returncode:
        raise Unavailable(f"итог runner битый: вход не отдал итог (код {proc.returncode})")
    return data


def refuse_unsafe_members(tar: tarfile.TarFile, limit: int) -> None:
    """Отказ ДО распаковки: filter="data" пропускает ссылки внутрь каталога, а их в итоге быть не должно."""
    total = 0
    for member in tar.getmembers():
        if member.name.startswith("/") or ".." in PurePosixPath(member.name).parts:
            raise Unavailable(f"итог runner битый: путь {member.name!r}")
        if not (member.isfile() or member.isdir()):
            raise Unavailable(f"итог runner битый: запись {member.name!r} — ссылка или не файл")
        total += member.size
    if total > limit:
        raise Unavailable(f"итог runner битый: распакованный размер больше {limit // 2**20} МБ")


def unpack_result(d: Door, data: bytes, dest: Path) -> None:
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            refuse_unsafe_members(tar, result_limit(d))
            tar.extractall(dest, filter="data")
    except (tarfile.TarError, OSError) as why:
        raise Unavailable(f"итог runner битый: архив не разобран ({why})") from None


def read_summary(folder: Path, sent: dict) -> dict:
    try:
        summary = json.loads((folder / "итог.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Unavailable("итог runner битый: нет итог.json или он не JSON") from None
    if not isinstance(summary, dict):
        raise Unavailable("итог runner битый: итог.json не объект")
    for key in ("id", "основа", "предмет"):
        if summary.get(key) != sent[key]:
            raise Unavailable(f"итог runner битый: {key} итога не равна отправленной")
    return summary


def receive_result(d: Door, sent: dict, out_dir: Path) -> dict:
    data = fetch_result(d, sent["id"])
    with tempfile.TemporaryDirectory(prefix="mq-runner-") as tmp:
        unpack_result(d, data, Path(tmp))
        summary = read_summary(Path(tmp), sent)
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(tmp, out_dir, dirs_exist_ok=True)
    return summary
