# Часть scripts/remote-run.py: снимок, отправка версий, паспорт и задание.
# Исполняется в пространстве имён remote-run.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции клиента в пробе видна каждой части.


# ---- прогон: снимок, отправка, задание, опрос, итог (спека §3.1 п. 5–11, §4.2, §4.3, §5.1, §6) ----

PUSH_TIMEOUT_SEC = 300
RESULT_READ_TIMEOUT_SEC = 300
SNAPSHOT_IDENTITY = {"GIT_AUTHOR_NAME": "runner-snapshot", "GIT_AUTHOR_EMAIL": "runner-snapshot@localhost",
                     "GIT_COMMITTER_NAME": "runner-snapshot", "GIT_COMMITTER_EMAIL": "runner-snapshot@localhost"}


class Place(NamedTuple):
    """Как проба ждёт места на runner."""
    wait: int | None = None  # None — RUNNER_WAIT_SEC паспорта; 0 — спросить один раз
    came: int = 0            # время прихода, нс: спрашивающий снова и снова стоит по первому разу
    pid: int = 0             # кто ждёт: умер — его билет никого не держит
    first: str = ""          # причина идти вне очереди


class Request(NamedTuple):
    kind: str
    tree: Path | None  # None — дерево проекта из паспорта (ворота)
    base_commit: str
    subject: str       # "" — взять снимок дерева
    range_base: str
    stages: list
    out_dir: Path | None  # None — итог не распаковывается (тень, соло-перегон)
    package: str = ""     # sha пакета: вид после слияния (очередь), свой срез (поезд); "" — HEAD
    place: Place = Place()
    place_mark: Path | None = None
    attached: tuple[Path, ...] = ()  # файлы вне дерева: в снимок ложатся в корень под своим именем
    background: bool = False  # ворота, которые уступают всем: недельный полный прогон


def number(values: dict, key: str, default: int) -> int:
    return int(values.get(key) or default)


