# Часть scripts/stack_freshness.py: виды ответов, запуск команд и сравнение версий.
# Исполняется в пространстве имён stack_freshness.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


class Current(NamedTuple):
    version: Optional[str]


class NotInstalled(NamedTuple):
    reason: str


class Unreadable(NamedTuple):
    reason: str


class Latest(NamedTuple):
    version: str
    newer: list
    security: int
    since: Optional[dt.datetime]      # выход самого раннего из новых: с какого дня мы в отставании
    phased: bool = False
    installed: Optional[str] = None   # полный номер стоящего пакета, когда команда части его не печатает


class Unknown(NamedTuple):
    reason: str


class Registry(NamedTuple):
    parts: list
    general_os: list
    not_judged: dict


class Broken(NamedTuple):
    reason: str


class Answer(NamedTuple):
    yes: list
    no: list
    refusal: Optional[str]
    message_id: object = None
    hint: bool = False


def run_argv(argv, path=None):
    """(код, stdout, stderr); без shell. 127 — команды нет, а не «пустой ответ»."""
    env = dict(os.environ, LC_ALL="C")
    if path:
        env["PATH"] = path
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=TIMEOUT_SEC, env=env)
    except FileNotFoundError:
        return 127, "", f"нет команды {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"{argv[0]}: нет ответа за {TIMEOUT_SEC} с"
    return done.returncode, done.stdout, done.stderr


@dataclass
class Ctx:
    run: Callable
    now: dt.datetime
    sources: Optional[Path]
    state_dir: Path
    work_dir: Path
    boot_dir: Path = Path("/boot")
    reboot_file: Path = Path("/var/run/reboot-required")
    apt_history: Path = Path("/var/log/apt/history.log")
    apt_lists_stamp: Path = Path("/var/lib/apt/periodic/update-success-stamp")
    env_path: Optional[str] = None
    conf: dict = field(default_factory=dict)

    def exec(self, argv):
        return self.run(argv, self.env_path)


# ── версии ──────────────────────────────────────────────────────────────────
def valid_version(shape, text):
    # fullmatch, не match с `$`: `$` пропускает хвостовой перевод строки.
    return isinstance(text, str) and SHAPES[shape].fullmatch(text) is not None


def numeric_key(text):
    return tuple(int(x) for x in re.findall(r"[0-9]+", text))


def compare(shape, a, b, ctx):
    """1 если a новее b, -1 если старше, 0 если равны. apt — только dpkg: свой разбор врёт на `~` и эпохах."""
    if shape != "debian":
        return (numeric_key(a) > numeric_key(b)) - (numeric_key(a) < numeric_key(b))
    for relation, result in (("gt", 1), ("lt", -1)):
        code, _, err = ctx.exec(["dpkg", "--compare-versions", a, relation, b])
        if code == 0:
            return result
        if code not in (1,):
            raise RuntimeError(f"dpkg --compare-versions не отработал: код {code} {err[:60]}")
    return 0


def too_wide(text):
    return text[:40].replace("\n", "\\n")
