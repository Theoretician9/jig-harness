# Часть scripts/remote-run.py: дверь, ssh, вход из master, готовность и тревога устаревшего входа.
# Исполняется в пространстве имён remote-run.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции клиента в пробе видна каждой части.


class Door(NamedTuple):
    address: str
    key: str
    known_hosts: str
    project: Path
    package: Path
    state_dir: Path
    values: dict


class Unavailable(Exception):
    """Причина, по которой прогон уходит локально."""
    advice = "прогон локально"


class ForeignVersion(Exception):
    """Версии, которую велено отправить, нет там, откуда клиент её шлёт: ошибка вызывающего (ход поезда
    в самотесте на двери машины с sha своего двора), а не недоступность runner. Runner не зовётся, и
    fallback в журнал runner не пишется: журнал мерит, сколько работы ушло с runner, а не ошибки вызова."""


class TrainRunning(Unavailable):
    """Места пробе нет, пока едет поезд: набор, прогнанный здесь, отнял бы машину у того же поезда."""
    advice = "повтори после хода: последним в release-train.jsonl станет train.day"


class PlaceBusy(Unavailable):
    """Места нет, а ждать не велено (--ждать-места 0): вызывающий ждёт сам и спросит снова."""


class Cancelled(Exception):
    """Клиенту пришёл сигнал: его задание на runner больше никому не нужно."""


class StaleEntry(Unavailable):
    """Вход runner старше master: чинит только установка от root, сам он не обновится."""


def passport() -> tuple[str, dict]:
    root = config.корень_двери(__file__)
    return root, {**config.из_файла(f"{root}/install.conf"), **config.из_файла(f"{root}/harness.conf")}


def door() -> Door | None:
    """Дверь из паспорта машины; None — закрыта: адреса нет или ключ хоста не закреплён."""
    root, values = passport()
    address = values.get("REMOTE_RUNNER", "")
    known_hosts = values.get("RUNNER_KNOWN_HOSTS", "")
    if not address or not known_hosts or not Path(known_hosts).is_file():
        return None
    home = Path(os.environ.get("HOME") or "/root")
    agent = values.get("AGENT_USER") or "agent"
    return Door(address=address,
                key=values.get("RUNNER_SSH_KEY") or str(home / ".ssh" / "runner_ed25519"),
                known_hosts=known_hosts,
                project=Path(values.get("PROJECT_DIR", "")),
                package=Path(values.get("STARTER_DIR") or f"/home/{agent}/starter/STARTER-PACKAGE"),
                state_dir=Path(config._места(root, values.get("STATE_DIR", ""))["STATE_DIR"]),
                values=values)


def ssh_options(d: Door) -> list[str]:
    """Доводы ssh без адреса и команды: их же берёт GIT_SSH_COMMAND, чтобы push шёл тем же закреплённым путём.

    Одно держимое соединение на все вызовы прогона: новое рукопожатие под нагрузкой стоит 3,6 с.
    """
    sockets = d.state_dir / "runner" / "cm"
    sockets.mkdir(parents=True, exist_ok=True)
    sockets.chmod(0o700)
    return ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={d.known_hosts}", "-o", "IdentitiesOnly=yes", "-i", d.key,
            "-o", "ControlMaster=auto", "-o", "ControlPersist=600", "-o", f"ControlPath={sockets}/%C"]


def ssh_argv(d: Door, *command: str) -> list[str]:
    """ssh без чужого конфига и агента: ключ хоста только закреплённый, ключ входа только свой."""
    return [*ssh_options(d), d.address, *command]


def fallback(reason: str, advice: str = Unavailable.advice) -> int:
    """Отказать НЕ молча: строка вызывающему с советом, что делать, и событие в журнал runner."""
    print(f"runner недоступен: {reason} — {advice}", file=sys.stderr)
    events.emit(SRC, "runner.fallback", "skipped", journal="runner", data={"причина": reason})
    return UNAVAILABLE


def entry_module():
    """Вход runner — по пути файла, не копией: одна реализация хеша и списков якоря и груза на клиент и runner."""
    path = config.корень_дерева(__file__) / ENTRY
    if not path.is_file():
        raise Unavailable(f"вход не найден: {path}")
    loader = importlib.machinery.SourceFileLoader("runner_entry", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("runner_entry", loader))
    loader.exec_module(module)
    return module


class MasterEntry(NamedTuple):
    commit: str      # коммит master, по которому посчитаны оба хеша
    anchor_sha: str  # хеш якоря: его root ставит на runner
    cargo_sha: str   # хеш груза: он едет с заданием и исполняется в коробке


def master_entry(project: Path, ref: str = "master") -> MasterEntry:
    """Хеши якоря и груза harness/runner/ ЗДЕШНЕГО master (или коммита ref): runner ставится из истории,
    не из рабочего дерева."""
    def git(*args: str) -> bytes:
        done = subprocess.run(["git", "-C", str(project), *args], capture_output=True)
        if done.returncode:
            raise Unavailable(f"git {args[0]} в {project}: код {done.returncode}: "
                              f"{done.stderr.decode(errors='replace').strip()[:200]}")
        return done.stdout
    # Вход хеширует только обычные файлы каталога: подкаталог или ссылка разошлись бы с ним навсегда.
    entry = entry_module()
    commit = git("rev-parse", ref).decode().strip()
    entries = [e.split("\t", 1) for e in git("ls-tree", "-z", commit, f"{RUNNER_DIR}/").decode().split("\0") if e]
    names = [name for meta, name in entries if meta.split()[:2] in (["100644", "blob"], ["100755", "blob"])
             and Path(name).name in (*entry.ANCHOR, *entry.CARGO)]
    files = {Path(name).name: git("show", f"{commit}:{name}") for name in names}
    return MasterEntry(commit, entry.anchor_sha(files), entry.cargo_sha(files))


