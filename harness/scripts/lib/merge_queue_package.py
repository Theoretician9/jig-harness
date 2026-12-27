# Часть scripts/merge-queue.py: перенос в пакет, отставший пакет и ключи машинного конфига.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def live_keys_carry(ctx: Context, compare, tip: str) -> list[tuple[Path, bytes]]:
    """[(файл пакета, текст)] — живые настройки, которым в пакете недостаёт верхних ключей вершины.

    Живые настройки (pipeline.yaml и др.) в пакет не переносятся: значения — выбор
    владельца. Но раскладка доносит копиям только ключи пакетной версии, и раздел,
    заведённый лишь у хозяина, копиям не приходит никогда, а код пакета его читает
    (копия sample-28 на 0.15.0: нет «зависимости_шагов» и «читатели_шагов»). Поэтому
    в пакет дописываются только недостающие верхние ключи, значения пакета целы."""
    out = []
    for path in compare.ЖИВЫЕ:
        if not (path.startswith("harness/config/") and path.endswith(".yaml")) \
                or path.endswith("live-check-state.yaml"):
            continue
        source = blob(ctx.project, tip, path)
        target = ctx.package / compare.место_в_пакете(path)
        if source is None or not target.is_file():
            continue
        try:
            text, missing = live_settings.keys_appended(target.read_text(encoding="utf-8"),
                                                        source.decode("utf-8"))
        except (ValueError, yaml.YAMLError) as error:
            say(f"пакетная {path} не дополнена ключами хозяина: {error}")
            continue
        if missing:
            say(f"в пакетную {path} дописаны ключи хозяина: {', '.join(map(str, missing))}")
            out.append((target, text.encode("utf-8")))
    return out


LAYER1_DIR = "harness/self/"
LAYER1_MANIFEST = f"{LAYER1_DIR}MANIFEST.sha256"


def layer1_manifest(package: Path, files: dict) -> bytes:
    """Манифест слоя 1 пакета, поверх которого легли files. Печать эталона (self-seal) откажет,
    если он не сходится со слоем 1; считает его тот же код, что у сборки."""
    with tempfile.TemporaryDirectory(prefix="mq-layer1-") as tmp:
        if (package / LAYER1_DIR).is_dir():
            shutil.copytree(package / LAYER1_DIR, Path(tmp, LAYER1_DIR))
        for inside, (_, data) in files.items():
            if inside.startswith(LAYER1_DIR):
                Path(tmp, inside).parent.mkdir(parents=True, exist_ok=True)
                Path(tmp, inside).write_bytes(data)
        build_public.записать_манифест_слоя1(Path(tmp))
        return Path(tmp, LAYER1_MANIFEST).read_bytes()


def package_files(ctx: Context, carry: list, tip: str) -> dict[str, tuple[bool, bytes]]:
    """{путь в пакете: (исполняемый, содержимое)} — всё, что кладёт в пакет слияние вершины tip:
    файлы ветки, недостающие ключи живых настроек, манифест слоя 1. Состав решается только здесь:
    его пишет sync_package, и по нему же до слияния собран вид пакета для ворот (package_view)."""
    files = {}
    for path, target in carry:
        mode = git(ctx.project, "ls-tree", tip, "--", path).stdout.split(" ", 1)[0]
        # Пакет держит сравнимый вид: числа замера process-library.json — серверу, не копиям.
        data = compare.сравнимое(path, blob(ctx.project, tip, path) or b"")
        # Файл с тем же содержимым перенос не переписывает — права остаются пакетные.
        same = target.exists() and target.read_bytes() == data
        files[str(target.relative_to(ctx.package))] = (os.access(target, os.X_OK) if same else mode == "100755", data)
    for target, data in live_keys_carry(ctx, compare, tip):
        files[str(target.relative_to(ctx.package))] = (os.access(target, os.X_OK), data)
    if any(path.startswith(LAYER1_DIR) for path in files):
        files[LAYER1_MANIFEST] = (False, layer1_manifest(ctx.package, files))
    return files


@timed("пакет")
def package_view(ctx: Context, base: str, tip: str) -> str:
    """Пакет, каким он станет после слияния base..tip, — коммит поверх его HEAD; нести нечего — сам
    HEAD. Проверки, что берут дверь из пакета («обновление» — раскладчик), иначе судили бы прежнюю
    дверь, а новую первым видел бы поезд (21.12.2026).

    Пишутся только объекты: ссылок, индекса и файлов пакета вид не трогает. Коммит без ссылки
    доживает до конца ворот: сборка мусора git щадит объекты моложе двух недель."""
    head = rev(ctx.package, "HEAD")
    if head is None:
        raise Stop(3, "у пакета нет HEAD — вид пакета для ворот не собрать")
    carry = [(path, target) for status, path, target in package_targets(ctx, branch_changes(ctx, base, tip))
             if status != "D"]
    with capture(io.StringIO()):  # «дописаны ключи» скажет сам перенос
        files = package_files(ctx, carry, tip)
    return package_commit(ctx.package, head, files) if files else head


