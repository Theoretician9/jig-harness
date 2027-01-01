# Часть scripts/merge-queue.py: ворота ветки: среда, выбор проверок, место в пуле, память о красных master.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def branch_trailers(project: Path, tip: str, base: str = "master") -> str:
    """id трейлеров Dev-Map коммитов base..tip через пробел: гейт пайплайна судит названные
    ими карточки — стадии commit-msg, где он читает трейлер коммита, у ворот очереди нет."""
    return " ".join(cards.dev_map_ids(git_out(project, "log", "--format=%B", f"{base}..{tip}")))


def branch_doors(project: Path, tip: str, base: str) -> list[tuple[str, str]]:
    """[(sha, причина)] трейлеров Pipeline-Door коммитов base..tip: дверь пайплайна, открытая
    на коммите (check-pipeline.py пишет трейлер), — окружение коммита сюда не доходит."""
    log = git_out(project, "log", "--format=%H%x1f%B%x1e", f"{base}..{tip}")
    return [(sha.strip(), why.strip())
            for sha, _, body in (entry.partition("\x1f") for entry in log.split("\x1e") if entry.strip())
            for why in re.findall(r"^Pipeline-Door:(.+)$", body, re.MULTILINE)]


def gate_env(project: Path, base: str, tip: str) -> dict:
    """Переменные ворот о ветке: трейлеры Dev-Map, диапазон и дверь пайплайна из трейлеров
    Pipeline-Door. Причина несёт sha и ветку: гейт пишет её в журнал обходов. Карточки двери названы
    отдельно: дверь одного коммита не открывает всю пачку."""
    env = {"HARNESS_PIPELINE_DEV_MAP": branch_trailers(project, tip, base),
           "HARNESS_GATE_RANGE": f"{base}..{tip}"}
    doors = branch_doors(project, tip, base)
    if doors:
        branches = git_out(project, "for-each-ref", "--contains", tip, "--format=%(refname:short)",
                           "refs/heads").split()
        env["HARNESS_PIPELINE_FORCE"] = "1"
        env["HARNESS_PIPELINE_WHY"] = "; ".join(
            f"дверь коммита {sha[:12]} ветки {','.join(branches) or '?'}: {why}" for sha, why in doors)
        # Дверь — карточкам своего коммита; дверь коммита без трейлера, как и сам он, — общая.
        owners = [cards.dev_map_ids(git_out(project, "show", "-s", "--format=%B", sha)) for sha, _ in doors]
        if all(owners):
            env["HARNESS_PIPELINE_DOOR_CARDS"] = " ".join(dict.fromkeys(i for ids in owners for i in ids))
    return env


def checked_tree(ctx: Context, tip: str) -> str:
    """Дерево вершины, если ПОСЛЕДНЯЯ строка хука для пары (дерево вершины, base =
    текущий master) зелёная (иначе пусто). base — HEAD, против которого хук судил:
    строка без base или с другим base судила другой предмет."""
    tree = rev(ctx.project, f"{tip}^{{tree}}")
    master = rev(ctx.project, "master")
    journal = ctx.log_dir / "gates.jsonl"
    if not tree or not master or not journal.is_file():
        return ""
    last = None
    for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("gate") == "pre-commit"
                and row.get("tree") == tree and row.get("base") == master):
            last = row
    return tree if last and last.get("verdict") == "pass" else ""


def selection_ceiling(where: Path) -> float:
    """Потолок ворот выбора, минут; дробный бывает (стенд). Данные поезда, не код."""
    train = yaml.safe_load((where / "harness/config/release-train.yaml").read_text(encoding="utf-8")) or {}
    return float((train.get("выбор") or {}).get("потолок_мин", 15))


# Строки красных: «ПЛОХО · имя (код N)» ворот (lib/gates_check.sh), «GATE FAIL: имя»
# pre-commit-gate.sh, строка общего предела ворот. Имена — в запись очереди: без них повтор
# подачи с кодом 3 начинался с чтения gates-run-*.out (26 подач с кодом 3 за сутки 21.11).
# Строки — только боевой формат целиком: вывод самой пробы со словом «ПЛОХО» или «GATE FAIL»
# без префикса не должен называть красной несуществующую проверку.
RED_LINE = re.compile(r"^(?:  ПЛОХО · (.+?) \(код \d+\)(?: — красная и соло)?"
                      r"|\[pre-commit\] GATE FAIL: (.+?)[ \t]*"
                      r"|(=== ворота превысили общий предел.*))$", re.M)