def clean_git_env(**extra: str) -> dict:
    """Окружение git без GIT_* вызывающего (индекс и каталог хука очереди) и без глобального конфига:
    глобальный url.X.insteadOf увёл бы push на чужой адрес, а клиент шлёт туда код проекта."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", **extra)
    return env


def git_out(repo: Path, *args: str, env: dict | None = None) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          env=env or clean_git_env())
    if done.returncode:
        raise Unavailable(f"git {args[0]} в {repo}: код {done.returncode}: {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def take_snapshot(tree: Path, attached: tuple[Path, ...] = ()) -> str:
    """Коммит снимка ОТСЛЕЖИВАЕМЫХ файлов дерева, ни на какой ветке; новый файл после git add — тоже.

    Копия индекса дерева: общий индекс и stash общего дерева помощников не трогаются, а неотслеживаемое
    (.env) в снимок не попадает, даже если не названо в .gitignore."""
    with tempfile.TemporaryDirectory(prefix="mq-runner-index-") as tmp:
        env = clean_git_env(GIT_INDEX_FILE=f"{tmp}/index", **SNAPSHOT_IDENTITY)
        shutil.copy2(tree / git_out(tree, "rev-parse", "--git-path", "index"), f"{tmp}/index")
        git_out(tree, "add", "-u", env=env)
        for path in attached:
            blob = git_out(tree, "hash-object", "-w", "--no-filters", str(path), env=env)
            git_out(tree, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path.name}", env=env)
        written = git_out(tree, "write-tree", env=env)
        return git_out(tree, "commit-tree", written, "-p", "HEAD", "-m", "снимок дерева для runner", env=env)


def check_secrets(*args: str, cwd: Path | None = None) -> bool:
    checker = config.корень_дерева(__file__) / "scripts" / "check-secrets.sh"
    return subprocess.run(["bash", str(checker), *args], capture_output=True, cwd=cwd,
                          env=clean_git_env()).returncode == 0


def package_head(d: Door, sha: str = "") -> str:
    """Названный коммит пакета, без имени — HEAD; без проверки чистоты: судится коммит, а грязь
    в пакете — чужие неслитые правки, которые по порядку работы лежат там всегда (sync_package пишет
    пакет, не коммитя): отказ по грязи не пускал бы на runner почти никогда."""
    if not (d.package / ".git").exists():
        raise Unavailable(f"пакет не найден: {d.package}")
    require_commits(d.package, {"пакет": sha})
    return git_out(d.package, "rev-parse", "--verify", f"{sha or 'HEAD'}^{{commit}}")


def require_commits(repo: Path, shas: dict[str, str]) -> None:
    """Каждый названный sha — коммит в repo, откуда его отправят; пустой — снимок или HEAD, они здесь."""
    for name, sha in shas.items():
        if sha and subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],
                                  capture_output=True, env=clean_git_env()).returncode:
            raise ForeignVersion(f"{name} {sha[:12]} нет в {repo}")


def push_refs(d: Door, repo: Path, name: str, refs: dict[str, str]) -> None:
    """push по АДРЕСУ паспорта (не по имени удалённого), хуки выключены; refs: имя ссылки → sha."""
    url = f"ssh://{d.address}/srv/runner/repo/{name}.git"
    env = clean_git_env(GIT_SSH_COMMAND=shlex.join(ssh_options(d)))
    argv = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "push", "-q", url,
            *(f"{sha}:{ref}" for ref, sha in refs.items())]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=PUSH_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        raise Unavailable(f"отправка версии в {name}: не уложилась в {PUSH_TIMEOUT_SEC} с") from None
    if done.returncode:
        # Последняя строка git push — всегда «failed to push some refs»: причина (какая ссылка,
        # чем отказано) — в строках выше, без них fallback в журнале runner немой.
        why = " | ".join(line.strip() for line in done.stderr.strip().splitlines()) or "?"
        raise Unavailable(f"отправка версии в {name}: код {done.returncode}: {why[:600]}")


def new_run_id() -> str:
    host = re.sub(r"[^A-Za-z0-9]+", "-", socket.gethostname()).strip("-") or "host"
    return f"{host}-{os.getpid()}-{time.time_ns()}"


def runner_conf() -> dict:
    import yaml
    path = config.корень_дерева(__file__) / "harness" / "config" / "runner.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def passport_texts() -> dict:
    """Паспорт задания: наши install.conf и harness.conf без вычеркнутых ключей и с путями коробки."""
    root, _ = passport()
    conf = runner_conf()
    strike, boxed = conf["паспорт"]["вычеркнуть"], conf["коробка"]
    texts = {}
    for name in ("install.conf", "harness.conf"):
        values = config.из_файла(f"{root}/{name}")
        kept = {k: v for k, v in values.items() if not any(fnmatch.fnmatchcase(k, p) for p in strike)}
        if name == "harness.conf":
            kept["REMOTE_RUNNER"] = ""
        else:
            # Только install.conf: pre-commit-gate.sh читает ключ из паспорта, не из окружения.
            kept["PRE_COMMIT_HERE_ONLY"] = " ".join(conf["здесь_pre_commit"])
        kept = {k: boxed.get(k, v) for k, v in kept.items()}
        texts[name] = "".join(f'{k}="{v}"\n' for k, v in kept.items())
    present = {k for text in texts.values() for k in config.из_текста(text)}
    texts["install.conf"] += "".join(f'{k}="{v}"\n' for k, v in boxed.items() if k not in present)
    return texts


# Правила паспорта — то, что решает, с чем коробка идёт: вычеркнутое, пути коробки, белый список среды.
# Значения harness.conf и список «здесь» сюда не входят: посторонний ключ конфига и имя, ушедшее
# здесь, — не повод начинать тень заново (§9.2).
PASSPORT_RULES = ("паспорт", "коробка", "среда")


def passport_rules_sha() -> str:
    conf = runner_conf()
    rules = {name: conf.get(name) for name in PASSPORT_RULES}
    return hashlib.sha256(json.dumps(rules, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def task_environment() -> dict:
    """Из окружения клиента уезжает только белый список runner.yaml; значение с переводом строки — нет."""
    rules = runner_conf()["среда"]
    return {name: value for name, value in sorted(os.environ.items())
            if name not in rules["запрет"] and any(fnmatch.fnmatchcase(name, p) for p in rules["шаблоны"])
            and "\n" not in value and "\0" not in value}


def build_passport(env: dict) -> dict:
    texts = passport_texts()
    with tempfile.TemporaryDirectory(prefix="mq-runner-passport-") as tmp:
        for name, text in texts.items():
            (Path(tmp) / name).write_text(text, encoding="utf-8")
        if not check_secrets(tmp):
            raise Unavailable("паспорт с секретом")
    canonical = json.dumps({"паспорт": texts, "среда": env}, sort_keys=True, ensure_ascii=False)
    return {**texts, "sha": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}


def build_job(d: Door, req: Request, run_id: str, subject: str, package_sha: str, master: MasterEntry) -> dict:
    env = task_environment()
    missing = [step["имя"] for step in req.stages if "потолок_с" not in step]
    if missing:
        raise SystemExit(f"remote-run: у ступеней {missing} нет потолок_с")
    return {"id": run_id, "вид": req.kind, "основа": req.base_commit, "предмет": subject,
            "база": req.range_base, "пакет": package_sha,
            "вход": {"коммит": master.commit, "груз_sha": master.cargo_sha},
            "ступени": [{k: v for k, v in step.items() if k != "потолок_с"} for step in req.stages],
            "потолки_с": {step["имя"]: step["потолок_с"] for step in req.stages},
            "ждать_места_с": number(d.values, "RUNNER_WAIT_SEC", 120),
            "среда": {**env, **gate_seconds.environment(log_root(d), req.stages)}, "семя": {},
            "паспорт": build_passport({k: v for k, v in env.items() if k not in runner_conf()["среда"]["предмета"]})}


def ssh_call(d: Door, *command: str, data: str | None = None, timeout: float):
    """Ответ входа runner или None, если ssh не уложился в предел."""
    try:
        # ssh читает stdin до EOF и съедает строки клиента тени; без данных — /dev/null.
        # input= вместе со stdin= даёт ValueError, поэтому второе — только при data is None.
        stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(ssh_argv(d, *command), **stdin, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
