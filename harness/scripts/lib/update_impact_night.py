# Часть scripts/update_impact.py: что unattended-upgrades поставит ночью само.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

# ── ночной карман unattended-upgrades (§3.5.1) ──────────────────────────────
UU_CONF = "/etc/apt/apt.conf.d/50unattended-upgrades"
OS_RELEASE = "/etc/os-release"
UU_LIST = re.compile(r"Unattended-Upgrade::(Allowed-Origins|Package-Blacklist)\s*\{(.*?)\};", re.S)
POLICY_RELEASE = re.compile(r"^\s*-?\d+ (https?://\S+) (\S+?)/\S*.*\n\s+release (\S+)", re.M)
NIGHT_UNKNOWN = "не знаю, что поставится ночью"


def without_comments(text):
    """Строки `//` выпадают целиком (так unattended-upgrades читает apt.conf), хвост после `;` — тоже."""
    kept = [re.sub(r"(?<=;)\s*//.*$", "", line) for line in text.splitlines() if not line.lstrip().startswith("//")]
    return "\n".join(kept)


def os_fields(text):
    return {key: value.strip().strip('"') for key, _, value in
            (line.partition("=") for line in text.splitlines()) if key and value}


def distro_id(fields):
    """Правило `lsb_release -i` (/usr/bin/lsb_release:66–77): NAME, если он и есть ID без учёта регистра, иначе ID с заглавной."""
    ident, name = fields.get("ID", ""), fields.get("NAME", "")
    return name if name.lower() == ident.lower() else ident[:1].upper() + ident[1:]


def parse_uu(text, fields):
    """(разрешённые «origin:карман», чёрный список) или строка-причина, почему список не знаем."""
    clean = without_comments(text)
    if "Origins-Pattern" in clean:
        return "в файле ключ Origins-Pattern: разбор его не судит"
    lists = {name: re.findall(r'"([^"]*)"', body) for name, body in UU_LIST.findall(clean)}
    if "Allowed-Origins" not in lists:
        return "в файле нет списка Allowed-Origins"
    allowed = [item.replace("${distro_id}", distro_id(fields)).replace("${distro_codename}", fields.get("VERSION_CODENAME", ""))
               for item in lists["Allowed-Origins"]]
    if any("*" in item for item in allowed):
        return "в списке Allowed-Origins образец со «*»: разбор его не судит"
    return set(allowed), lists.get("Package-Blacklist", [])


def policy_origins(text):
    """(адрес, карман) → origin из общего `apt-cache policy`: origin не выводится из имени ОС (чужой репозиторий с suite noble)."""
    origins = {}
    for url, suite, release in POLICY_RELEASE.findall(text):
        fields = dict(pair.partition("=")[::2] for pair in release.split(","))
        if fields.get("o"):
            origins[(url, suite)] = fields["o"]
    return origins


class NightPockets:
    """Поставит ли unattended-upgrades кандидата части ночью: True | False | None (список не знаем)."""

    def __init__(self, ctx):
        self.ctx, self.loaded, self.used = ctx, None, False

    def load(self):
        if self.loaded is None:
            try:
                uu = Path(os.environ.get("HARNESS_UU_CONF") or UU_CONF).read_text(encoding="utf-8")
                fields = os_fields(Path(os.environ.get("HARNESS_OS_RELEASE") or OS_RELEASE).read_text(encoding="utf-8"))
            except OSError as failed:
                self.loaded = f"файл не прочитан: {failed.filename}"
                return self.loaded
            self.loaded = parse_uu(uu, fields)
        return self.loaded

    def of(self, part):
        if (part.get("свежая") or {}).get("источник") != "apt":
            return False                # не из архива ОС (nodesource, npm, pypi): ночью не ставится никогда
        self.used = True
        known = self.load()
        if isinstance(known, str):
            return None
        allowed, blacklist = known
        package = sf.installed_name(part["свежая"].get("стоит_как", []), self.ctx) or part["свежая"]["пакет"]
        if any(re.match(pattern, package) for pattern in blacklist):
            return False
        general = sf.recorded_or_live(self.ctx, "apt-cache-policy.txt",
                                      lambda: sf.command_text(self.ctx, ["apt-cache", "policy"]))
        own = sf.recorded_or_live(self.ctx, "apt-cache-policy.txt",
                                  lambda: sf.command_text(self.ctx, ["apt-cache", "policy", package]))
        if isinstance(general, sf.Unknown) or isinstance(own, sf.Unknown):
            return None
        origins = policy_origins(general)
        return any(f"{origins[source]}:{source[1]}" in allowed
                   for source in sf.parse_policy_pockets(own, package) if source in origins)

    def summary(self):
        known = self.load() if self.used else None
        return None if not self.used else {"известно": not isinstance(known, str),
                                           "причина": known if isinstance(known, str) else None}
