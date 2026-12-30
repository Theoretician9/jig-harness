# Часть scripts/evolution-net.py: настройки из harness.conf и паспорта, формы имён и ключей, вызов git, забор из общего репозитория.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# Причина отказа и путь, которые идут в журнал и состояние, — чужие данные: без
# потолка коммит X раздувает их своим именем файла.
TEXT_MAX = 200
DIR_FORM = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
# re.ASCII: без него \d пропускает цифры Unicode (٢٠٢٦-…) — у двери копии и у суда хозяина.
# Суть имени: точка законна (номер версии `0.15.0`), но не в начале и не двойная — «..» и «/»
# не проходят, скрытым компонентом имя не станет. Двойную точку ловит и стык с расширением.
GIST = r"(?!\.)(?!.*\.\.)[a-z0-9.-]{1,80}"
FILE_FORM = re.compile(rf"^\d{{4}}-\d{{2}}-\d{{2}}-{GIST}\.md$", re.ASCII)
MAIL_FORM = re.compile(rf"^\d{{4}}-\d{{2}}-\d{{2}}-[A-Za-z0-9_-]{{1,64}}-{GIST}\.md$", re.ASCII)
# Патч копии хозяину — каталог в ящике ЭТОЙ копии: `почта/<эта копия>/<дата>-<от>-<суть>/<путь>`.
# Внутри каждый компонент без точки в начале (скрытое из обзора и `.git*` не проходят), глубина
# внутри каталога не больше PATCH_DEPTH.
PATCH_DIR_FORM = re.compile(r"^\d{4}-\d{2}-\d{2}-[A-Za-z0-9_-]{1,64}-[a-z0-9-]{1,80}$")
PATCH_PART = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}$")
PATCH_DEPTH = 6
PATCH_README = "README.md"
# Строка списка подписантов копий: `<principal> [namespaces="git" ]ssh-ed25519 <base64>`.
# Всё прочее отбрасывается: principal хозяина или `*` в чужой строке дал бы чужому
# ключу права хозяина (факт 4 плана).
SIGNER_LINE = re.compile(r'^([A-Za-z0-9_-]{1,64}) (?:namespaces="git" )?ssh-ed25519 [A-Za-z0-9+/=]+$')
SHA_FORM = re.compile(r"^[0-9a-f]{40}$")
KINDS = ("косяк", "задача", "фикс", "вопрос", "ответ", "патч")
GIT_NAME = "HarnessEvolution"
SIGNERS_PATH = "серверы/allowed_signers"
MAIL_ANSWER_KEYS = ("статус:".encode(), "ответ:".encode())
KEY_KIND = "ключ-сети"
U_REFUSAL = "отказ: U"
SSHSIG_MAGIC = b"SSHSIG"


class Refusal(Exception):
    """Отказ с кодом выхода: печатается одной строкой, без трассировки."""

    def __init__(self, code: int, text: str) -> None:
        super().__init__(text)
        self.code, self.text = code, text


# ── настройки ───────────────────────────────────────────────────────────────

class Settings(NamedTuple):
    clone: Path
    key: Path
    url: str
    role: str
    max_entry: int
    max_patch: int
    max_commits: int
    max_files: int
    max_cards: int
    max_anchor_paths: int
    fetch_timeout: int
    fetch_max: int
    map_line: str
    project: Path
    project_name: str
    log_dir: Path
    state: Path
    map: Path
    archive: Path
    starter: Path
    public_build: str
    letter_hook: str


def state_home(subdir: str) -> Path:
    """Каталог состояния — выбор config.agent_state_path: root-овый STATE_DIR копии без
    подкаталога валил --читать (находка CF). Отказ agent-state — отказ двери с путём."""
    try:
        return Path(agent_state_path(subdir))
    except PermissionError as err:
        raise Refusal(NOT_READY, str(err))


def load_settings() -> Settings:
    """Значения — из harness.conf и паспорта; умолчаний в коде нет, нет ключа —
    отказ с его именем: значение живёт в одном месте."""
    conf = конфиг(путь_harness_conf())
    passport = конфиг()

    def need(name: str) -> str:
        value = (conf.get(name) or "").strip()
        if not value:
            raise Refusal(NOT_READY, f"нет ключа {name} в harness.conf")
        return value

    def number(name: str) -> int:
        value = need(name)
        if not value.isdigit():
            raise Refusal(NOT_READY, f"ключ {name} не число")
        return int(value)

    project = Path(passport["PROJECT_DIR"])
    subdir = need("EVOLUTION_STATE_SUBDIR")
    if "/" in subdir or ".." in subdir or subdir.startswith("."):
        raise Refusal(NOT_READY, "EVOLUTION_STATE_SUBDIR — простое имя каталога под STATE_DIR, без / и ..")
    starter = (conf.get("STARTER_DIR") or "").strip() or \
        f"/home/{passport.get('AGENT_USER', 'agent')}/starter/STARTER-PACKAGE"
    return Settings(
        clone=Path(os.path.realpath(os.path.expanduser(need("EVOLUTION_DIR")))),
        key=Path(os.path.expanduser(need("EVOLUTION_KEY"))),
        url=need("EVOLUTION_REMOTE_URL"), role=need("EVOLUTION_ROLE"),
        max_entry=number("EVOLUTION_MAX_ENTRY_BYTES"),
        max_patch=number("EVOLUTION_MAX_PATCH_BYTES"), max_commits=number("EVOLUTION_MAX_COMMITS_PER_TICK"),
        max_files=number("EVOLUTION_MAX_FILES_PER_COMMIT"), max_cards=number("EVOLUTION_MAX_CARDS_PER_TICK"),
        max_anchor_paths=number("EVOLUTION_MAX_ANCHOR_PATHS"),
        fetch_timeout=number("EVOLUTION_FETCH_TIMEOUT"), fetch_max=number("EVOLUTION_FETCH_MAX_BYTES"),
        map_line=need("EVOLUTION_MAP_LINE"), project=project, project_name=passport["PROJECT_NAME"],
        log_dir=Path(passport["LOG_DIR"]),
        state=Path(os.environ.get("EVOLUTION_STATE") or state_home(subdir) / "evolution-net.json"),
        map=Path(os.environ.get("HARNESS_DEVMAP") or project / "dev-map.yaml"),
        archive=Path(os.environ.get("DEVMAP_ARCHIVE") or project / "docs" / "dev-map-archive.yaml"),
        starter=Path(starter), public_build=(conf.get("PUBLIC_BUILD_DIR") or "").strip(),
        letter_hook=(conf.get("EVOLUTION_LETTER_HOOK") or "").strip())


