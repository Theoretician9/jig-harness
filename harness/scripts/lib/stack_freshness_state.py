# Часть scripts/stack_freshness.py: текущая версия, состояние части и «мимо двери».
# Исполняется в пространстве имён stack_freshness.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ── текущая версия ──────────────────────────────────────────────────────────
def package_state(name, ctx):
    """True стоит | False нет | Unreadable. Код 0 без «install ok installed» — не «стоит»: у «un» он тоже 0."""
    code, out, err = ctx.exec(["dpkg-query", "-W", "-f=${Status}", name])
    if code == 0:
        return out.strip() == "install ok installed"
    if code == 1 and "no packages found" in err:
        return False
    return Unreadable(f"dpkg-query: код {code} {err.strip()[:60]}")


def installed_name(names, ctx):
    return next((n for n in names if package_state(n, ctx) is True), None)


def presence_package(value, ctx):
    names = [value] if isinstance(value, str) else value
    states = [package_state(n, ctx) for n in names]
    if True in states:
        return None
    unreadable = next((s for s in states if isinstance(s, Unreadable)), None)
    return unreadable or NotInstalled(f"пакета {' или '.join(names)} нет")


def presence_file(value, ctx):
    path = Path(value.replace("$STATE_DIR", str(ctx.state_dir)))
    return None if path.exists() else NotInstalled(f"файла {path} нет")


def presence_key(value, ctx):
    key, _, wanted = value.partition("=")
    return None if str(ctx.conf.get(key, "")) == wanted else NotInstalled(f"ключ {key} не {wanted}")


PRESENCE = {"пакет": presence_package, "файл": presence_file, "ключ": presence_key}


def read_current(part, ctx):
    for kind, value in (part.get("есть_если") or {}).items():
        verdict = PRESENCE[kind](value, ctx)
        if verdict is not None:
            return verdict
    spec = part.get("текущая")
    if spec is None:
        return Current(None)
    argv = [a.replace("$STATE_DIR", str(ctx.state_dir)) for a in spec["команда"]]
    code, out, err = ctx.exec(argv)
    if code != 0:
        return Unreadable(f"{argv[0]} вернула {code}: {err.strip()[:60]}")
    text = out.strip()
    if spec.get("образец"):
        found = re.match(spec["образец"], text)
        if not found:
            return Unreadable(f"вывод не по образцу: {too_wide(text)!r}")
        text = found.group(1) if found.groups() else found.group(0)
    if not valid_version(SOURCE_SHAPE[part["свежая"]["источник"]], text):
        return Unreadable(f"версия не той формы: {too_wide(text)!r}")
    return Current(text)


# ── состояние части ─────────────────────────────────────────────────────────
def is_deferred(deferred, part, latest):
    return isinstance(latest, Latest) and deferred.get(part["имя"]) == latest.version


def needs_patch_alarm(part, current, latest):
    return latest.security > 0 and part.get("критичность") == "высокая"


# Порядок строк — приоритет: первое сработавшее правило называет состояние.
STATE_RULES = [
    (lambda p, c, l, d: p.get("чьё") == "чужое", "чужое"),
    (lambda p, c, l, d: isinstance(c, NotInstalled), "не_стоит"),
    (lambda p, c, l, d: isinstance(c, Unreadable), "не_узнать_текущую"),
    (lambda p, c, l, d: isinstance(l, Unknown), "не_узнать_свежую"),
    (lambda p, c, l, d: not l.newer, "свежая"),
    (lambda p, c, l, d: l.phased, "поэтапно"),
    (lambda p, c, l, d: is_deferred(d, p, l), "отложено_владельцем"),
    (lambda p, c, l, d: needs_patch_alarm(p, c, l), "отстала_с_заплаткой"),
]


def classify(part, current, latest, deferred=None, prev=None):
    for rule, state in STATE_RULES:
        if rule(part, current, latest, deferred or {}):
            return state
    return "отстала"


# ── «обновлено мимо двери» ──────────────────────────────────────────────────
def apt_history_text(ctx):
    """Текст history.log (+ прошлая ротация); None — основной журнал не прочитан."""
    texts = []
    for path in (ctx.apt_history, ctx.apt_history.with_name(ctx.apt_history.name + ".1.gz")):
        opener = gzip.open if path.suffix == ".gz" else open
        try:
            with opener(path, "rt", encoding="utf-8") as handle:
                texts.append(handle.read())
        except OSError:
            if path == ctx.apt_history:
                return None
    return "\n".join(texts)


def door_verdict(part, previous, current, ctx):
    """('законно'|'мимо', заметка). До Ф3 двери установки нет, законна лишь ночная работа unattended-upgrade."""
    package = (part["свежая"] if part["свежая"]["источник"] == "apt" else {}).get("пакет")
    if not package:
        return "мимо", ""
    history = apt_history_text(ctx)
    if history is None:
        return "мимо", "журнал apt не прочитан"
    upgrade = re.compile(rf"(^|[ ,]){re.escape(package)}(:[a-z0-9]+)? \([^,)]+, {re.escape(current)}\)")
    for stanza in history.split("\n\n"):
        if "unattended-upgrade" in stanza and any(upgrade.search(l) for l in stanza.split("\n") if l.startswith("Upgrade:")):
            return "законно", "обновлено ночным обновлением Ubuntu"
    return "мимо", ""
