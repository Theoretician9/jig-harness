# Часть harness/demons/speed_mode.py: замер сервера — ядра, ожидание диска, память, диск, идущий выкат.
# Исполняется в пространстве имён speed_mode.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ───────────────────────── замер и факты ─────────────────────────

def proc_dir() -> Path:
    return Path(os.environ.get("SPEED_PROC_DIR") or "/proc")


def disk_used_pct() -> float:
    if stand := os.environ.get("SPEED_DISK_PCT"):
        return float(stand)
    stat = os.statvfs("/")
    used = stat.f_blocks - stat.f_bfree
    return 100.0 * used / (used + stat.f_bavail) if used + stat.f_bavail else 0.0


def read_meminfo(proc: Path) -> dict:
    try:
        text = (proc / "meminfo").read_text(encoding="utf-8")
    except OSError:
        return {}
    return {name: float(rest.split()[0]) for name, _, rest in
            (line.partition(":") for line in text.splitlines()) if rest.split()}


def read_pressure(proc: Path):
    try:
        for field in (proc / "pressure" / "cpu").read_text(encoding="utf-8").splitlines()[0].split():
            if field.startswith("avg300="):
                return float(field[7:])
    except (OSError, ValueError, IndexError):
        pass
    return None


def rounded(value):
    return None if value is None else round(value, 1)


def available_cores() -> int:
    """Ядра, на которых могут работать процессы судьи: cpuset cgroup уже числа строк cpuN."""
    forced = os.environ.get("SPEED_AFFINITY")
    return int(forced) if forced else len(os.sched_getaffinity(0))


def cpu_shares(prev_cpu, cpu: dict) -> dict:
    """Доли занятости, ожидания диска и кражи за интервал между снимками; None — интервала нет.

    Занятость — всё, кроме idle и iowait (кража входит): loadavg считает очередь коротких
    процессов и на живой машине врёт о загрузке в разы."""
    unknown = {"busy": None, "iowait": None, "steal": None}
    if not prev_cpu or not all(key in prev_cpu for key in cpu):
        return unknown
    delta = {key: cpu[key] - prev_cpu[key] for key in cpu}
    if delta["всего"] <= 0 or min(delta.values()) < 0:
        return unknown
    total = delta["всего"]
    return {"busy": 100.0 * (total - delta["idle"] - delta["iowait"]) / total,
            "iowait": 100.0 * delta["iowait"] / total, "steal": 100.0 * delta["steal"] / total}


def measure(prev_cpu) -> dict:
    proc = proc_dir()
    try:
        load5 = float((proc / "loadavg").read_text(encoding="utf-8").split()[1])
        stat_lines = (proc / "stat").read_text(encoding="utf-8").splitlines()
        fields = [int(x) for x in stat_lines[0].split()[1:9]]
    except (OSError, ValueError, IndexError) as exc:
        raise MeasureError(f"замер не прочитан: {exc}") from exc
    # Ядра считаем по /proc/stat, а не os.cpu_count(): так их подменяет стенд.
    cores = sum(1 for line in stat_lines if line.startswith("cpu") and line[3:4].isdigit())
    if cores < 1:
        raise MeasureError("в stat нет строк cpuN")
    cpu = {"steal": fields[7], "всего": sum(fields), "idle": fields[3], "iowait": fields[4]}
    shares = cpu_shares(prev_cpu, cpu)
    mem = read_meminfo(proc)
    free_pct = 100.0 * mem["MemAvailable"] / mem["MemTotal"] if mem.get("MemTotal") else None
    swap_pct = (100.0 * (mem["SwapTotal"] - mem["SwapFree"]) / mem["SwapTotal"]
                if mem.get("SwapTotal") else 0.0)
    available = available_cores()
    return {"raw": {"load": load5 / cores, **shares, "free": free_pct,
                    "swap": swap_pct, "disk": disk_used_pct()},
            "state": {"нагрузка_на_ядро": round(load5 / cores, 2), "занято_pct": rounded(shares["busy"]),
                      "ожидание_диска_pct": rounded(shares["iowait"]), "кража_pct": rounded(shares["steal"]),
                      "память_pct": None if free_pct is None else round(free_pct, 1),
                      "своп_pct": round(swap_pct, 1), "давление_cpu_300": read_pressure(proc),
                      "диск_pct": round(disk_used_pct(), 1), "ядер": cores,
                      **({"ядер_доступно": available} if available < cores else {})},
            "cpu": cpu}


def deploy_running() -> bool:
    """Выкат по занятости лока БЕЗ захвата: stat лока и его inode в locks; файл не открывается."""
    lock = Path(config.log_dir()) / "locks" / "deploy.lock"
    try:
        inode = str(os.stat(lock).st_ino)
        text = (proc_dir() / "locks").read_text(encoding="utf-8")
    except OSError:
        return False
    for line in text.splitlines():
        parts = line.split()
        if "FLOCK" in parts and any(p.count(":") == 2 and p.rsplit(":", 1)[1] == inode for p in parts):
            return True
    return False