def refuse_redirects(*repos: Path) -> None:
    for repo in dict.fromkeys(repos):
        if not (repo / ".git").exists():
            continue
        found = git_redirect.redirects(repo)
        if found:
            raise Unavailable(f"в конфиге {repo} заданы {', '.join(found)}")


def ask_ready(d: Door) -> dict:
    timeout = int(d.values.get("RUNNER_SSH_TIMEOUT_SEC") or 10)
    try:
        done = subprocess.run(ssh_argv(d, "готов"), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Unavailable(f"ssh не ответил за {timeout} с") from None
    if done.returncode:
        last = (done.stderr.strip().splitlines() or ["?"])[-1][:200]
        raise Unavailable(f"ssh код {done.returncode}: {last}")
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        raise Unavailable(f"ответ «готов» не JSON: {done.stdout[:80]!r}") from None
    if not isinstance(answer, dict):
        raise Unavailable(f"ответ «готов» не объект: {done.stdout[:80]!r}")
    return answer


def judge_ready(answer: dict, d: Door, expected_sha: str) -> None:
    versions = answer.get("версии") or {}
    for tool in ("git", "python3"):
        if not versions.get(tool):
            raise Unavailable(f"нет {tool}")
    # Нет ключа читалось бы как 0 и при пороге 0 проходило: договор ключей судим явно.
    free = answer.get("свободно_гб")
    if isinstance(free, bool) or not isinstance(free, (int, float)):
        raise Unavailable(f"нет числа свободно_гб в ответе: {free!r}")
    floor = float(d.values.get("RUNNER_MIN_FREE_GB") or 20)
    if free < floor:
        raise Unavailable(f"свободно {free:g} ГБ < RUNNER_MIN_FREE_GB {floor:g}")
    if answer.get("sha_якоря") != expected_sha:
        raise StaleEntry(f"вход устарел: sha_якоря {str(answer.get('sha_якоря'))[:12]} ≠ master {expected_sha[:12]}")


STALE_KEY = "runner-entry:stale"


def alert(*args: str) -> None:
    """Тревога через писатель задач; его отказ не должен менять исход «готов»."""
    writer = os.environ.get("RUNNER_ENTRY_ALERT_TASK") or str(HERE / "alert-task.py")
    try:
        subprocess.run([sys.executable, writer, *args], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


ASK_CONSENT = "scripts/ask-consent.py"


def ask_update_button(d: Door, commit: str) -> None:
    """Кнопка «обновление-runner» владельцу; отказ просителя исход «готов» не меняет."""
    asker = os.environ.get("RUNNER_ENTRY_ASK") or str(config.корень_дерева(__file__) / ASK_CONSENT)
    try:
        subprocess.run([sys.executable, asker, "--вид", "обновление-runner", "--предмет-двери", commit,
                        "--репо", str(d.project), "--почему", "вход runner устарел: sha_якоря ≠ master"],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def alarm_stale(d: Door, why: StaleEntry, expected: str) -> None:
    # Вход ставит на runner служба панели после «Да» владельца (S-01): владельцу — кнопка, не root-команда.
    commit = master_entry(d.project).commit
    ask_update_button(d, commit)
    alert("--key", STALE_KEY, "--watcher", "runner-entry",
          "--title", "Вход runner устарел: ждёт кнопки владельца",
          "--text", f"{why}. Ждёт хеш master {expected[:12]}. Кнопка „обновление-runner“ на якорь "
                    f"{expected[:12]} (коммит {commit[:12]}) ушла владельцу; после „Да“ обновит панель. "
                    "После этого «remote-run.py готов» отдаёт этот sha_якоря; тревога снимется сама.")


def stale_alarm_open() -> bool:
    """Тревога заведена или ждёт доноса. Читается файлом: писатель — процесс на каждый «готов»,
    а из сессии он ещё и пишет строку отказа в журнал тревог."""
    log = Path(config.log_dir())
    def lines(name: str) -> list[str]:
        try:
            return (log / name).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
    queued = any(row.get("key") == STALE_KEY for row in cards.parse_journal(lines(cards.QUEUE_NAME)))
    return queued or cards.key_state(lines(cards.JOURNAL_NAME), STALE_KEY) == "открыта"


def ready(d: Door, master: MasterEntry | None = None) -> dict:
    """Ответ входа runner, если по нему можно гнать прогон; иначе Unavailable с причиной."""
    refuse_redirects(d.project, d.package)
    expected = (master or master_entry(d.project)).anchor_sha
    answer = ask_ready(d)
    try:
        judge_ready(answer, d, expected)
    except StaleEntry as why:
        alarm_stale(d, why, expected)
        raise
    if stale_alarm_open():
        alert("--resolve", STALE_KEY)
    return answer


def cmd_ready() -> int:
    d = door()
    if d is None:
        return UNAVAILABLE
    try:
        answer = ready(d)
    except (Unavailable, OSError) as why:
        return fallback(str(why))
    print(json.dumps(answer, ensure_ascii=False))
    return 0
