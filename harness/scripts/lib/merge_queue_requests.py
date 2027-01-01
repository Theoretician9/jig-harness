# Часть scripts/merge-queue.py: заявки: чтение, забор пачки, итог и возврат, сироты.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def list_names(directory: Path) -> list[str]:
    """Имена заявок по порядку подачи; недописанные `.tmp-*` читать нельзя."""
    try:
        return sorted(p.name for p in directory.iterdir() if not p.name.startswith(".tmp-"))
    except FileNotFoundError:
        return []


def write_json_atomic(target: Path, data) -> None:
    """Через временный файл и замену: читатель не увидит половину JSON."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    # errors="replace": вывод git читается с surrogateescape (см. git()), и байт вне UTF-8 в
    # диффе пакета доезжал до итога суррогатом — json.dump падал, слиятель умирал «вне шагов
    # ветки», и ВСЕ заявки возвращались кодом 6 (23.11 03:4x). Итог с «�» лучше отсутствующего.
    with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as handle:
        json.dump(data, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temp, 0o644)
    os.replace(temp, target)


def quarantine(ctx: Context, sub: str, name: str) -> None:
    """Битая заявка — улика, а не ошибка пачки: в битые/, убирает только человек."""
    target = ctx.queue_dir / "битые" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(ctx.queue_dir / sub / name, target)
    except FileNotFoundError:
        return
    events.emit(SRC, "mq.битая", "error", journal=MQ_JOURNAL, data={"файл": name, "где": sub})


def read_request(ctx: Context, sub: str, name: str) -> dict | None:
    """Заявка целиком; None — файла нет (взял другой) или он битый (унесён в битые/)."""
    try:
        body = json.loads((ctx.queue_dir / sub / name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        quarantine(ctx, sub, name)
        return None
    if not (isinstance(body, dict) and isinstance(body.get("ветка"), str)
            and isinstance(body.get("дерево"), str)):
        quarantine(ctx, sub, name)
        return None
    return body


def requested_at(request: dict) -> float:
    try:
        return dt.datetime.fromisoformat(request["подано"]).timestamp()
    except (KeyError, ValueError, TypeError):
        return time.time()


def queued_branches(ctx: Context) -> set[str]:
    """Ветки всех заявок заявки/ и взяты/: их деревья и ветки уборка не трогает."""
    found = set()
    for sub in ("заявки", "взяты"):
        for name in list_names(ctx.queue_dir / sub):
            request = read_request(ctx, sub, name)
            if request:
                found.add(request["ветка"])
    return found


def find_request(ctx: Context, branch: str) -> tuple[str, dict] | None:
    """Заявка этой ветки, если прежнюю подачу убили: вторую не пишем, ждём её итог."""
    for sub in ("заявки", "взяты", HELD):
        for name in list_names(ctx.queue_dir / sub):
            request = read_request(ctx, sub, name)
            if request and request["ветка"] == branch:
                return name, request
    return None


def locate(ctx: Context, name: str) -> str | None:
    """Где лежит заявка. Заявка только переезжает между каталогами, и пока подача обходит их,
    может проскользнуть мимо — поэтому «нигде» подтверждается повтором."""
    for _ in range(3):
        for sub in QUEUE_DIRS:
            if (ctx.queue_dir / sub / name).exists():
                return sub
        time.sleep(0.05)
    return None


# ───────────────────────────── слиятель: заявка в руках ─────────────────────────────

class Entry:
    """Заявка в руках слиятеля: всё, что о ней известно на пути «взята → итог»."""

    def __init__(self, ctx: Context, name: str, request: dict):
        self.name, self.request = name, request
        self.branch = request["ветка"]
        # Пустой путь — ветка без дерева; Path("") был бы «.», то есть cwd слиятеля.
        self.tree = {"path": Path(request["дерево"]) if request["дерево"] else None,
                     "branch": self.branch, "locked": False}
        self.report = Report(self.branch)
        if ctx.runner_address:
            self.report.fields["машина"] = "локально"
        self.out = io.StringIO()
        self.done = False
        claimed = time.time()
        self.report.fields["ожидание_с"] = round(max(0.0, claimed - requested_at(request)), 1)
        self.begin_attempt(rev(ctx.project, "master") or "")

    @property
    def orig(self) -> str | None:
        return self.request.get("orig_sha")

    def clone(self) -> "Entry":
        """Копия для предположительной цепочки: свои поля и вывод, чтобы сборка догадки не писала
        в заявку, пока вердикта по ней нет."""
        twin = copy.copy(self)
        twin.report = Report(self.branch)
        twin.report.fields = copy.deepcopy(self.report.fields)
        twin.out = io.StringIO()
        return twin

    def begin_attempt(self, base: str) -> None:
        """Новый круг пачки (master ушёл): всё, что считали на прошлом, — заново."""
        self.fate, self.stop, self.red_run = "chain", None, None
        self.tip = self.before = ""
        self.changes, self.carry, self.deleted = [], [], []
        self.report.fields.update(sha_до=base, sha_после=base, файлов=0, ворота_с=None, выбор=[],
                                  зелёные=[], судили_дерево="", выбор_с=None, тяжёлых_с=None, дерево="", пакет_судили="", конфликт=[], пересоберёт=[], мешают=[], пересобрано=[])
        for key in ("ворота", "конфликт_с"):
            self.report.fields.pop(key, None)
        self.out.seek(0)
        self.out.truncate()


@contextlib.contextmanager
def capture(buffer: io.StringIO):
    """Текст шага — в вывод ветки, а не слиятелю: итог отдаёт его той подаче, чья ветка."""
    saved = getattr(_local, "buf", None)
    _local.buf = buffer
    try:
        yield
    finally:
        _local.buf = saved


def crash_text() -> str:
    return "исключение на шагах ветки:\n" + "\n".join(traceback.format_exc().splitlines()[-12:])


def claim(ctx: Context, name: str, request: dict) -> Entry | None:
    """Забор: rename заявки/ → взяты/ атомарен; None — заявку успела отменить подача."""
    (ctx.queue_dir / "взяты").mkdir(parents=True, exist_ok=True)
    try:
        os.rename(ctx.queue_dir / "заявки" / name, ctx.queue_dir / "взяты" / name)
    except FileNotFoundError:
        return None
    request.update(слиятель=os.getpid(), orig_sha=rev(ctx.project, f"refs/heads/{request['ветка']}"))
    write_json_atomic(ctx.queue_dir / "взяты" / name, request)
    return Entry(ctx, name, request)


def batch_size_file(ctx: Context) -> Path:
    return ctx.queue_dir / "размер-пачки.json"


def batch_size(ctx: Context) -> int:
    """Без файла — потолок: первая красная пачка сама его срежет."""
    try:
        size = json.loads(batch_size_file(ctx).read_text(encoding="utf-8"))["размер"]
    except FileNotFoundError:
        size = ctx.batch_max
    return max(ctx.batch_min, min(size, ctx.batch_max))


def next_batch_size(size: int, result: "GateResult", stop: "Stop | None", floor: int, ceiling: int) -> int:
    """Размер по обстановке (владелец 29.11): вина ветки — вдвое меньше; ворота пачки зелёные и
    слито — на 2 больше; прочее — прежний. Отказы не ворот (выпали при сборке, отказ слияния) о
    размере ничего не говорят: резать за них — размер сидел на 3. Ключи
    MERGE_QUEUE_BATCH_MIN и MERGE_QUEUE_BATCH_MAX — только пределы: разделить красную пачку из
    четырёх дешевле, чем судить четыре ветки по одной."""
    if result.guilty:
        size //= 2
    elif result.green and not result.rest and stop is None:
        size += 2
    return max(floor, min(ceiling, size))


def union_paths(ctx: Context, paths: set[str]) -> set[str]:
    """Пути с merge=union по .gitattributes проекта: git сливает их без конфликта. Носитель —
    атрибуты, а не шаблоны здесь: новый union-файл не требует правки очереди."""
    if not paths:
        return set()
    proc = git(ctx.project, "check-attr", "-z", "merge", "--", *sorted(paths))
    fields = proc.stdout.split("\0") if proc.returncode == 0 else []
    return {fields[i] for i in range(0, len(fields) - 2, 3) if fields[i + 2] == "union"}


def pack_files(ctx: Context, branch: str, exempt: set[str]) -> set[str]:
    """Файлы ветки от её merge-base с master без exempt — путей, общих для любых веток пачки, —
    и без union-файлов. Сбой чтения — пусто: заявка берётся как раньше, а rebase и ворота
    скажут своё."""
    tip = f"refs/heads/{branch}"
    base = git_out(ctx.project, "merge-base", "master", tip)
    proc = git(ctx.project, "diff", "--name-only", "--no-renames", "-z", base, tip) if base else None
    if proc is None or proc.returncode:
        return set()
    files = {path for path in proc.stdout.split("\0") if path} - exempt
    return files - union_paths(ctx, files)


def rides_alone(request: dict) -> bool:
    """Пачка из одной: «одна» — вердикт нужен ей самой; «первой» — красный сосед задержал бы срочную
    разбором пачки на час."""
    return bool(request.get("одна") or request.get("первой"))


@timed("взятие")
def claim_pack(ctx: Context, pack: list | tuple = ()) -> list[Entry]:
    """До batch_size заявок по порядку имён; заявка из rides_alone идёт пачкой из одной. Заявки «первой»
    (срочные) — вперёд, сортировка устойчива: среди своих порядок подачи.
    Заявка с файлом, общим с уже взятыми, ждёт следующую пачку: за 24 ч 60 % отказов 1/7/4 были
    у соседей по общему файлу. Собранные документы не в счёт — их очередь пересобирает сама;
    карту тоже — её правит почти каждая ветка, и пачки выродились бы в одну (конфликт по карте
    остаётся кодом 1). Реестры ctx.pack_registries — тоже: соседей по ним сводит extend_chain.
    Первая берётся всегда, поэтому пропущенная начнёт следующую пачку.
    pack — пачка, что уже собрана и ждёт сервер: возвращаются подсевшие к ней, по тем же правилам.
    Срочная не подсаживается — она ждущую пачку прерывает (await_train)."""
    if any(rides_alone(entry.request) for entry in pack):
        return []
    if not pack:
        # Знак снимается до чтения заявок: срочная, что лежит, войдёт сюда, а вставшая позже знак положит снова.
        (ctx.queue_dir / URGENT_SIGN).unlink(missing_ok=True)
    taken: list[Entry] = []
    exempt = set(built_files(ctx.project, "master")) | {MAP, *ctx.pack_registries}
    held = {path for entry in pack for path in pack_files(ctx, entry.branch, exempt)}
    # Своя заявка, возвращённая со сборки, второй раз в ту же пачку не садится.
    own = {entry.name for entry in pack}
    limit = batch_size(ctx) - sum(not entry.done for entry in pack)
    names = [name for name in list_names(ctx.queue_dir / "заявки") if name not in own]
    names.sort(key=lambda n: not (read_request(ctx, "заявки", n) or {}).get("первой"))
    for name in names:
        if len(taken) == limit:
            break
        request = read_request(ctx, "заявки", name)
        if request is None:
            continue
        if (taken or pack) and rides_alone(request):
            break
        files = pack_files(ctx, request["ветка"], exempt)
        if files & held:
            continue
        entry = claim(ctx, name, request)
        if entry is None:
            continue
        taken.append(entry)
        held |= files
        if rides_alone(request):
            break
    return taken


def finish(ctx: Context, entry: Entry, code: int, info: dict) -> None:
    """Итог ветке: строка журнала, затем файл итога (подача, увидев итог, находит и строку),
    затем снять взяты/."""
    entry.report.fields["пачка"] = with_steps(info)
    result = entry.report.finish(code)
    events.emit(SRC, f"mq.{result['итог']}", outcome_of(code), journal=MQ_JOURNAL,
                data=result)
    write_json_atomic(ctx.queue_dir / "итоги" / entry.name,
                      {"отчёт": result, "вывод": entry.out.getvalue()})
    entry.done = True
    beat(ctx)
    pause(ctx, "после_итога")
    (ctx.queue_dir / "взяты" / entry.name).unlink(missing_ok=True)


def send_back(ctx: Context, entry: Entry, info: dict, reason: str) -> dict:
    """Назад в очередь под прежним именем (встанет в голову): ветка не тронута, у неё свои
    коммиты. reason — ключ RETURN_COUNTERS. Исчерпанный предел меняет путь: хвост судится один,
    падение уходит в держатся/, занятый индекс — сразу. Возврат — записанная заявка."""
    counter = RETURN_COUNTERS[reason]
    request = {**entry.request, "попыток": int(entry.request.get("попыток") or 0) + 1,
               "слиятель": None, "orig_sha": None, "одна": bool(entry.request.get("одна")),
               counter: int(entry.request.get(counter) or 0) + 1}
    # «одна» вечна (флаг переносится при каждом возврате): ветка остаётся одиночкой навсегда, и
    # пачка на её кругах — из одной. Безвредно: она в голове, вердикт ей нужнее, чем соседям.
    if request.get("возвратов_хвостом", 0) >= ctx.return_limit:
        request["одна"] = True
    if reason == "выпуск":
        # Тревога судит уступки подряд одной пачки (по id головы), не жизнь заявки.
        same = entry.request.get("пачка_уступки") == info["id"]
        request.update(пачка_уступки=info["id"],
                       уступок_пачки=(int(entry.request.get("уступок_пачки") or 0) if same else 0) + 1)
    target = "заявки"
    held_for = "падение" if request.get("падений", 0) >= ctx.return_limit else \
        reason if reason in HELD_AT_ONCE else ""
    if held_for:
        # Падение вне шагов ветки на каждом круге — кольцо, а занятый индекс уже переждали: в заявках
        # она снова гоняла бы ворота. Возвращает такую новая подача или руки по карточке, а
        # отпавшую из-за правок основного — return_unblocked, когда они ушли.
        # Метки красной master старой пачки сняты: по ним подача этой же заявки держалась бы без
        # ворот, а лежит она не за них.
        request.update({"причина": held_for, "держится_с": request.get("держится_с") or now_iso(),
                        "сирота": 0, "мешают": entry.report.fields.get("мешают") or []})
        request.pop("красны_на_master", None)
        request.pop("sha_ветки", None)
        target = HELD
    write_json_atomic(ctx.queue_dir / "взяты" / entry.name, request)
    (ctx.queue_dir / target).mkdir(parents=True, exist_ok=True)
    os.rename(ctx.queue_dir / "взяты" / entry.name, ctx.queue_dir / target / entry.name)
    entry.done = True
    data = {k: v for k, v in entry.report.fields.items() if k not in ("код", "итог")}
    data.update(ожидание_с=None, одна=request["одна"], попыток=request["попыток"], пачка=with_steps(info),
                причина_возврата=reason,
                **{name: int(request.get(name) or 0) for name in RETURN_COUNTERS.values()})
    events.emit(SRC, "mq.возврат", "skipped", journal=MQ_JOURNAL, data=data)
    if target == HELD:
        # Итог нужен подаче, которую слиятель не обслуживал: без него она видит «держатся»,
        # берёт свободный замок и кружит до срока держания. Файл держания остаётся.
        entry.report.fields["причина"] = held_for
        finish(ctx, entry, HELD_AT_ONCE.get(held_for, 6), info)
    return request


def pack_id(name: str) -> str:
    """Имя заявки без «.json»: с семизначным pid маскировщик журнала (patterns.секреты_в_речи)
    принимает «<ns>-<pid>.json» за секрет и пишет «<СКРЫТО>» — строки пачки не связать."""
    return name.removesuffix(".json")


def pack_info(pack: list) -> dict:
    return {"id": pack_id(pack[0].name), "ветки": [e.branch for e in pack], "прогонов": 0, "шаги_с": {}}


def with_steps(info: dict) -> dict:
    """Пачка для журнала — с секундами шагов к этой минуте: полные несёт последняя строка её имени."""
    return {**info, "шаги_с": _clock.snapshot()} if "шаги_с" in info else info


def lone_info(entry: Entry) -> dict:
    return {"id": pack_id(entry.name), "ветки": [entry.branch], "прогонов": 0}


def sweep_old_results(ctx: Context) -> None:
    """Итоги и отмены старше суток — снять: подача их уже не ждёт. битые/ и взяты/ не трогаем."""
    limit = time.time() - RESULT_TTL_SECONDS
    for sub in ("итоги", "отменены"):
        for name in list_names(ctx.queue_dir / sub):
            path = ctx.queue_dir / sub / name
            try:
                if path.stat().st_mtime < limit:
                    path.unlink()
            except FileNotFoundError:
                pass


def boot_time() -> float:
    """Время последней загрузки системы (эпоха). Дверь проб: MQ_BOOT_TIME=<эпоха>."""
    if os.environ.get("MQ_BOOT_TIME"):
        return float(os.environ["MQ_BOOT_TIME"])
    lines = Path("/proc/stat").read_text().splitlines()
    return float(next(line.split()[1] for line in lines if line.startswith("btime ")))


def resolve_orphans(ctx: Context) -> None:
    """Всё во взяты/ при взятии замка — сироты убитого слиятеля, pid не проверяем (он
    переиспользуется). Итог есть — снять; нет — назад в очередь со счётчиком «сирота»;
    дважды — заявка судится одна, умер и на одной — ей итог 6. Файл во взяты/ последний раз писан до
    загрузки системы — слиятеля убила перезагрузка, не заявка: счётчик не растёт."""
    booted = boot_time()
    for name in list_names(ctx.queue_dir / "взяты"):
        if (ctx.queue_dir / "итоги" / name).exists():
            (ctx.queue_dir / "взяты" / name).unlink(missing_ok=True)
            continue
        by_reboot = (ctx.queue_dir / "взяты" / name).stat().st_mtime < booted
        request = read_request(ctx, "взяты", name)
        if request is None:
            continue
        deaths = int(request.get("сирота") or 0) + (0 if by_reboot else 1)
        request.update(сирота=deaths, слиятель=None, одна=bool(request.get("одна")) or deaths >= ORPHAN_LIMIT)
        write_json_atomic(ctx.queue_dir / "взяты" / name, request)
        if deaths <= ORPHAN_LIMIT:
            os.rename(ctx.queue_dir / "взяты" / name, ctx.queue_dir / "заявки" / name)
            continue
        entry = Entry(ctx, name, request)
        entry.report.fields["причина"] = "слиятель умер"
        with capture(entry.out):
            say(f"слиятель умер на этой заявке {deaths} раз")
        finish(ctx, entry, 6, lone_info(entry))


@timed("взятие")
def prepare_pack(ctx: Context) -> None:
    """Шаги на пачку, до забора. Ветки заявок уборка не снимает; report_rollbacks — на пачку,
    а не на ветку: откат одного пути иначе писался бы несколько раз."""
    ctx.refresh_pack_keys()
    require_main_on_master(ctx)
    sweep_before_pack(ctx)
    report_rollbacks(ctx)
    catch_up_package(ctx)
    return_unblocked(ctx)


def reject_own(ctx: Context, own: str, stop: Stop) -> None:
    """Пачку собрать нельзя (основное не на master): итог — той заявке, которую ждёт слиятель."""
    request = read_request(ctx, "заявки", own)
    entry = claim(ctx, own, request) if request else None
    if entry is None:
        return
    with capture(entry.out):
        say(stop.message)
    finish(ctx, entry, stop.code, lone_info(entry))
