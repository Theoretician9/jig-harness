# Часть scripts/status-report.py: исполняется в его пространстве имён.
# Сборка отчёта под потолок, данные для --json и хвостовые строки.


def tone_ceiling(project: str) -> int | None:
    """Мягкий потолок вести из машинной строки TONE.md («<!-- потолки: мягкий=N … -->»); нет — None."""
    found = TONE_SOFT.search(read_text(Path(project) / TONE_FILE)) if project else None
    return int(found.group(1)) if found else None


def last_finish(rows: list) -> datetime | None:
    """Конец самой свежей работы в журнале, любой сессии и любого окна."""
    moments = [parse_time(r.get("ts")) for r in rows if r.get("event") == "agent.finish"]
    return max(moments, default=None)


def idle_phrase(quiet_from: datetime, finished: datetime | None, working: bool) -> str:
    """«Нового нет» с часами; помощники живы — «ничего не сдано, работа идёт»; в журнале нет ни одного
    конца — прежняя фраза."""
    clock = lambda moment: moment.astimezone().strftime("%H:%M")
    if working:
        return STILL_WORKING.format(since=clock(quiet_from))
    if finished is None:
        return NOTHING_NEW
    return IDLE_SINCE.format(since=clock(quiet_from), last=clock(finished))


class Report:
    """Отчёт целиком; shrink() сворачивает ровно настолько, чтобы текст влез в потолок."""

    def __init__(self, sections: list, lost: list, upcoming: list, fallback: str) -> None:
        self.sections, self.lost, self.upcoming, self.fallback = sections, lost, upcoming, fallback
        self.lost_shown = LOST_MAX
        self.width = LINE_MAX

    def text(self) -> str:
        parts, number = [], 1
        for section in self.sections:
            parts += section.lines(number, self.width)
            number += section.shown
        parts += lost_lines(self.lost, self.lost_shown, self.width) + [H_NEXT]
        parts += [clip(f"{number + i}. {t}", self.width) for i, t in enumerate(self.upcoming)] or [self.fallback]
        return "\n".join(parts)

    def shrink(self) -> bool:
        """Один шаг: примечания и задачи с конца большего блока, затем потерянные, затем ширина; False — нечего."""
        shrinkable = [sec for sec in self.sections if sec.can_shrink]
        if shrinkable:
            max(shrinkable, key=lambda sec: sec.shown).shrink()
        elif self.lost_shown > 1:
            self.lost_shown -= 1
        elif self.width > MIN_WIDTH:
            self.width -= 5
        else:
            return False
        return True


def assemble(report: Report, ceiling: int) -> str:
    while len(report.text()) > ceiling and report.shrink():
        pass
    return report.text()


@functools.lru_cache(maxsize=None)
def load_script(name: str, file: str):
    """Модуль с дефисом в имени файла — как у доски (build-board.py:load_script); один раз за запуск."""
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def line_titles(dev_map: dict) -> dict:
    """id карточки → название линии карты: подпись «часть чего», пока карты направлений нет."""
    return {t.get("id"): line.get("title") or line.get("id") or ""
            for line in dev_map.get("lines") or [] for t in line.get("tasks") or []}


def optional(what: str, build, empty):
    """Вызов чужого модуля, без которого статус живёт: подпись, полоса, «ждёт тебя».
    Сбой — empty и строка в stderr (tg_send.sh её не глушит): статус не падает, но и не молчит."""
    try:
        return build()
    # Широко намеренно: модуль чужой и грузится в процесс — его ConfigError, битый yaml, KeyError
    # на чужой схеме, SyntaxError правки соседа заранее не перечислить, а любой из них ронял бы
    # весь статус (tg_send.sh --статус зовёт только --json).
    except Exception as error:  # noqa: BLE001
        print(f"status-report: {what}: {type(error).__name__}: {str(error)[:200]}", file=sys.stderr)
        return empty


@functools.lru_cache(maxsize=1)
def gate():
    """(build-board.py, суждение гейта) — один раз за запуск, а не на каждую карточку."""
    board = load_script("build_board", "build-board.py")
    return board, board.load_gate()