def package_commit(package: Path, head: str, files: dict) -> str:
    """sha коммита «head + files» объектами git; files уже в head — сам head."""
    def run(*args: str) -> str:
        proc = git(package, *args, extra_env=env)
        if proc.returncode:
            raise Stop(6, f"вид пакета не собран: git {args[0]}: {proc.stderr.strip()}")
        return proc.stdout.strip()

    with tempfile.TemporaryDirectory(prefix="mq-package-") as tmp:
        env = {"GIT_INDEX_FILE": f"{tmp}/index"}
        for role in ("AUTHOR", "COMMITTER"):
            env.update({f"GIT_{role}_NAME": "merge-queue", f"GIT_{role}_EMAIL": "merge-queue@localhost"})
        entries = []
        for inside, (executable, data) in files.items():
            Path(tmp, "data").write_bytes(data)
            oid = run("hash-object", "-w", f"--path={inside}", f"{tmp}/data")
            entries += ["--cacheinfo", f"{'100755' if executable else '100644'},{oid},{inside}"]
        run("read-tree", head)
        run("update-index", "--add", "--replace", *entries)
        tree = run("write-tree")
        if tree == rev(package, f"{head}^{{tree}}"):
            return head
        return run("commit-tree", tree, "-p", head, "-m", "вид пакета для ворот очереди")


def name_package_drift(ctx: Context, entry: Entry, judged: str) -> None:
    """Пакет после слияния обязан быть тем, что судили ворота; иной (чужой коммит в пакете за время
    ворот, перенос не закоммичен) назван в отчёте: зелёное относится не к нему."""
    proc = git(ctx.package, "diff", "--name-only", "--no-renames", "-z", judged, "HEAD")
    drift = [p for p in proc.stdout.split("\0") if p] if proc.returncode == 0 else [proc.stderr.strip()]
    if drift:
        entry.report.fields["пакет_разошёлся"] = drift
        say(f"пакет после слияния — не тот, с которым судили ворота ({judged[:12]}):\n  " + "\n  ".join(drift))


@timed("пакет")
def sync_package(ctx: Context, carry: list, branch: str, before: str, tip: str) -> tuple[int, str | None]:
    """Записать файлы слияния (package_files) в пакет и закоммитить изменённые одним коммитом.
    (файлов в коммите, None — готово, иначе команда доделки)."""
    files = package_files(ctx, carry, tip)
    if not files:
        return 0, None
    for inside, (executable, data) in files.items():
        target = ctx.package / inside
        if not target.exists() or target.read_bytes() != data:
            write_atomic(target, data, executable)
    paths = list(files)
    message = package_message(ctx, branch, before, tip)
    added = git(ctx.package, "add", "--", *paths)
    staged = git(ctx.package, "diff", "--cached", "--name-only", "-z", "--", *paths).stdout
    changed = [p for p in staged.split("\0") if p]
    if not added.returncode and not changed:
        return 0, None
    with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8") as handle:
        handle.write(message)
        handle.flush()
        done = git(ctx.package, "commit", "-F", handle.name, "--", *changed) if not added.returncode else added
    if done.returncode == 0:
        return len(changed), None
    quoted = " ".join(shlex.quote(p) for p in paths)
    return len(changed), (f"git -C {shlex.quote(str(ctx.package))} add -- {quoted} && "
                          f"git -C {shlex.quote(str(ctx.package))} commit "
                          f"-m {shlex.quote(message.splitlines()[0])} -- {quoted}")


# ───────────────────────────── пакет, отставший от master ─────────────────────────────
# Сбой между сдвигом master и коммитом пакета (убитый слиятель, исключение, код 9) прежде доделывал
# человек: ветка уже в master, её заявка получает итог без пакета, а пакет без её правки читался как
# «пакет удалил строки» — код 7 всем следующим веткам с тем же файлом.

PACKAGE_LAG_KEY = "merge-queue:package-lag"


def lag_file(ctx: Context) -> Path:
    return ctx.queue_dir / "пакет-не-догнан.json"


