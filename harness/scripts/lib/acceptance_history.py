# Часть scripts/acceptance.py: чтение истории git и память ответов на одну сборку.
# Исполняется в пространстве имён acceptance.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции приёмки в пробе видна каждой части.

GIT_TRIES = 3
GIT_TIMEOUT_SEC = 120
# Запись ответов git режима --история: ключ «дерево + доводы git» → строки или None.
_recorded: dict | None = None
_slice_answers: dict | None = None


class HistoryUnread(Exception):
    """История git не прочитана: git молчал все попытки или без неё судить нечем."""


def _event(name: str, outcome: str, **data) -> None:
    events.emit("scripts/acceptance.py", name, outcome, journal="checks-slice", data=data)


def _history_key(корень: Path, args: tuple) -> str:
    return json.dumps([str(Path(корень).resolve()), *args], ensure_ascii=False)


def _answers_from_file() -> dict | None:
    """Ответы git из файла истории, который записал исполнитель вне среза: в срезе git
    ждёт память, и каждый его вызов — таймаут. Вне среза файл не читается."""
    global _slice_answers
    path = os.environ.get("HARNESS_GIT_HISTORY")
    if not path or not os.environ.get("HARNESS_IN_CHECKS_SLICE"):
        return None
    if _slice_answers is None:
        _slice_answers = json.loads(Path(path).read_text(encoding="utf-8"))
    return _slice_answers


def _git_answer(корень: Path, args: tuple) -> list[str] | None:
    """Живой git. Повторяется только молчание — таймаут и отказ запуска; код не 0 —
    ответ (merge-base --is-ancestor кодом 1 отвечает «не предок»), его не повторяют."""
    reason = ""
    for _ in range(GIT_TRIES):
        try:
            done = subprocess.run(["git", "-C", str(корень), "-c", "core.quotepath=false", *args],
                                  capture_output=True, text=True, timeout=GIT_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            reason = f"таймаут {GIT_TIMEOUT_SEC} с"
        except OSError as error:
            reason = f"{type(error).__name__}: {error}"
        else:
            return done.stdout.splitlines() if done.returncode == 0 else None
    if _recorded is not None:
        raise HistoryUnread(f"git {' '.join(args[:3])}: {reason}")
    return None


def _git_lines(корень: Path, *args: str) -> list[str] | None:
    """Строки вывода git; None — git ответил отказом или молчит. В срезе с файлом
    истории ответ берётся из файла; ключа нет — живой git и событие."""
    answers = _answers_from_file()
    if answers is None and _recorded is None:
        return _git_answer(корень, args)   # ключ не нужен: Path.resolve на каждый вызов стоил доске 47 с
    key = _history_key(корень, args)
    if answers is not None:
        if key in answers:
            return answers[key]
        _event("mutations.history-miss", "held", ключ=key)
    answer = _git_answer(корень, args)
    if _recorded is not None:
        _recorded[key] = answer
    return answer


def _task_commits(корень: Path, ид: str, path: str | None = None) -> list | None:
    """Коммиты задачи (по файлу); None — git молчит. Запись ответов в файл и чтение из него
    идут запросом одной задачи: общего прохода истории в файле нет."""
    shared = _recorded is None and _answers_from_file() is None
    return task_history.commits(корень, ид, path, read=_git_lines, shared=shared)


# Кэш живёт только внутри table_cache_scope (одна сборка доски); вне её — None,
# и таблица читается заново на каждый вызов. Ключ-строка — таблица корня,
# ключ-тройка — ответ `_once`.
_MUTATION_TABLES: dict[str, tuple] | None = None


@contextlib.contextmanager
def table_cache_scope():
    global _MUTATION_TABLES
    before, _MUTATION_TABLES = _MUTATION_TABLES, {}
    try:
        yield
    finally:
        _MUTATION_TABLES = before


def _once(что: str, корень: Path, имя: str, compute):
    """Ответ, зависящий только от файла или ревизии, а не от задачи: внутри
    table_cache_scope — один раз. Пустой (git молчал) не запоминается."""
    key = (что, str(корень), имя)
    if _MUTATION_TABLES is None or not _MUTATION_TABLES.get(key):
        answer = compute()
        if _MUTATION_TABLES is None:
            return answer
        _MUTATION_TABLES[key] = answer
    return _MUTATION_TABLES[key]