# «  выбрано, не прогнано: N (имя, имя)» — выбранное, но не исполненное: тоже красное для отказа.
UNRUN_LINE = re.compile(r"^  выбрано, не прогнано: \d+ \((.+)\)$", re.M)
REFUSAL_TAIL_LINES = 10
REFUSAL_LINE_CHARS = 500
# Цвет и прочие управляющие символы, кроме табуляции и перевода строки.
TERMINAL_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")
HEAVY_SECS_LINE = re.compile(r"^ *секунды тяжёлой части: ([0-9]+(?:[.,][0-9]+)?)$", re.M)


def red_names(output: str) -> list[str]:
    names = []
    for match in RED_LINE.finditer(output):
        name = match.group(1) or match.group(2) or "общий предел ворот"
        if name not in names:
            names.append(name)
    for match in UNRUN_LINE.finditer(output):
        for name in match.group(1).split(", "):
            if name not in names:
                names.append(name)
    return names


# Зелёная — только названная воротами: жёлтая, флейк и не прогнанная карантином строки «ок» не имеют.
GREEN_LINE = re.compile(r"^  ок · (.+?) — ", re.M)


def green_names(output: str) -> list[str]:
    return list(dict.fromkeys(GREEN_LINE.findall(output)))


def unrun_names(output: str) -> list[str]:
    """Имена из «выбрано, не прогнано»: судятся кодом выхода, а не красной проверкой."""
    return [name for match in UNRUN_LINE.finditer(output) for name in match.group(1).split(", ")]


def heavy_seconds(output: str):
    """Секунды тяжёлой части из строки ворот; нет строки (лёгкий выбор) — None."""
    found = HEAVY_SECS_LINE.findall(output)
    return float(found[-1].replace(",", ".")) if found else None


def masked_lines(lines: list) -> list[str]:
    """Строки для записи: итог заявки читают предпроверка и сторож брошенных, секрету и управляющим
    символам там не место. Режется строка последней: обрезок ключа маска уже не узнала бы."""
    text = TERMINAL_CONTROL.sub("", "\n".join(lines))
    return [line[:REFUSAL_LINE_CHARS] for line in events.mask_secrets(text).splitlines()]


def gate_words(output: str) -> list[str]:
    """Что сказал каждый красный гейт pre-commit: строки перед его «GATE FAIL» до предыдущей строки
    хука. Хвост вывода не годится: за красным гейтом идут остальные, и его слов там уже нет."""
    words, said = [], []
    for line in output.splitlines():
        if line.startswith("[pre-commit] GATE FAIL: "):
            words += [*said[-REFUSAL_TAIL_LINES:], line]
        if line.startswith("[pre-commit] "):
            said = []
        elif line.strip():
            said.append(line)
    return words or output.splitlines()[-REFUSAL_TAIL_LINES:]


def pre_commit_refusal(output: str) -> dict:
    """Поля отказа pre-commit: имена красных гейтов и их слова."""
    return {"причина": "красные", "ступень": "pre-commit", "красные": red_names(output),
            "хвост": masked_lines(gate_words(output))}


def refusal(code: int, output: str, reds: list) -> dict:
    """Поля отказа выбора. Код ворот не нуль, а красной проверки нет (беда карантина, сбой судьи
    среза или пула мест) — это «сбой ступени», не «красные»: пустой список красных никому не
    говорит, что чинить. Код и хвост вывода — в запись: журнал слиятеля их не хранит."""
    reason = "красные" if reds else "не прогнано" if unrun_names(output) else "сбой ступени"
    return {"причина": reason, "красные": reds, "ступень": "выбор", "код_ступени": code,
            "хвост": masked_lines(output.splitlines()[-REFUSAL_TAIL_LINES:])}