def lagging(ctx: Context) -> list[dict]:
    """[{ветка, до, после}] слияний, чей пакет не закоммичен, в порядке слияния."""
    try:
        return json.loads(lag_file(ctx).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def expect_package(ctx: Context, entries: list) -> None:
    """До сдвига master: после него записать может быть уже некому. Не состоявшийся сдвиг снимет
    catch_up_package — вершины нет в master."""
    write_json_atomic(lag_file(ctx), lagging(ctx) + [
        {"ветка": e.branch, "до": e.before, "после": e.tip} for e in entries])


def package_settled(ctx: Context, tip: str) -> None:
    left = [mark for mark in lagging(ctx) if mark["после"] != tip]
    if left:
        write_json_atomic(lag_file(ctx), left)
    else:
        lag_file(ctx).unlink(missing_ok=True)


def lag_note(ctx: Context) -> str:
    # Метка без вершины в master — не состоявшийся сдвиг, а не отставший пакет.
    names = ", ".join(mark["ветка"] for mark in lagging(ctx) if is_ancestor(ctx.project, mark["после"], "master"))
    return f"\nпакет не догнан после слияния: {names} — сперва снять чужую правку пакета" if names else ""


def package_ahead(ctx: Context, tip: str, path: str) -> bool:
    """В пакете уже версия более позднего коммита master: перенос tip вернул бы прежнюю."""
    inside = compare.место_в_пакете(path)
    if inside is None:
        return False
    target = ctx.package / inside
    current = target.read_bytes() if target.exists() else None
    later = git_out(ctx.project, "rev-list", f"{tip}..master", "--", path).split()
    return any(contents_equal(compare, path, current, blob(ctx.project, sha, path)) for sha in later)


def carry_lagging(ctx: Context, mark: dict) -> str | None:
    """Перенос одного отставшего слияния; None — догнан, иначе почему нет. Сверка — та же, что до
    слияния, от состояния до него: при чужой правке не тронут ни один файл."""
    branch, before, tip = mark["ветка"], mark["до"], mark["после"]
    try:
        changes = [(status, path) for status, path in branch_changes(ctx, before, tip)
                   if not package_ahead(ctx, tip, path)]
        count, failed_command = sync_package(ctx, package_plan(ctx, tip, changes, before)[0], branch, before, tip)
    except Stop as stop:
        return stop.message
    except Exception:  # noqa: BLE001 — доделка прошлой пачки не роняет нынешнюю
        return crash_text()
    if failed_command:
        return "пакет не закоммичен; доделать:\n" + failed_command
    events.emit(SRC, "mq.пакет-догнан", "ok", journal=MQ_JOURNAL,
                data={"ветка": branch, "sha_после": tip, "пакет_файлов": count})
    say(f"пакет догнан после слияния {branch} {tip[:12]}: файлов {count}")
    return None


@timed("пакет")
def catch_up_package(ctx: Context) -> None:
    """Под замком очереди, до новой пачки. Первый отказ останавливает доделку: следующие слияния
    ложатся поверх него. Очередь идёт дальше — ветку, задевшую отставший файл, остановит её сверка."""
    marks = lagging(ctx)
    for mark in marks:
        if is_ancestor(ctx.project, mark["после"], "master"):
            refusal = carry_lagging(ctx, mark)
            if refusal:
                text = (f"Пакет не догнан после слияния {mark['ветка']} "
                        f"({mark['до'][:12]}..{mark['после'][:12]}): {refusal}")
                say(text)
                write_alarm(ctx, PACKAGE_LAG_KEY, "Пакет отстал от master, очередь не догнала его сама", text)
                return
        package_settled(ctx, mark["после"])
    if marks:
        alarm_file(ctx, PACKAGE_LAG_KEY).unlink(missing_ok=True)


# ───────────────────────────── ключи машинного конфига ─────────────────────────────

def deliver_new_keys(ctx: Context, before: str, tip: str, report: Report) -> str | None:
    """Ключи, которые слияние внесло в образец, — дописать в машинный конфиг и обновить умолчание стоящего.

    На этой машине код идёт прямо из master: обновления (update.py → install-new.py),
    которое дописывает ключи образца у копий, здесь нет, и новый обязательный ключ
    валил читателя сети до ручной правки (EVOLUTION_MAX_PATCH_BYTES, 15.11.2026).
    Только ключи ЭТОГО слияния: давние пропуски машины живут на умолчаниях кода, и
    дописать их значит сменить поведение без решения. Срок метки, который слияние
    сменило в образце, и умолчание стоящего ключа идут тем же законом, что у копий
    (install-new обновить_периоды, обновить_значения): меняются, только если на машине
    стоял прежний срок/значение образца и владелец не выбрал своё в панели.
    None — готово, иначе отказ."""
    sample_before = (blob(ctx.project, before, SAMPLE_CONF) or b"").decode()
    sample_tip = (blob(ctx.project, tip, SAMPLE_CONF) or b"").decode()
    old = install_new.ключи_образца(sample_before)
    new = install_new.ключи_образца(sample_tip)
    brought = "\n".join("\n".join(lines) for key, lines in new.items() if key not in old)
    target = Path(config.путь_harness_conf())
    text = target.read_text(encoding="utf-8")
    appended, keys, _ = install_new.дополнить_из_образца(text, brought)
    chosen = install_new.выбрано_в_панели(Path(config.log_dir()) / "панель.jsonl",
                                          config.из_текста(appended))
    appended, values = install_new.обновить_значения(appended, sample_before, sample_tip, chosen)
    appended, periods = install_new.обновить_периоды(appended, sample_before, sample_tip)
    keys = keys + values + [f"HEARTBEAT_PERIODS {name}" for name in periods]
    if not keys:
        return None
    report.fields["ключи_машины"] = keys
    if install_new.писатель.надо_поднять_права([target]):
        return f"слито, но {target} не пишется: ключи {', '.join(keys)} не дописаны — код их ждёт"
    install_new.писатель.снять_копию(target)
    install_new.писатель.записать_атомарно(target, appended)
    say(f"дописаны и обновлены в {target}: {', '.join(keys)}")
    return None
