# Часть scripts/update_impact.py: чтение источников изменений: страницы, журналы, вырезка записей новее текущей версии.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

PAGES_MAX = 5                       # страниц выпусков GitHub за прогон: 31 выпуск claude-code — 2 страницы по 20
CLASS_ORDER = ("безопасность", "ломающее", "новое", "исправление")
ATTENTION = sf.STATE_OF_ATTENTION
GITHUB_REPO = re.compile(r"github\.com/([^/\s]+)/([^/\s#?]+)")
API_REPO = re.compile(r"/repos/([^/]+)/([^/]+)/")
CHANGELOG_HEADER = re.compile(r"^(\S+) \(([^)\s]+)\) ([^;\n]+);", re.M)
CHANGELOG_SIGNED = re.compile(r"^ -- .*>  (.+)$", re.M)


class Entry(NamedTuple):
    version: str
    text: str
    pocket: str = ""                # дистрибутив записи changelog: noble-updates, noble-security
    security: bool = False          # признак источника помимо слов (security: true в индексе node)
    date: Optional[str] = None


class SourceFailed(Exception):
    """Источник не дал записей; entries — что успели узнать до отказа (для классов без текста)."""

    def __init__(self, reason, entries=()):
        super().__init__(reason)
        self.reason, self.entries = reason, list(entries)


class Reader:
    """Одно место чтения источника: считает запросы и держит предел ответа и для записанных текстов."""

    def __init__(self, ctx):
        self.ctx, self.requests = ctx, 0

    def text(self, label, live, whole_limit=True):
        """whole_limit=False — предел судит вызывающий (журнал apt: вырезку, а не всю историю пакета)."""
        self.requests += 1
        answer = sf.recorded_or_live(self.ctx, label, live)
        if isinstance(answer, sf.Unknown):
            raise SourceFailed(answer.reason)
        if whole_limit and len(answer.encode("utf-8")) > sf.RESPONSE_LIMIT:
            raise SourceFailed(f"ответ больше {sf.RESPONSE_LIMIT} байт")
        return answer

    def json(self, label, live):
        try:
            return json.loads(self.text(label, live))
        except ValueError:
            raise SourceFailed(f"{label} не разобран") from None


# ── вырезка ─────────────────────────────────────────────────────────────────
def cut(shape, entries, current, fresh, ctx):
    """Записи СТРОГО новее текущей и не новее свежей: единственное место обеих границ."""
    return [e for e in entries
            if sf.compare(shape, current, e.version, ctx) < 0
            and sf.compare(shape, e.version, fresh, ctx) <= 0]


def take_through_current(shape, stream, current, ctx):
    """Записи от новых к старым до первой не новее текущей включительно: дальше читать незачем."""
    taken = []
    for entry in stream:
        taken.append(entry)
        if sf.compare(shape, entry.version, current, ctx) <= 0:
            break
    return taken


# ── источники: вид → функция (reader, часть, изменения, текущая, свежая) → записи ──
def signed_date(body):
    """Дата подписи записи (` -- Имя <почта>  дата`): apt-cache дат не даёт, а без них заплатка пакета не стареет."""
    signed = CHANGELOG_SIGNED.search(body)
    try:
        return parsedate_to_datetime(signed.group(1)).date().isoformat() if signed else None
    except ValueError:
        return None


def changelog_entries(text):
    heads = list(CHANGELOG_HEADER.finditer(text))
    for head, after in zip(heads, heads[1:] + [None]):
        body = text[head.end():after.start() if after else len(text)]
        yield Entry(head.group(2), body, pocket=head.group(3), date=signed_date(body))


def apt_changelog(reader, part, spec, current, fresh):
    package = part["свежая"]["пакет"]
    argv = spec["адрес"].format(пакет=package).split()
    text = reader.text(f"apt-changelog-{package}.txt", lambda: sf.command_text(reader.ctx, argv), whole_limit=False)
    taken = take_through_current("debian", changelog_entries(text), current, reader.ctx)
    newer = taken[:-1] if taken and sf.compare("debian", taken[-1].version, current, reader.ctx) <= 0 else taken
    if sum(len(e.text.encode("utf-8")) for e in newer) > sf.RESPONSE_LIMIT:
        raise SourceFailed(f"записи новее текущей больше {sf.RESPONSE_LIMIT} байт")
    return taken


def release_pages(reader, owner, repo, address):
    """Выпуски GitHub страницами от новых к старым; пустая страница — конец, предел страниц — отказ."""
    for page in range(1, PAGES_MAX + 1):
        url = address.format(страница=page)
        items = reader.json(f"github-releases-{owner}-{repo}-{page}.json", lambda: sf.http_get(url, reader.ctx))
        if not items:
            return
        for item in items:
            version = str(item.get("tag_name", "")).lstrip("v")
            if sf.valid_version("semver", version) and not item.get("draft") and not item.get("prerelease"):
                yield Entry(version, item.get("body") or "", date=(item.get("published_at") or "")[:10] or None)
    raise SourceFailed(f"выпуски не кончились за {PAGES_MAX} страниц: текущая версия не найдена")


def github_releases(reader, part, spec, current, fresh):
    owner, repo = API_REPO.search(spec["адрес"]).groups()
    return take_through_current("semver", release_pages(reader, owner, repo, spec["адрес"]), current, reader.ctx)


def pypi_releases(reader, part, spec, current, fresh):
    package = part["свежая"]["пакет"]
    info = reader.json(f"pypi-{package}.json", lambda: sf.http_get(f"https://pypi.org/pypi/{package}/json", reader.ctx))
    urls = ((info.get("info") or {}).get("project_urls") or {}).values()
    found = next((m for m in map(GITHUB_REPO.search, urls) if m), None)
    if not found:
        raise SourceFailed(f"в project_urls pypi {package} нет адреса GitHub")
    owner, repo = found.group(1), found.group(2).removesuffix(".git")
    address = f"https://api.github.com/repos/{owner}/{repo}/releases?per_page=20&page={{страница}}"
    return take_through_current("semver", release_pages(reader, owner, repo, address), current, reader.ctx)


def node_index_entries(index, branch):
    for item in index:
        version = str(item.get("version", "")).lstrip("v")
        if sf.valid_version("semver", version) and version.split(".")[0] == branch:
            yield Entry(version, "", security=item.get("security") is True, date=item.get("date"))


def nodejs_index(reader, part, spec, current, fresh):
    """Признак безопасности — из index.json; текст — выпуск GitHub по тегу, только для заплаток."""
    index = reader.json("nodejs-dist-index.json", lambda: sf.http_get("https://nodejs.org/dist/index.json", reader.ctx))
    entries = cut("semver", node_index_entries(index, str(part["свежая"]["ветка"])), current, fresh, reader.ctx)
    owner, repo = API_REPO.search(spec["адрес"]).groups()
    texts, missing = {}, []
    for entry in (e for e in entries if e.security):
        label = f"github-release-{owner}-{repo}-v{entry.version}.json"
        url = spec["адрес"].format(версия=entry.version)
        try:
            texts[entry.version] = reader.json(label, lambda: sf.http_get(url, reader.ctx)).get("body") or ""
        except SourceFailed:
            missing.append(entry.version)
    entries = [e._replace(text=texts.get(e.version, "")) for e in entries]
    if missing:
        raise SourceFailed(f"текста выпуска нет: {', '.join(missing)}", entries)
    return entries


KINDS = {"apt-changelog": ("debian", apt_changelog), "github-releases": ("semver", github_releases),
         "nodejs-index": ("semver", nodejs_index), "pypi": ("semver", pypi_releases)}