def run_pre_commit(ctx: Context, where: Path, env: dict, report: Report, *mode: str,
                   yield_now=lambda: False) -> None:
    """Полный pre-commit на дереве ветки; mode «--здесь» — только гейты, которых не судит runner.
    Пульс очереди бьётся всё время прогона, предел — тот же, что у ступени pre-commit на runner."""
    started = last_beat = time.monotonic()
    with tempfile.TemporaryFile("w+", errors="replace") as out:
        gate = subprocess.Popen(["bash", "scripts/pre-commit-gate.sh", *mode], cwd=where, env=env,
                                stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        while gate.poll() is None:
            now = time.monotonic()
            if now - last_beat >= SELECTION_BEAT_SECONDS:
                beat(ctx)
                last_beat = now
            late = now - started > ctx.gates_timeout
            if late or yield_now():
                kill_tree(gate)
                if not late:
                    raise PackYields()
                report.fields.update(причина="не дошли", ступень="pre-commit", красные=[])
                raise Stop(3, f"pre-commit не дошёл: дольше предела {ctx.gates_timeout} с")
            time.sleep(0.2)
        out.seek(0)
        output = out.read()
    report.fields["ворота_с"] = round(time.monotonic() - started, 1)
    if gate.returncode:
        report.fields.update(pre_commit_refusal(output))
        say("\n".join(output.splitlines()[-40:]))
        raise Stop(3, "ворота красные")


def judge_edits(ctx: Context, base: str, tip: str, report: Report) -> list[str]:
    """Файлы суда (release-train.yaml → файлы_суда), которые правит ветка. Список — из base (master):
    вынести файл из него той же веткой нельзя. Новый файл рядом с ними, чьё имя перекрывает модуль
    python, yaml или суда, — отказ: каталог скрипта первый в пути импорта, и подмена гасит любую проверку."""
    listed = set(train_patterns(ctx.project, base, "файлы_суда"))
    changes = branch_changes(ctx, base, tip)
    taken = sys.stdlib_module_names | {"yaml"} | {Path(path).stem for path in listed if path.endswith(".py")}
    for folder in {os.path.dirname(path) for path in listed}:
        for path in (path for status, path in changes if status == "A" and path.startswith(folder + "/")):
            name, _, inside = path[len(folder) + 1:].partition("/")
            if name.split(".")[0] in taken and (inside or name.endswith((".py", ".pyc", ".so"))):
                report.fields.update(причина="подмена модуля", ступень="pre-commit", красные=[path])
                raise Stop(3, f"новый файл {path} перекрывает модуль «{name.split('.')[0]}» — назови иначе")
    return edits_of_whole_judges(ctx, base, tip, {path for _, path in changes}, listed, report)


def file_mode(ctx: Context, ref: str, path: str) -> str:
    return git_out(ctx.project, "ls-tree", ref, "--", path).partition(" ")[0]


def edits_of_whole_judges(ctx: Context, base: str, tip: str, changed: set, listed: set, report: Report) -> list[str]:
    """Правленные файлы суда, где судья с его частями — одно целое: часть судьи тоже файл суда.
    Новый разрез к судье из base не приложить, поэтому он обязан быть доказан (split_proof.py): равный
    остаётся судить сам — это и есть судья из base; неравный — отказ."""
    edited = changed & listed
    if not any(path in listed or path.startswith(split_proof.demon_parts.LIB) for path in changed):
        return []
    before, after = (functools.partial(blob, ctx.project, ref) for ref in (base, tip))
    for judge in sorted(listed):
        old = set(split_proof.loaded(judge, before(judge)))
        new = set(split_proof.loaded(judge, after(judge))) if judge in changed else old
        edited |= changed & old
        if new == old:
            continue
        taken = sorted(path for path in new - old if before(path) is not None)
        why = (f"часть {taken[0]} — уже живущий файл, назови её иначе" if taken
               else "другие права файла" if file_mode(ctx, base, judge) != file_mode(ctx, tip, judge)
               else split_proof.difference(judge, before, after))
        if not why:
            edited -= {judge, *old, *new}
        elif new - old:
            report.fields.update(причина="разрез не доказан", ступень="pre-commit", красные=[judge])
            raise Stop(3, f"разрез {judge} не равен прежнему файлу: {why}. Разрез судьи — отдельной веткой без "
                          f"правок; сверить: python3 scripts/lib/split_proof.py master <ветка> {judge}")
    return sorted(edited)


def judge_commit(ctx: Context, base: str, tip: str, edited: list[str]) -> str:
    """Дерево ветки, где правленные ею файлы суда — из base: хук исполняет и проверки берёт оттуда же."""
    return package_commit(ctx.project, tip, {
        path: (file_mode(ctx, base, path) == "100755", blob(ctx.project, base, path))
        for path in edited})


@contextlib.contextmanager
def judged_by_master(ctx: Context, where: Path, env: dict, base: str, tip: str, report: Report,
                     yield_now=lambda: False):
    """Ветку, правящую суд, судит и версия master: собственную она могла отключить, а коммит помощника
    полного набора не гонит. Тело with — собственный суд; runner тем временем судит составной коммит.
    Гейты, которых он не гонит, — здесь, а недоступен он — здесь все. Прощённая красная выбора (blameless)
    сливает ветку, поэтому суда master не отменяет: она поднимается после него."""
    edited = judge_edits(ctx, base, tip, report)
    if not edited:
        yield
        return
    subject, second, call, forgiven = judge_commit(ctx, base, tip, edited), Report("-"), None, None
    with tempfile.TemporaryDirectory(prefix="mq-judge-") as out:
        if ctx.runner_address and "ворота" in ctx.runner_kinds:
            package = report.fields["пакет_судили"] or package_view(ctx, base, tip)
            call = ClientCall(*gates_args(where, base, subject, package), "--ступени", json.dumps(
                [{"имя": "pre-commit", "потолок_с": ctx.gates_timeout}], ensure_ascii=False), "--итог-в", out,
                              env=runner_client_env(ctx, env))
        _local.second = call
        try:
            yield
        except BaseException as cut:
            if isinstance(cut, Stop) and blameless(report.fields):
                forgiven = cut
            elif isinstance(cut, PackYields) and answered_red(call):
                say(CUT_SHORT)    # собственный суд ветки оборван (leave_round), вердикт — ниже
            else:
                if call:
                    stop_client(call)
                raise
        finally:
            _local.second = None
        say("ветка правит суд: судит и версия master")
        try:
            code, stdout, stderr = await_client(ctx, call, yield_now) if call else (CLIENT_UNAVAILABLE, "", "")
            if code == CLIENT_LIMIT:
                second.fields.update(причина="не дошли", ступень="pre-commit")
                raise Stop(3, "суд master не дошёл: потолок runner вышел")
            if code == 0:
                runner_pre_commit(second, "", {s["имя"]: s for s in json.loads(stdout)["ступени"]}, Path(out))
            elif call:
                say_unavailable(code, stderr)
            git(where, "read-tree", "--reset", "-u", subject)
            run_pre_commit(ctx, where, env, second, *(["--здесь"] if code == 0 else []), yield_now=yield_now)
        except Stop:
            report.fields.update({k: second.fields.get(k) for k in ("причина", "ступень", "красные", "хвост")},
                                 суд="master")
            say("отказал суд master: правку суда, которую он не принимает вместе с остальным, подай "
                "отдельной веткой первой — новую версию следующая ветка получит уже из master")
            raise
        finally:
            git(where, "read-tree", "--reset", "-u", tip)
        if forgiven:
            raise forgiven


def pick_checks(where: Path, spans: list, direct: bool = False) -> list[str]:
    """Имена проверок, задетых правками всех диапазонов, — одним вызовом select-checks.py с
    диапазонами: порядок gates.sh выходит сам, а узкие правила (ключи файла ключей, строки
    объявлений gates.sh) видят дифф, которого у списка файлов нет. LookupError — выбор не получен."""
    names, readers, _ = pick_with_readers(where, spans, direct)
    for line in readers:
        say(line)
    return names


@timed("выбор")
def pick_with_readers(where: Path, spans: list, direct: bool = False) -> tuple[list[str], list[str], set | None]:
    """Выбор pick_checks, строки «читатели:» — файлы, которые выбор отдал полному прогону, — и
    имена их читателей. None: строки имён к каждому отказу нет (выбор старого вида) — читателей
    не назвать."""
    files = []
    for span in spans:
        proc = git(where, "diff", "--name-only", "-z", span)
        if proc.returncode:
            raise LookupError(proc.stderr.strip())
        files += [path for path in proc.stdout.split("\0") if path]
    if not files:
        return [], [], set()
    picked = subprocess.run([sys.executable, str(HERE / "select-checks.py"), "--корень", str(where),
                             "--имена", "--читатели-имена",
                             *(arg for span in spans for arg in ("--диапазон", span)),
                             *(["--прямые"] if direct else [])],
                            capture_output=True, text=True, errors="replace")
    if picked.returncode:
        raise LookupError(picked.stderr.strip())
    refusals = reader_lines(picked.stderr)
    unread = [line for line in refusals if line.startswith("читатели:")]
    named = [line for line in picked.stderr.splitlines() if line.startswith("читатели-имена:")]
    readers = None if len(named) < len(unread) else {
        n for line in named for n in line.split(" — ", 1)[1].split("|") if n}
    return [n for n in picked.stdout.strip().split("|") if n], refusals, readers


def reader_lines(text: str) -> list[str]:
    """Чего выбор не взял: «читатели:» — отказ правила «читает файл», «не прогнано, тяжёлые» и
    «не прогнано, долгие» — пробы задетого предмета и стенда, которых очередь не гонит. Остальной stderr выбора — шум."""
    return [line for line in text.splitlines() if line.startswith(("читатели:", select_checks.UNRUN_HEAVY, select_checks.UNRUN_LONG))]


def heavy_flag(heavy: set, names: list) -> str:
    """Тяжёлая проба без --всё не идёт, а итог говорит «зелёных 0»: --всё — когда выбрана хоть одна."""
    flag = "--всё" if heavy.intersection(names) else ""
    return flag


def slot_command(where: Path, names: list, marker: Path, log: Path, package: PackageAt | None) -> tuple[list, dict]:
    """Что исполнить в месте пула и добавка к среде. Без package — прежний вызов gates.sh (legacy).
    С package — judge-slice.sh: дерево ветки и вид пакета на названном коммите, как у поезда; проверки из
    `живое:` (gates-live.yaml) судят машину и в дереве среза краснели бы ложно — они идут вторым
    вызовом gates.sh в живом окружении, как train_live у поезда."""
    gates_text = (where / "scripts/gates.sh").read_text(encoding="utf-8")
    heavy = select_checks.heavy_names(gates_text, where)
    if package is None:
        return ["bash", "-c", ': > "$0"; exec bash scripts/gates.sh --только "$1" $2', str(marker),
                "|".join(names), heavy_flag(heavy, names)], {}
    try:
        live = select_checks.live_names(where, {c.name for c in select_checks.parse_checks(gates_text)})
    except LookupError as error:
        raise Stop(3, f"живое не разобрано: {error}")
    sliced = [n for n in names if n not in live]
    living = [n for n in names if n in live]
    sha = package.sha or rev(package.repo, "HEAD")
    if sha is None:
        raise Stop(3, "у пакета нет HEAD — вид пакета для судьи среза не собрать")
    script = ('rc=0; : > "$0"\n'
              'if [ -n "$1" ]; then bash "$5" --дерево "$PWD" --пакет-sha "$6" --журнал "$7" --имена "$1" $2 || rc=$?; fi\n'
              'if [ -n "$3" ]; then bash scripts/gates.sh --только "$3" $4 || rc=$?; fi\n'
              'exit $rc')
    command = ["bash", "-c", script, str(marker), "|".join(sliced),
               heavy_flag(heavy, sliced), "|".join(living), heavy_flag(heavy, living),
               str(HERE / "judge-slice.sh"), sha, str(log.with_name("журнал-ворот"))]
    return command, {"JUDGE_PACKAGE_REPO": str(package.repo), "JUDGE_VIEW_PARENT": str(log.parent)}


def run_in_slot(where: Path, names: list, env: dict, project: Path,
                heartbeat=lambda: None, yield_now=lambda: False,
                package: PackageAt | None = None) -> tuple[int, str, float]:
    """`gates.sh --только <имена>` (или судья среза, если назван package) в месте очереди пула.
    Возврат: код, вывод, секунды от получения места (ожидание места — не прогон). yield_now — знак
    «выпуск ждёт»: пачка в выборе или в ожидании места иначе держала бы поезд 12–40 мин."""
    # Потолок — из master (проекта): ветка не поднимает его себе своим release-train.yaml.
    ceiling = selection_ceiling(project) * 60
    # Второй прогон спекулятивной пачки ждёт общее место недолго: места нет — идёт без него, не стоит.
    place_wait = getattr(_local, "slot_wait", None) or ceiling
    with tempfile.TemporaryDirectory(prefix="mq-slot-") as tmp:
        marker, log = Path(tmp, "место"), Path(tmp, "вывод")
        inner, extra_env = slot_command(where, names, marker, log, package)
        command = ["bash", "scripts/heavy-slot.sh", "--не-дольше", str(int(place_wait) or 1), "--место-очереди", "--", *inner]
        with log.open("w") as out:
            proc = subprocess.Popen(command, cwd=where, env={**env, **extra_env}, start_new_session=True,
                                    stdout=out, stderr=subprocess.STDOUT)
        began = last_beat = time.monotonic()
        acquired = None
        while proc.poll() is None:
            now = time.monotonic()
            if now - last_beat >= SELECTION_BEAT_SECONDS:
                heartbeat()
                last_beat = now
            if yield_now():
                kill_tree(proc)
                raise PackYields()
            if acquired is None and marker.exists():
                acquired = now
            if (acquired or began + ceiling) + ceiling < now:
                kill_tree(proc)  # потолок
                raise Stop(3, f"ворота выбора не дошли: дольше потолка {ceiling / 60:g} мин")
            time.sleep(0.2)
        # Прогон короче шага опроса: метку место поставило, а цикл её не застал — секунды без ожидания.
        if acquired is None and marker.exists():
            acquired = time.monotonic() - (time.time() - marker.stat().st_mtime)
        output = log.read_text(encoding="utf-8", errors="replace")
    return proc.returncode, output, round(time.monotonic() - (acquired or began), 1)


def run_selection(where: Path, spans: list, env: dict, report: Report, project: Path,
                  heartbeat=lambda: None, picked: list | None = None,
                  yield_now=lambda: False, package: PackageAt | None = None, direct: bool = False) -> None:
    """Проверки gates.sh, задетые файлами диапазонов spans, в том же дереве (picked — уже названные
    имена: выбор не считается второй раз).
    Пустой выбор gates.sh не зовёт: `--только ""` боевой gates.sh не принимает."""
    try:
        names = pick_checks(where, spans, direct) if picked is None else picked
    except LookupError as error:
        report.fields.update(причина="нет выбора", ступень="выбор")
        raise Stop(3, f"выбор проверок не получен: {error}")
    report.fields["выбор"] = names
    if not names:
        return
    try:
        returncode, output, report.fields["выбор_с"] = run_in_slot(where, names, env, project, heartbeat, yield_now, package)
        report.fields["тяжёлых_с"] = heavy_seconds(output)
        report.fields["зелёные"] = green_names(output)
    except Stop:
        report.fields.update(причина="не дошли", красные=[], ступень="выбор")
        raise
    if returncode:
        say("\n".join(output.splitlines()[-40:]))
        unrun = unrun_names(output)
        # Не прогнанное — не красная проверка: на master его не гонять (его там тоже не прогонят)
        # и под «красны на master» не прощать.
        reds = [n for n in red_names(output) if n not in unrun]
        report.fields.update(refusal(returncode, output, reds))
        if unrun:
            report.fields["не_прогнано"] = unrun
        raise Stop(3, "ворота красные")
    # Код 0 при строках «ПЛОХО» — красные, что простил карантин; их судит judge_quarantined.
    report.fields["под_карантином"] = red_names(output)


# Итог проверки на самом master — {имя: {"sha", "красна"}} в LOG_DIR. Красная на master
# красна у любой ветки: соло-повтор её красной (gates_check.sh, HARNESS_GATES_NO_RECHECK) только
# удваивает прогон. 21.11.2026 master был красен по 5 проверкам с 14:47, и каждая подача
# гнала общий прогон и соло каждой — выбор_с 3286 с на подачу.
def master_memory_file(ctx: Context) -> Path:
    return ctx.log_dir / "mq-master-red.json"


def master_verdicts(ctx: Context, where: Path, greens: bool = False) -> dict:
    """Запомненные итоги, чьих файлов master с узнавания не трогал: выбор очереди по диапазону
    узнавание..master их не называет. Якорь живых — нынешний master. where стоит на base цепочки.
    Сверка — полный выбор, больше минуты: пока красных в памяти нет, она нужна лишь красной ветке (greens)."""
    try:
        memory = json.loads(master_memory_file(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        memory = {}
    master = rev(ctx.project, "master")
    # Перенос на новый sha срок не продлевает: «когда» — час узнавания, а не переноса.
    memory = {name: v for name, v in memory.items()
              if time.time() - v.get("когда", 0) <= ctx.master_memory_ttl}
    if not greens and not any(v["красна"] for v in memory.values()):
        return {}
    kept = {}
    for anchor in {v["sha"] for v in memory.values()}:
        try:
            touched, _, reader_names = pick_with_readers(where, [f"{anchor}..{master}"])
        except LookupError:  # файл пережил историю (коммит узнавания пропал) — итог не сверить
            continue
        # Файл «судит полный прогон» выбор не раскрывает: пустой выбор — не «не тронут»
        # (03.12: починка в owner-senders.yaml, «красна» жила 7,2 ч). Сбрасываются итоги читателей
        # задетого файла; не назвал их выбор — все итоги якоря узнаются заново. Проверки вне
        # выбора (вне_выбора) в читателях не числятся: их итог
        # переносится.
        if reader_names is None:
            continue
        stale = set(touched) | reader_names
        kept.update({name: {"sha": master, "красна": v["красна"], "когда": v["когда"]}
                     for name, v in memory.items() if v["sha"] == anchor and name not in stale})
    return kept


def learn_master(ctx: Context, where: Path, env: dict, report: Report, known: dict) -> list:
    """Красные выбора с неизвестным итогом на master — один прогон на дереве master без соло
    (ложная красная master только строже: флейк ветки тогда красный). Возврат — красные выбора,
    красные и на master."""
    reds = [n for n in report.fields["красные"] if n in report.fields["выбор"]]
    if set(reds) - set(known):
        git(where, "read-tree", "--reset", "-u", "master")
        known = known or master_verdicts(ctx, where, greens=True)
    unknown = [n for n in reds if n not in known]
    if unknown:
        output, rest = master_on_runner(ctx, where, env, unknown)
        if rest:
            output += run_in_slot(where, rest, {**env, "HARNESS_GATES_NO_RECHECK": "|".join(rest),
                                                "HARNESS_GATE_RANGE": "master..master"}, ctx.project,
                                  lambda: beat(ctx), package=ctx.slot_package)[1]
        master_reds, unrun = red_names(output), unrun_names(output)
        # Не прогнанное на master (имя ему незнакомо) — итога нет: «красна на master» прощала бы
        # его каждой ветке.
        known = {**known, **{n: {"sha": rev(ctx.project, "master"), "красна": n in master_reds,
                                 "когда": time.time()} for n in unknown if n not in unrun}}
    with STATE_LOCK:
        master_memory_file(ctx).write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
    return [n for n in reds if n in known and known[n]["красна"]]


def remember_red_tip(ctx: Context, tip: str, names: list) -> None:
    """Красные master на вершине ветки «не хуже master» — тот же итог: ветка сливается с ними.
    Без записи слияние, тронувшее файлы красной, сбрасывало бы память master, и дежурный гасил
    бы тревогу над всё ещё красным master. Срок — от узнавания, как у переноса."""
    with STATE_LOCK:
        try:
            memory = json.loads(master_memory_file(ctx).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            memory = {}
        memory.update({name: {"sha": tip, "красна": True,
                              "когда": (memory.get(name) or {}).get("когда", time.time())} for name in names})
        master_memory_file(ctx).write_text(json.dumps(memory, ensure_ascii=False), encoding="utf-8")


def judge_quarantined(ctx: Context, where: Path, env: dict, report: Report, known: dict) -> None:
    """Красные, что простил карантин ворот ветки, судятся, как поезд судит типовую копию: у копии
    карантина нет. Зелёная на master (и когда запись принесла сама ветка) — новая красная, ветка
    возвращается с её именем; красная и на master — не новая."""
    held = report.fields.pop("под_карантином", [])
    if not held:
        return
    report.fields["красные"] = held
    report.fields["красны_на_master"] = learn_master(ctx, where, env, report, known)
    new = [n for n in held if n not in report.fields["красны_на_master"]]
    report.fields["красные"] = new
    if new:
        report.fields.update(причина="красные", ступень="выбор")
        raise Stop(3, f"ворота красные: под карантином, а на master зелёные — {', '.join(new)}")