COPY_DOOR = "копия шлёт находку: --находка <файл> → sha, затем --отправить <sha>"
ROLE_WORDS = {"host": "хозяина", "copy": "копии"}


def require_ready(cfg: Settings, roles: tuple = ("host",)) -> None:
    if cfg.role not in roles:
        where = " и ".join(ROLE_WORDS.get(role, role) for role in roles)
        tail = f"; {COPY_DOOR}" if cfg.role == "copy" else ""
        raise Refusal(NOT_READY, f"роль {cfg.role}: этот режим только у {where}{tail}")
    if not (cfg.clone / ".git").exists():
        raise Refusal(NOT_READY, "нет клона общего репозитория (EVOLUTION_DIR)")
    if not cfg.key.is_file():
        raise Refusal(NOT_READY, "нет ключа входа и подписи (EVOLUTION_KEY)")


def host_file(cfg: Settings) -> Path:
    return cfg.project / "harness" / "config" / "evolution-host.pub"


def host_line(cfg: Settings) -> str:
    """Единственная строка корня доверия из пакета; её первое поле — principal хозяина."""
    try:
        lines = [x for x in host_file(cfg).read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError:
        lines = []
    if not lines:
        raise Refusal(NOT_READY, f"нет корня доверия {host_file(cfg)}")
    return lines[0]


# ── git: один вызов на все ──────────────────────────────────────────────────

class GitError(Exception):
    pass


def git_env() -> dict:
    """Окружение git из белого списка: GIT_DIR, GIT_INDEX_FILE, глобальный
    insteadOf и pushurl зовущего уводили git в проект или чужой репозиторий."""
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL") if k in os.environ}
    env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"})
    return env


def git_run(repo: Path, *args: str, input: bytes | None = None, timeout: int = 120,
            config: tuple = (), index: Path | None = None,
            fsize: int | None = None) -> subprocess.CompletedProcess:
    env = git_env()
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    cmd = ["git", "-C", str(repo)]
    for pair in config:
        cmd += ["-c", pair]
    limit = (lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))) if fsize else None
    return subprocess.run(cmd + list(args), input=input, env=env, capture_output=True,
                          timeout=timeout, preexec_fn=limit)


def git(repo: Path, *args: str, **kw) -> bytes:
    done = git_run(repo, *args, **kw)
    if done.returncode:
        last = done.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["?"]
        raise GitError(f"git {args[0]} код {done.returncode}: {last[0][:200]}")
    return done.stdout


def git_text(repo: Path, *args: str, **kw) -> str:
    return git(repo, *args, **kw).decode(errors="replace").strip()


def net_config(cfg: Settings) -> tuple:
    return (f"core.sshCommand=ssh -i {shlex.quote(str(cfg.key))} -o IdentitiesOnly=yes",)


def redirect_refusal(cfg: Settings) -> str | None:
    """Конфиг клона читается с --includes: подключённый файл — тот же конфиг."""
    found = git_run(cfg.clone, "config", "--local", "--includes", "--name-only", "--get-regexp", CLONE_REDIRECT)
    if found.returncode == 0:
        names = ", ".join(sorted(set(found.stdout.decode(errors="replace").split())))
        return visible(f"в конфиге клона заданы {names} (include.*, url.*, remote.*.pushurl, core.hooksPath, core.fsmonitor, filter.*)")[:TEXT_MAX]
    return None


def fetch_problem(cfg: Settings) -> str | None:
    """Свежий origin/main по закреплённому адресу, под потолками времени и размера
    пака. Причина неудачи — строкой, None — получено."""
    try:
        done = git_run(cfg.clone, "fetch", "-q", cfg.url, "+refs/heads/main:refs/remotes/origin/main",
                       timeout=cfg.fetch_timeout, config=net_config(cfg), fsize=cfg.fetch_max)
    except subprocess.TimeoutExpired:
        return f"fetch не прошёл: таймаут {cfg.fetch_timeout} с"
    if done.returncode:
        last = done.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["?"]
        return visible(f"fetch не прошёл: код {done.returncode}: {last[0]}")[:TEXT_MAX]
    return None


def refuse_redirect(cfg: Settings) -> None:
    redirect = redirect_refusal(cfg)
    if redirect:
        raise Refusal(DOOR_REFUSED, f"отказ: {redirect}")


def fetch(cfg: Settings) -> None:
    refuse_redirect(cfg)
    problem = fetch_problem(cfg)
    if problem:
        raise Refusal(NO_NETWORK, problem)