def direction_names(dev_map: dict) -> dict:
    """id карточки → название направления. Нет модуля или конфига, конфиг сломан — пусто: статус
    из-за подписи падать не должен, подпись откатывается на линию карты."""
    package = Path(os.environ.get("HARNESS_DIRECTIONS") or HERE.parent / "harness" / "config" / "directions.yaml")
    if not (HERE / "build-directions.py").is_file() or not package.is_file():
        return {}

    def build() -> dict:
        module = load_script("build_directions", "build-directions.py")
        settings = module.load_config(package, module.local_layer())
        names = {d["id"]: d["название"] for group in settings["группы"] for d in group["направления"]}
        names[module.OTHER] = settings["прочее"]["название"]
        assigned = module.assign(dev_map.get("lines") or [], settings)
        return {c.get("id"): names[home] for home, group in assigned.items() for c in group}
    return optional("направления", build, {})


@functools.lru_cache(maxsize=1)
def board_steps() -> dict:
    """id карточки → шаги из снимка доски (build-board.py, крон */5): то же суждение гейта,
    уже посчитанное. Живой суд каждой сданной задачи стоил 0,5–16 с, и --json не кончался."""
    def build() -> dict:
        path = Path(config.panel_state_dir()) / "board.json"
        if not path.exists():  # снимка ещё нет — не поломка, карточки судит живой гейт
            return {}
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        return {t["id"]: t["шаги"] for t in snapshot.get("задачи") or [] if t.get("шаги")}
    return optional("снимок доски", build, {})


def stage_bar(card: dict) -> list:
    """Полоса стадий суждением гейта доски: пройдены / текущая (первая непройденная) / остались.
    Шаги «не положен этой задаче» не показываются. Гейт не прочёл бумаги — полосы нет, статус идёт."""
    if not card:
        return []
    steps = board_steps().get(card.get("id")) or \
        optional("полоса стадий", lambda: gate()[0].column(card, gate()[1])[2], None)
    if steps is None:
        return []
    bar, current_given = [], False
    for step in (s for s in steps if not str(s["почему"]).startswith("не положен")):
        if step["есть"] is True:
            state = "passed"
        elif not current_given:
            state, current_given = "current", True
        else:
            state = "left"
        bar.append({"step": step["шаг"], "state": state})
    return bar


def human(text: str) -> str:
    """Видимая строка без id карточек и переносов."""
    return re.sub(r"\s+", " ", CARD_ID.sub("", text or "")).strip()


def what_of(card: dict) -> str:
    """Что и зачем: первая фраза summary, не длиннее WHAT_MAX."""
    summary = human(str(card.get("summary") or ""))
    first = re.match(r"(.+?[.!?])(?:\s|$)", summary)
    return clip(first.group(1) if first else summary, WHAT_MAX)


def task_json(task: Task, titles: dict, cards: dict, labels: dict, parts: dict, lines: dict) -> dict:
    card = cards.get(task.key) or {}
    who = [{"model": label_of(labels, m.model), "role": m.role, "running": True} for m in task.running]
    return {"id": task.key, "title": human(titles[task.key]), "what": what_of(card),
            "part": human(parts.get(task.key) or lines.get(task.key) or ""),
            "status": card.get("status") or "", "stages": stage_bar(card), "who": who}


def waiting_json(dev_map: dict) -> tuple:
    """(до WAITING_MAX названий, всего решений) из work-queue.py:ждёт_владельца."""
    waiting = optional("ждёт тебя", lambda: load_script("work_queue", "work-queue.py").ждёт_владельца(dev_map),
                       {"имена": [], "решений": 0})
    return [{"title": human(name), "what": ""} for name in waiting["имена"][:WAITING_MAX]], waiting["решений"]


def account_line() -> str:
    """Строка «аккаунт: …» из account-switch.py --сейчас; профили не заведены или вызов не удался — строки нет."""
    try:
        done = subprocess.run([sys.executable, str(HERE / "account-switch.py"), "--сейчас"],
                              capture_output=True, text=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def abandoned_line(log_dir: str) -> str:
    """«брошено веток: N» из снимка дежурного очереди (lib/abandoned_branches.py); нет брошенных — строки нет."""
    try:
        count = len(json.loads((Path(log_dir) / ABANDONED_SNAPSHOT).read_text(encoding="utf-8"))["ветки"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return f"брошено веток: {count}" if count else ""


def unanswered_line(project: str) -> str:
    """«письма копий без ответа: …» из evolution-net.py проекта — та же строка, что на старте смены; сети нет — строки нет."""
    tool = Path(project) / "scripts" / "evolution-net.py"
    if not project or not tool.is_file():
        return ""
    try:
        done = subprocess.run([sys.executable, str(tool), "--без-ответа"], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return "письма копий не сосчитаны: счёт не уложился в срок"
    except OSError:
        return ""
    return "" if done.returncode else done.stdout.strip()
