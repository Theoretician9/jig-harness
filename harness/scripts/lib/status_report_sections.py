# Часть scripts/status-report.py: исполняется в его пространстве имён.
# Блоки текста: урезка строк, сворачивание, потерянные.


def clip(line: str, width: int) -> str:
    """Урезка по границе слова: обрубок посреди слова владелец читает как ошибку."""
    if len(line) <= width:
        return line
    head = line[:width - 1]
    if line[width - 1] != " " and " " in head:
        head = head[:head.rindex(" ")]
    # Служебное слово перед «…» — обрубок мысли; срезается вместе с тире.
    head = head.rstrip(" ,;:—-")
    while (trimmed := DANGLING_TAIL.sub("", head).rstrip(" ,;:—-")) != head:
        head = trimmed
    return head + "…"


def tasks_word(count: int) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return "задача"
    return "задачи" if count % 10 in (2, 3, 4) and count % 100 not in (12, 13, 14) else "задач"


class Section:
    """Блок отчёта: задачи (сколько показано — shown, остаток сворачивается), «прочее»."""

    def __init__(self, header: str, entries: list, loose: int, empty: str, steps: tuple = ()) -> None:
        self.header, self.entries, self.loose, self.empty = header, entries, loose, empty
        self.steps = list(steps)   # строки шагов машины: идут первыми и не сворачиваются
        self.shown = len(entries)
        self.bare = 0   # сколько показанных с конца идут одним заголовком, без примечаний

    @property
    def can_shrink(self) -> bool:
        return self.shown > 1 or (self.shown == 1 and self.bare == 0)

    def shrink(self) -> None:
        """Сперва примечания у последней показанной, затем сама она: граничная задача всегда идёт голым заголовком."""
        if self.bare == 0:
            self.bare = 1
        else:
            self.shown -= 1

    def hidden_keys(self) -> list:
        return [e.key for e in self.entries[self.shown:]]

    def lines(self, first_number: int, width: int) -> list:
        lines = [self.header] + [clip(step, width) for step in self.steps]
        for number, entry in enumerate(self.entries[:self.shown], first_number):
            lines.append(clip(f"{number}. {entry.title}", width))
            # Примечания не режутся: строка «делали:» с полным списком ролей — смысл отчёта.
            if number - first_number < self.shown - self.bare:
                lines += [f"   {note}" for note in entry.notes]
        hidden = len(self.entries) - self.shown
        if hidden:
            lines.append(f"ещё {hidden} {tasks_word(hidden)}")
        if self.loose:
            lines.append(f"прочее {self.loose}")
        return lines if len(lines) > 1 else lines + [self.empty]


class LostItem(NamedTuple):
    title: str
    model: str
    ts: datetime


def lost_items(lost: list, titles: dict, labels: dict, finished, continued) -> list:
    """По строке на задачу (самый ранний потерянный запуск); без задачи — по строке на запуск.
    Потеря — только брошенная работа: finished(запуск) — задача уже сделана; continued(запуск) —
    после него в задаче был новый запуск, работу доделывает другой (отчёт 19.11: «оборван, работу
    продолжили» в ⚠ владелец читал как тревогу, которой нет)."""
    firsts = {}
    for launch in lost:
        if not finished(launch) and not continued(launch):
            firsts.setdefault(launch.key or launch.call, launch)
    return [LostItem(titles.get(n.key, LOST_UNNAMED), label_of(labels, n.model), n.ts)
            for n in firsts.values()]


def lost_lines(lost: list, shown: int, width: int) -> list:
    """Заголовок и строки блока потерянных; пусто, если потерянных нет. Время не режется, название — да."""
    if not lost:
        return []
    lines = [LOST_HEADER]
    for item in lost[:shown]:
        fields = {"model": item.model, "clock": item.ts.astimezone().strftime("%H:%M")}
        line = LOST_LINE.format(title=item.title, **fields)
        if len(line) > width:
            room = width - len(LOST_LINE.format(title="…", **fields))
            line = LOST_LINE.format(title=clip(item.title, max(room, 1) + 1), **fields)
        lines.append(line)
    if len(lost) > shown:
        lines.append(LOST_MORE.format(count=len(lost) - shown))
    return lines
