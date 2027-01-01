# Часть scripts/check-typical-copy.py: запуск шагов: время, ход, обрыв зависшего.
# Исполняется в пространстве имён check-typical-copy.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции замка в пробе видна каждой части.


class Hung(subprocess.SubprocessError):
    """Шаг стенда завис: нет вывода и роста журналов дольше TYPICAL_COPY_HANG_MIN."""


STEPS: list = []  # (шаг, секунды) текущего стенда — по порядку
CURRENT_STEP = ["подготовка"]


@contextlib.contextmanager
def step(name: str):
    """Шаг стенда: его имя называет зависание, его секунды — строка итога."""
    CURRENT_STEP[0], started = name, time.monotonic()
    try:
        yield
    finally:
        STEPS.append((name, time.monotonic() - started))


def progress(files: tuple, watch: Path | None) -> int:
    """Мера хода: байты вывода шага и журналов стенда. Не растёт — шаг молчит."""
    total = sum(os.fstat(f.fileno()).st_size for f in files)
    if watch is not None and watch.is_dir():
        total += sum(path.stat().st_size for path in watch.rglob("*") if path.is_file())
    return total


def run(command: list, env: dict, cwd=None, watch: Path | None = None) -> subprocess.CompletedProcess:
    """Команда шага до конца, как бы долго она ни шла; обрыв — только зависание (Hung)."""
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        proc = subprocess.Popen(command, env=env, cwd=cwd, stdout=out, stderr=err, text=True,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        seen, still = progress((out, err), watch), time.monotonic()
        pulsed = still
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=POLL_SEC)
            if proc.poll() is not None:
                break
            now = progress((out, err), watch)
            if now != seen:
                seen, still = now, time.monotonic()
                if still - pulsed >= PULSE_SEC:
                    print(f"{PULSE_LINE}{CURRENT_STEP[0]}», журналы растут", flush=True)
                    pulsed = still
            elif time.monotonic() - still > hang_seconds():
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise Hung(f"завис на шаге «{CURRENT_STEP[0]}»: нет вывода и роста журналов "
                           f"{hang_seconds() / 60:g} мин (ключ TYPICAL_COPY_HANG_MIN) — "
                           f"{' '.join(str(part) for part in command[:3])}")
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(command, proc.returncode, out.read(), err.read())


def step_lines(steps: list, total: float, limit: int) -> list:
    """Секунды каждого шага и — за сроком — строка превышения с самым долгим шагом."""
    lines = [f"{STEP_LINE}{name}» — {round(sec)} с" for name, sec in steps]
    if steps and total > limit:
        name, sec = max(steps, key=lambda item: item[1])
        lines.append(f"{OVERRUN_LINE}всего {round(total)} с при сроке {limit} с (ключ TYPICAL_COPY_TIMEOUT_SEC); "
                     f"дольше всех — шаг «{name}» {round(sec)} с")
    return lines


def git(where: Path, *args) -> str:
    return subprocess.run(["git", "-C", str(where), "-c", "user.name=typical-copy",
                           "-c", "user.email=typical-copy@stand", *args],
                          check=True, capture_output=True, text=True, timeout=STEP_TIMEOUT).stdout.strip()


def git_answer(where: Path, *args) -> str | None:
    """Ответ git или None, если git отказал: вопрос к истории сборки, а не действие."""
    done = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True,
                          timeout=STEP_TIMEOUT, stdin=subprocess.DEVNULL)
    return done.stdout.strip() if done.returncode == 0 else None


def tool(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def promote_base(logs: Path) -> None:
    """Строка итога режима «выборка» с id прогона → такая же ночная («всё»): основа update.py.
    Нет такой строки — стенд не собрался (RuntimeError)."""
    table = logs / "ворота-итог.jsonl"
    rows = [json.loads(line) for line in table.read_text(encoding="utf-8").splitlines() if line.strip()] if table.is_file() else []
    found = [row for row in rows if row.get("режим") == "выборка" and row.get("прогон")]
    if not found:
        raise RuntimeError("итог прогона основы не прочитан: нет строки режима «выборка» с прогоном")
    # Журнал стенда, не боевой: переписывается целиком, а не дописывается в чужой поток событий.
    table.write_text(table.read_text(encoding="utf-8")
                     + json.dumps({**found[-1], "режим": "всё"}, ensure_ascii=False) + "\n", encoding="utf-8")


def timing_lines(wall: float, calls: list, base_mode: str, total: float | None = None) -> list:
    """Итог меры времени: зовы gates.sh с секундами и стена до сообщения против цели «≤15 мин и без полных
    зовов». `total` — стена всего, с хвостом после сообщения; нет сообщения — wall и есть вся стена."""
    seconds = lambda value: int(value + 0.5)
    lines = [f"типовая копия: зов gates.sh {call['n']} ({'хвост после сообщения' if call.get('хвост') else call['фаза'] + ' раскладки'}): "
             f"{call['доводы'] or 'без доводов — полный'} — {seconds(call['сек'])} с" for call in calls]
    full = sum(1 for call in calls if call["полный"])
    met = seconds(wall) <= WALL_LIMIT and full == 0
    span = f"стена {seconds(wall)} с" if total is None else f"стена до сообщения {seconds(wall)} с, всего {seconds(total)} с"
    lines.append(f"типовая копия: мера (основа {base_mode}): {span}, зовов gates.sh {len(calls)}, "
                 f"полных {full} — ≤15 мин и 0 полных зовов: {'да' if met else 'нет'}")
    return lines


def select_checks():
    """Выбор проверок (select-checks.py рядом): единственный счёт «что тяжёлое» в gates.sh."""
    spec = importlib.util.spec_from_file_location("typical_copy_select", HERE / "select-checks.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module   # dataclass модуля ищет его в sys.modules
    spec.loader.exec_module(module)
    return module
