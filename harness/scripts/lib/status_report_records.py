# Часть scripts/status-report.py: исполняется в его пространстве имён.
# Записи отчёта: запуск помощника, задача, коммит; разбор строк журнала и описаний.


class Launch:
    """Запуск помощника из журнала; задача — id из метки «Часть:», пусто — помощник без метки."""

    def __init__(self, row: dict, data: dict) -> None:
        raw = str(data.get("описание") or "")
        # Метка стоит в тексте заказа; хук кладёт её в data.часть, в описании её бывает только в старых строках.
        mark = TASK_MARK.search(f"{data.get('часть') or ''} {raw}")
        self.task = mark.group(1) if mark else ""
        self.call = data["вызов"]
        self.session = str(row.get("session") or "")
        self.parent = data.get("родитель") or ""
        self.ts = parse_time(row.get("ts"))
        self.desc = clean_desc(raw)
        self.kind = data.get("тип")
        self.model = str(data.get("модель") or "")
        self.finished_at = None
        self.fresh = True
        self.key = ""      # ключ задачи: id из метки, «дело:<вызов>» из русского описания, пусто — «прочее»

    @property
    def done(self) -> bool:
        return self.finished_at is not None

    @property
    def role(self) -> str:
        if self.kind == "harness-lead":
            return "вёл"
        if REVIEW_START.match(self.desc):
            return "проверка"
        if TEST_WORD.search(self.desc):
            return "тесты"
        if SCOUT_WORD.search(self.desc):
            return "разведка"
        return "код" if self.kind == "harness-worker" else "помощник"


class Task(NamedTuple):
    key: str
    members: list      # запуски по времени, без потерянных
    running: list      # из них идущие и свежие
    window: list       # из них работа окна: о ней «делали/делают»


class Commit(NamedTuple):
    ts: datetime
    subject: str


class Entry(NamedTuple):
    key: str
    title: str
    notes: list


def parse_time(value) -> datetime:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def clean_desc(text: str) -> str:
    """Без «Часть:», id карточек и ярлыка роли («Оркестратор:», старого «Управляющий:») — остальное остаётся."""
    text = CARD_ID.sub("", text).replace("Часть:", "")
    text = re.sub(r"^\s*(?:Оркестратор|Управляющий):\s*", "", text)
    text = re.sub(r"\s+", " ", text).strip(" :,-")
    return DANGLING_TAIL.sub("", text).strip() or DEFAULT_TITLE


def russian_only(text: str) -> str:
    """Описание без латинских слов: английские ярлыки запусков владельцу ничего не говорят."""
    original, stripped = text, LATIN_TOKEN.sub("", text)
    text = re.sub(r"\s+", " ", stripped).strip(" :,-")
    text = DANGLING_TAIL.sub("", text).strip()
    # Латиница была и осталась одна приставка или предлог («Пачка», «В спеках») — это обрубок, а не суть.
    if LATIN_TOKEN.search(original) and (len(text.split()) < 2 or STUB_HEAD.match(text)):
        return ""
    return text


def parse_labels(raw: str) -> dict:
    pairs = (item.split("=", 1) for item in raw.split(";") if "=" in item)
    return {k.strip(): v.strip() for k, v in pairs}


def label_of(labels: dict, model: str) -> str:
    # Модель вне STATUS_MODEL_LABELS называется своим id: выдуманная подпись — враньё.
    return labels.get(model) or model or "модель не названа"


def read_rows(path: Path):
    """Строки журнала; битое и чужое пропускается молча."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            yield row
