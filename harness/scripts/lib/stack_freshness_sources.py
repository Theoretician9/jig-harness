# Часть scripts/stack_freshness.py: источники свежих версий.
# Исполняется в пространстве имён stack_freshness.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ── источники: имя → функция чтения ─────────────────────────────────────────
def http_get(url, ctx):
    cache = ctx.work_dir / "кэш"
    key = hashlib.sha256(url.encode()).hexdigest()[:16]
    body_file, etag_file = cache / f"{key}.body", cache / f"{key}.etag"
    headers = {"User-Agent": "harness-stack-freshness"}
    if body_file.exists() and etag_file.exists():
        headers["If-None-Match"] = etag_file.read_text(encoding="utf-8").strip()
    etag = None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT_SEC) as answer:
            raw = answer.read(RESPONSE_LIMIT + 1)
            etag = answer.headers.get("ETag")
    except urllib.error.HTTPError as error:
        if error.code != 304 or not body_file.exists():
            return Unknown(f"источник ответил {error.code}")
        raw = body_file.read_bytes()
    except (OSError, http.client.HTTPException, ValueError) as error:
        # IncompleteRead и BadStatusLine — не OSError, InvalidURL — ValueError: без них обрыв валит весь замер.
        return Unknown(f"источник недоступен: {error}")
    if len(raw) > RESPONSE_LIMIT:
        return Unknown(f"ответ больше {RESPONSE_LIMIT} байт")
    if etag:
        try:
            cache.mkdir(parents=True, exist_ok=True)
            body_file.write_bytes(raw)
            etag_file.write_text(etag, encoding="utf-8")
        except OSError:
            pass                    # кэш — ускорение, а не данные: без него замер верен, только дороже
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return Unknown("ответ не в UTF-8")


def recorded_or_live(ctx, label, live):
    """Стенд кормит записанными ответами: файл на источник, нет файла — источник недоступен."""
    if ctx.sources is None:
        return live()
    path = ctx.sources / label
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return Unknown(f"источник недоступен: нет записи {label}")


def command_text(ctx, argv):
    code, out, err = ctx.exec(argv)
    return out if code == 0 else Unknown(f"{argv[0]} вернула {code}: {err.strip()[:60]}")


def parse_json(text, what):
    try:
        return json.loads(text)
    except ValueError:
        return Unknown(f"{what} не разобран")


