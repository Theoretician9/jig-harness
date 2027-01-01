# Часть scripts/merge-queue.py: состояние прогона: отказы, отчёт, корни и ключи, часы шагов, вывод.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def outcome_of(code: int) -> str:
    return "ok" if code == 0 else "error"


class Stop(Exception):
    """Прогон кончен с кодом; текст — что сказать человеку."""

    def __init__(self, code: int, message: str = "", files: list | None = None,
                 rebuilt: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.files = files or []
        self.rebuilt = rebuilt or {}  # {собранный документ: генератор} — конфликт, который снимет очередь


class IndexBusy(Stop):
    """Замок индекса основного дерева пережил ожидание слияния: отказ, а заявка остаётся лежать."""


class PackYields(Exception):
    """Пачка прекращена посреди ворот: выпуск ждёт замок, встала срочная заявка (ctx.cut_for) или
    поезд ждёт второй сервер (ctx.cut_by_train)."""


class MapLockBusy(Exception):
    """Лок карты не дан и на последнем повторе: пачка не виновата, заявки — назад в очередь."""


def release_waits(ctx: Context) -> bool:
    try:
        os.kill(int((ctx.queue_dir / RELEASE_SIGN).read_text().split()[0]), 0)
    except (OSError, ValueError, IndexError):
        return False
    return True


def urgent_waits(ctx: Context) -> bool:
    """Идущую пачку пора прервать ради срочной заявки (знак кладёт raise_urgent). Спрашивают
    подготовка и ворота, поэтому перенос в master и пакет не прерываются. Ответ «да» держится до конца пачки: два
    прогона спекулятивной пачки обязаны услышать одно и то же."""
    if not ctx.cut_for and time.monotonic() < ctx.cut_until:
        try:
            name = (ctx.queue_dir / URGENT_SIGN).read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        if name and (ctx.queue_dir / "заявки" / name).exists():
            ctx.cut_for = name
    return bool(ctx.cut_for)


def start_cut_window(ctx: Context) -> None:
    """Ворота пачки начались: отсюда её возраст, до которого её прерывает срочная. Следующие круги срок не продлевают."""
    if ctx.cut_until == float("inf"):
        ctx.cut_until = time.monotonic() + ctx.urgent_cut_seconds


def train_waits(ctx: Context) -> bool:
    """Поезд ждёт сервер дольше предела: идущей пачке осталось не «немного», пора уступить (enter_turn)."""
    if ctx.turn and ctx.turn_yields and server_turn.held_seconds(ctx.log_dir, server_turn.TRAIN) >= ctx.turn_limit:
        ctx.cut_by_train = True
    return ctx.cut_by_train


def must_yield(ctx: Context) -> bool:
    return release_waits(ctx) or urgent_waits(ctx) or train_waits(ctx)


def yield_to_release(ctx: Context) -> None:
    """Пачка с красной веткой делит себя часами, пачки идут подряд — выпуск ждал бы замок дольше
    своего предела. Уступаем и ему, и срочной заявке: между прогонами и посреди них."""
    if must_yield(ctx):
        raise PackYields()


class Report:
    """Объект --json: тот же, что уходит в журнал."""

    def __init__(self, target: str, tidy: bool = False):
        # Уборка — не слияние: её «слито» commit-friction счёл бы итогом очереди.
        self.success = "убрано" if tidy else RESULTS[0]
        self.fields = {"код": 0, "итог": RESULTS[0], "ветка": target, "sha_до": "", "sha_после": "",
                       "файлов": 0, "пакет_файлов": 0, "ожидание_с": 0.0, "ворота_с": None,
                       "повторов": 0, "повторов_без_ворот": 0, "повторов_без_выбора": 0,
                       "повторы_с": 0.0, "выбор": [], "выбор_с": None, "тяжёлых_с": None, "дерево": "", "конфликт": [], "пересоберёт": [], "мешают": [], "оставлено": [], "красные": [],
                       "красны_на_master": [],
                       # Что выбор назвал зелёным и на каком дереве его судили (поезд: train_journal.py reuse).
                       "зелёные": [], "судили_дерево": "",
                       # Коммит пакета, с которым судили ворота, и файлы, которыми пакет разошёлся с ним после слияния.
                       "пакет_судили": "", "пакет_разошёлся": [],
                       "ключи_машины": [], "пересобрано": [], "не_перенесено": []}

    def finish(self, code: int) -> dict:
        self.fields.update(код=code, итог=self.success if code == 0 else RESULTS[code])
        return self.fields


class PackageAt(NamedTuple):
    """Пакет, который видит судья среза: репозиторий и коммит (пусто — его HEAD)."""
    repo: Path
    sha: str = ""


def batch_floor(values: dict, ceiling: int) -> int:
    """Нижний предел размера пачки; ключ выше потолка — потолок."""
    return min(int(values.get("MERGE_QUEUE_BATCH_MIN") or 4), ceiling)


class Context:
    """Корни и ключи из конфига, не из cwd: копия скрипта в дереве помощника или в пакете
    иначе слила бы в чужой проект."""

    def __init__(self):
        self.project = Path(config.конфиг()["PROJECT_DIR"])
        self.package = config.katalog_paketa()
        self.log_dir = Path(config.log_dir())
        values = config.конфиг(config.путь_harness_conf())
        self.retries = int(values.get("MERGE_QUEUE_RETRIES") or 3)
        self.batch_max = int(values.get("MERGE_QUEUE_BATCH_MAX") or 12)
        self.batch_min = batch_floor(values, self.batch_max)
        # Лок карты держат и демоны (строитель проверок — агента до 15 мин), и писатели на время
        # своей правки; ожидание — то же, что у обёртки коммита за замком дерева.
        self.map_lock_wait = float(values.get("COMMIT_LOCK_WAIT_SEC") or 300)
        # Живой коммит основного дерева держит index.lock весь pre-commit; предел — как у обёртки коммита.
        self.index_lock_wait = float(values.get("GIT_COMMIT_LOCK_WAIT_S") or 900)
        self.return_limit = int(values.get("MERGE_QUEUE_RETURN_LIMIT") or 3)
        self.blameless_ttl = float(values.get("MERGE_QUEUE_BLAMELESS_TTL_H") or 24) * HOUR_SECONDS
        # Часов красного master до тревоги «долго»: эпизод считается от первого держания.
        self.master_red_alarm = float(values.get("MERGE_QUEUE_MASTER_RED_ALARM_H") or 2) * HOUR_SECONDS
        self.master_memory_ttl = float(values.get("MERGE_QUEUE_MASTER_MEMORY_TTL_H") or 6) * HOUR_SECONDS
        # Минут идущей пачки без итога до тревоги дежурного; "0" — тревога выключена.
        self.stall_minutes = float(values.get("MERGE_QUEUE_STALL_MIN") or 60)
        # Минут без слияния при отказах и ждущих заявках до тревоги о простое; "0" — выключена.
        self.drought_minutes = float(values.get("MERGE_QUEUE_DROUGHT_MIN") or 40)
        # Секунд, сколько дежурный ждёт итог alert-task.py; дальше зов доходит сам, без него.
        self.alert_wait = float(values.get("MERGE_QUEUE_ALERT_WAIT_SEC") or 120)
        self.wait_seconds = (float(values.get("MERGE_QUEUE_WAIT_MIN") or 30)
                             + 2 * selection_ceiling(self.project)) * 60
        self.idle_seconds = float(values.get("WORKTREE_IDLE_H") or 6) * HOUR_SECONDS
        # Перенос ветки, отказанной конфликтом, в rb-ветку; "0" — как раньше, ветка остаётся помощнику.
        self.conflict_rebase = values.get("MERGE_QUEUE_CONFLICT_REBASE") != "0"
        # Предпроверка подачи (конфликт, карта, трейлер, тексты мутаций) до заявки; "0" — без неё.
        self.presubmit = values.get("MERGE_QUEUE_PRESUBMIT") != "0"
        self.judge_seconds = float(values.get("MERGE_QUEUE_PRESUBMIT_JUDGE_S") or 300)
        # Быстрая проверка выбора — не дольше стольких секунд по журналу ("0" — предпроверка их не гонит),
        # а все вместе — не дольше общего потолка.
        self.quick_seconds = float(values.get("MERGE_QUEUE_PRESUBMIT_QUICK_S") or 10)
        self.quick_total = float(values.get("MERGE_QUEUE_PRESUBMIT_QUICK_TOTAL_S") or 60)
        self.abandoned_hours, self.abandoned_window = abandoned.settings(values)
        self.mq_dir = self.project / ".claude" / "worktrees"
        self.queue_dir = self.log_dir / "merge-queue"
        # Ключи runner здесь только для решения «звать ли клиент»: назвать другой адрес они не могут,
        # дверь и адрес клиент берёт из паспорта машины сам (закрыта — молча код 10).
        self.read_runner_keys(values)
        self.read_pack_keys(values)
        self.gates_timeout = int(values.get("GATES_RUN_TIMEOUT_SEC") or 5400)
        # Кто судит выбор: «slice» — judge-slice.sh (срез и вид пакета, как у поезда), «legacy» — прежний вызов.
        self.judge = values.get("MQ_JUDGE") or "slice"
        # Спекулятивная пачка (Ф4.3): красная пачка делится на двух местах сразу, хвост за виновной
        # судится поверх зелёной головы в той же пачке. Только локальные ворота: на runner — по-старому.
        self.speculative_key = values.get("MQ_SPECULATIVE") == "1"
        self.heavy_slots = int(values.get("HEAVY_SLOTS") or 4)
        self.slot_package = PackageAt(self.package) if self.judge == "slice" else None
        # {дерево: пакет, с которым его судили} — с ним пакет сверяется после слияния.
        self.judged_packages: dict[str, str] = {}
        # Коммиты записей писателей, сделанные самой очередью: сдвиг master только ими — не
        # «master уходит», повтор пачки не тратится (17.12: три коммита карты съели 8 повторов).
        self.own_commits: set[str] = set()
        # Пути этих коммитов, которых общий индекс ещё не знает: он был занят.
        self.unindexed: set[str] = set()
        # До какого мига идущую пачку можно прервать ради срочной (mark_pack, start_cut_window) и ради какой прервана.
        self.cut_until, self.cut_for = 0.0, ""
        # Ход второго сервера: взятый замок, когда взят и сколько ждали; уступает ли пачка поезду и уступила ли;
        # пачка со срочной поезда не ждёт (ставит mark_pack).
        self.turn, self.turn_waited, self.turn_yields, self.cut_by_train, self.turn_urgent = None, 0.0, False, False, False

    @property
    def speculative(self) -> bool:
        return self.speculative_key and not self.runner_address

    def read_runner_keys(self, values: dict) -> None:
        self.runner_address = values.get("REMOTE_RUNNER", "")
        self.runner_kinds = values.get("RUNNER_KINDS", "").split()
        self.runner_shadow = values.get("RUNNER_SHADOW", "").split()
        # Ключа нет в паспорте машины — доля по умолчанию; пустое значение — доли нет.
        self.turn_limit = server_turn.limit_seconds(values)
        self.runner_jobs_in_release = values.get("RUNNER_QUEUE_GATES_JOBS_IN_RELEASE", "2")

    def refresh_runner_keys(self) -> None:
        """Слиятель живёт часами, а владелец правит harness.conf (в том числе кнопкой панели):
        ключи, от которых зависит, где судятся ворота пачки, читаются заново на входе в каждую."""
        self.read_runner_keys(config.конфиг(config.путь_harness_conf()))


    def read_pack_keys(self, values: dict) -> None:
        self.pack_registries = PACK_REGISTRIES if values.get("MERGE_QUEUE_PACK_REGISTRIES") != "0" else ()
        # Пачку моложе стольких секунд прерывает срочная заявка; "0" — не прерывает никакую.
        self.urgent_cut_seconds = float(values.get("MERGE_QUEUE_URGENT_CUT_MIN") or 8) * 60

    def refresh_pack_keys(self) -> None:
        """До забора, один раз на пачку: забор и сборка цепочки обязаны видеть одно значение."""
        self.read_pack_keys(config.конфиг(config.путь_harness_conf()))


OUT = sys.stdout


# Вывод шага — у каждого потока свой буфер: два прогона ворот спекулятивной пачки идут вместе.
_local = threading.local()
# Общее состояние двух потоков: пульс и круги пачки, память о красных master, деревья git.
STATE_LOCK = threading.Lock()
TREE_LOCK = threading.Lock()
_tree_numbers = itertools.count(1)


class StepClock:
    """Секунды шагов одной пачки. Вложенный шаг из внешнего вычтен, поэтому сумма не больше целого;
    спекулятивные прогоны идут на двух потоках, их секунды складываются."""

    def __init__(self):
        self.started, self.seconds = time.monotonic(), {}

    def snapshot(self) -> dict:
        with STATE_LOCK:
            steps = {name: round(spent, 1) for name, spent in self.seconds.items()}
        return {**steps, "всего": round(time.monotonic() - self.started, 1)}


_clock = StepClock()


def restart_clock() -> None:
    global _clock
    _clock = StepClock()


@contextlib.contextmanager
def timed(step: str):
    """Время шага — в часы пачки: блоком with или декоратором."""
    outer, _local.inner = getattr(_local, "inner", 0.0), 0.0
    started = time.monotonic()
    try:
        yield
    finally:
        spent = time.monotonic() - started
        with STATE_LOCK:
            _clock.seconds[step] = _clock.seconds.get(step, 0.0) + spent - _local.inner
        _local.inner = outer + spent


def cancelled() -> bool:
    """Соседний прогон спекулятивной пачки упал или выпуск ждёт: этот прогон гасится."""
    event = getattr(_local, "cancel", None)
    return event is not None and event.is_set()


def kill_tree(proc: subprocess.Popen) -> None:
    """Снять прогон со всеми потомками: timeout уводит проверку в свою группу, и сигнал группе её не находит.
    Каждый сперва остановлен — новых детей не родит и исхода снятой проверки в кэш не запишет."""
    doomed = [proc.pid]
    for pid in doomed:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGSTOP)
            for task in Path(f"/proc/{pid}/task").iterdir():
                doomed += [int(child) for child in (task / "children").read_text().split()]
    for pid in doomed:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
    with contextlib.suppress(OSError):    # осиротевшие раньше в дереве не видны, но группа у них прежняя
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


def say(text: str) -> None:
    buffer = getattr(_local, "buf", None)
    print(text, file=OUT if buffer is None else buffer)