def aware_date(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")) if "T" in text else \
        dt.datetime.fromisoformat(text).replace(tzinfo=dt.timezone.utc)


def newer_result(shape, current, versions, security, dates, ctx):
    """Общая сборка Latest: новые = строго новее текущей; самая ранняя дата — начало отставания."""
    newer = [v for v in versions if current is None or compare(shape, v, current, ctx) > 0]
    top = max(newer, key=numeric_key) if newer else current
    since = min((dates[v] for v in newer if v in dates), default=None)
    return Latest(top, sorted(newer, key=numeric_key), security, since)


def source_nodejs_dist(part, current, ctx):
    text = recorded_or_live(ctx, "nodejs-dist-index.json",
                            lambda: http_get("https://nodejs.org/dist/index.json", ctx))
    if isinstance(text, Unknown):
        return text
    index = parse_json(text, "индекс nodejs.org")
    if isinstance(index, Unknown):
        return index
    branch = str(part["свежая"]["ветка"])
    entries = {}
    for entry in index:
        version = entry.get("version") if isinstance(entry, dict) else None
        if isinstance(version, str) and PRERELEASE.search(version):
            continue
        if not isinstance(version, str) or not valid_version("semver", version[1:]):
            return Unknown(f"версия не той формы: {too_wide(str(version))!r}")
        if version[1:].split(".")[0] == branch:
            entries[version[1:]] = entry
    if not entries:
        return Unknown(f"в индексе нет ветки {branch}")
    result = newer_result("semver", current, list(entries), 0,
                          {v: aware_date(e["date"]) for v, e in entries.items() if isinstance(e.get("date"), str)}, ctx)
    security = sum(1 for v in result.newer if entries[v].get("security") is True)
    return result._replace(security=security)


def source_npm(part, current, ctx):
    package = part["свежая"]["пакет"]
    slug = package.split("/")[-1]
    version = recorded_or_live(ctx, f"npm-{slug}-version.txt",
                               lambda: command_text(ctx, ["npm", "view", package, "version"]))
    times = recorded_or_live(ctx, f"npm-{slug}-time.json",
                             lambda: command_text(ctx, ["npm", "view", package, "time", "--json"]))
    for answer in (version, times):
        if isinstance(answer, Unknown):
            return answer
    latest = version[:-1] if version.endswith("\n") else version
    if not valid_version("semver", latest):
        return Unknown(f"версия не той формы: {too_wide(latest)!r}")
    table = parse_json(times, "npm time")
    if isinstance(table, Unknown):
        return table
    # Только выпуски вида N.N.N: предварительные (-beta) выпуском для владельца не считаются.
    stable = {v: aware_date(t) for v, t in table.items() if valid_version("semver", v) and isinstance(t, str)}
    versions = [v for v in stable if numeric_key(v) <= numeric_key(latest)]
    return newer_result("semver", current, versions, 0, stable, ctx)


def source_pypi(part, current, ctx):
    package = part["свежая"]["пакет"]
    text = recorded_or_live(ctx, f"pypi-{package}.json",
                            lambda: http_get(f"https://pypi.org/pypi/{package}/json", ctx))
    if isinstance(text, Unknown):
        return text
    body = parse_json(text, "ответ pypi")
    if isinstance(body, Unknown):
        return body
    latest = (body.get("info") or {}).get("version")
    if not valid_version("semver", latest):
        return Unknown(f"версия не той формы: {too_wide(str(latest))!r}")
    versions = [v for v in (body.get("releases") or {}) if valid_version("semver", v)
                and numeric_key(v) <= numeric_key(latest)]
    return newer_result("semver", current, versions, 0, {}, ctx)


POLICY_VERSION = re.compile(r"^\s{1,5}(?:\*\*\*\s)?(\S+) \d+(?: \(phased [^)]*\))?\s*$")
POLICY_SOURCE = re.compile(r"^\s+\d+ https?://\S+ (\S+?)/")
POLICY_SOURCE_URL = re.compile(r"^\s+\d+ (https?://\S+) (\S+?)/")


def policy_block(text, package):
    """Строки блока пакета из `apt-cache policy`; None — блока нет."""
    lines = text.split("\n")
    try:
        start = lines.index(f"{package}:")
    except ValueError:
        return None
    block = []
    for line in lines[start + 1:]:
        if line and not line[0].isspace():
            break
        block.append(line)
    return block


def parse_policy(text, package):
    """(кандидат, стоящая, поэтапный, карман кандидата) из блока `apt-cache policy <пакет>`; None — блока нет.
    Стоящая None — пакет не стоит (Installed: (none))."""
    block = policy_block(text, package)
    if block is None:
        return None
    candidate = next((l.split(":", 1)[1].strip() for l in block if l.strip().startswith("Candidate:")), None)
    if not candidate or candidate == "(none)":
        return None
    installed = next((l.split(":", 1)[1].strip() for l in block if l.strip().startswith("Installed:")), "(none)")
    phased, pocket, inside = False, "", False
    for line in block:
        found = POLICY_VERSION.match(line)
        if found:
            inside = found.group(1) == candidate
            phased = phased or (inside and "(phased" in line)
            continue
        source = POLICY_SOURCE.match(line)
        if inside and source and not pocket:
            pocket = source.group(1)
    return candidate, None if installed == "(none)" else installed, phased, pocket


def parse_policy_pockets(text, package):
    """[(адрес, карман)] у ВСЕХ источников кандидата из блока `apt-cache policy <пакет>`; пусто — блока нет.
    parse_policy отдаёт только первый карман, а кандидат бывает сразу в -updates и -security."""
    block = policy_block(text, package) or []
    candidate = next((l.split(":", 1)[1].strip() for l in block if l.strip().startswith("Candidate:")), None)
    pockets, inside = [], False
    for line in block:
        found = POLICY_VERSION.match(line)
        if found:
            inside = found.group(1) == candidate
            continue
        source = POLICY_SOURCE_URL.match(line)
        if inside and source:
            pockets.append((source.group(1), source.group(2)))
    return pockets


def apt_lists_outdated(stamp_day, today):
    """Списки устарели, если дата штампа раньше вчерашней: правило check_stamp из apt.systemd.daily (календарные дни, не 24 ч)."""
    return stamp_day < today - dt.timedelta(days=1)


def stale_apt_lists(ctx):
    """Unknown, если списки apt не обновлялись ни вчера, ни сегодня: кандидат из старых списков равен установленной версии, и часть молча «свежая»."""
    try:
        moment = dt.datetime.fromtimestamp(ctx.apt_lists_stamp.stat().st_mtime, dt.timezone.utc)
    except OSError:
        return Unknown("apt-списки: штампа обновления нет")
    stamp_day = moment.astimezone(ctx.now.tzinfo).date()
    return Unknown("apt-списки не обновлялись ни вчера, ни сегодня") if apt_lists_outdated(stamp_day, ctx.now.date()) else None


def source_apt(part, current, ctx):
    stale = stale_apt_lists(ctx)
    if stale:
        return stale
    package = installed_name(part["свежая"].get("стоит_как", []), ctx) or part["свежая"]["пакет"]
    text = recorded_or_live(ctx, "apt-cache-policy.txt", lambda: command_text(ctx, ["apt-cache", "policy", package]))
    if isinstance(text, Unknown):
        return text
    parsed = parse_policy(text, package)
    if parsed is None:
        return Unknown(f"apt-cache не назвал кандидата для {package}")
    candidate, installed, phased, pocket = parsed
    if not valid_version("debian", candidate):
        return Unknown(f"версия не той формы: {too_wide(candidate)!r}")
    # Текущая из команды (`containerd --version`) без эпохи и ревизии, а Ubuntu выпускает
    # исправления безопасности сменой одной ревизии: кандидат судится по полному номеру
    # стоящего пакета. Пакета нет (runc внутри containerd.io) — полного номера тоже нет,
    # и кандидат урезается до формы команды, иначе равная версия всегда «новее».
    base, full = current, None
    if re.fullmatch(r"[0-9][0-9.]*", current):
        if installed:
            base = installed
            # Записи журнала изменений сравниваются с этим номером. Пакет из стоит_как — другой:
            # его номер с журналом пакета Ubuntu не сравним.
            full = installed if package == part["свежая"]["пакет"] else None
        else:
            candidate = re.sub(r"-[^-]*$", "", re.sub(r"^[0-9]+:", "", candidate))
    newer = [candidate] if compare("debian", candidate, base, ctx) > 0 else []
    return Latest(candidate if newer else full or current, newer, int(bool(newer) and pocket.endswith("-security")),
                  None, phased and bool(newer), full)


def source_apt_pending(part, current, ctx):
    """Общая строка ОС: сколько пакетов Ubuntu ждёт; чужие источники (sury, nginx.org) не считаются."""
    stale = stale_apt_lists(ctx)
    if stale:
        return stale
    text = recorded_or_live(ctx, "apt-list-upgradable.txt",
                            lambda: command_text(ctx, ["apt", "list", "--upgradable"]))
    if isinstance(text, Unknown):
        return text
    pockets = re.compile(part["свежая"].get("карман", "-(updates|security)$"))
    names, security = [], 0
    for line in text.split("\n"):
        found = re.match(r"^([^/\s]+)/(\S+)", line)
        if found and any(pockets.search(p) for p in found.group(2).split(",")):
            names.append(found.group(1))
            security += int(any(p.endswith("-security") for p in found.group(2).split(",")))
    return Latest("-", names, security, None)


def source_reboot(part, current, ctx):
    kernels = {}
    for path in ctx.boot_dir.glob("vmlinuz-*"):
        release = re.match(r"vmlinuz-([0-9]+\.[0-9]+\.[0-9]+-[0-9]+)", path.name)
        if release:
            kernels[release.group(1)] = path
    if not kernels:
        return Unknown(f"ядер в {ctx.boot_dir} нет")
    newest = max(kernels, key=numeric_key)
    waiting = ctx.reboot_file.exists()
    behind = numeric_key(newest) > numeric_key(current) or waiting
    marker = ctx.reboot_file if waiting else kernels[newest]
    since = dt.datetime.fromtimestamp(marker.stat().st_mtime, dt.timezone.utc) if behind else None
    # Заплатки ядра внутри этой перезагрузки, но «с заплаткой» она не называется:
    # вне очереди о ней не пишем, решение о перезагрузке всегда за владельцем.
    return Latest(newest, [newest] if behind else [], 0, since)


SOURCES = {"apt": source_apt, "apt-ждущие": source_apt_pending, "npm": source_npm,
           "nodejs-dist": source_nodejs_dist, "pypi": source_pypi, "перезагрузка": source_reboot}


def read_latest(part, current, ctx):
    try:
        return SOURCES[part["свежая"]["источник"]](part, current, ctx)
    except RuntimeError as error:
        return Unknown(str(error))
    except Exception as error:  # noqa: BLE001 — граница с чужими данными: любой разбор ответа не должен ронять замер остальных частей
        return Unknown(f"ответ источника не разобран: {type(error).__name__}: {too_wide(str(error))}")
