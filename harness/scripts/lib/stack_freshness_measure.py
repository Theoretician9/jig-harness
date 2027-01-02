# Часть scripts/stack_freshness.py: замер, реестр и файлы состояния.
# Исполняется в пространстве имён stack_freshness.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ── замер ───────────────────────────────────────────────────────────────────
def days_between(now, since):
    return None if since is None else max(0, (now - since).days)


def measure_part(part, ctx, deferred, prev_row):
    current = read_current(part, ctx)
    latest = None
    if isinstance(current, Current):
        latest = read_latest(part, current.version, ctx)
    state = classify(part, current, latest, deferred)
    row = {"имя": part["имя"], "текущая": getattr(current, "version", None), "свежая": None,
           "выпусков_новее": 0, "безопасности": 0, "суток_отставания": None, "состояние": state,
           "когда": ctx.now.isoformat()}
    if isinstance(latest, Latest):
        row.update({"текущая": latest.installed or row["текущая"], "свежая": latest.version, "выпусков_новее": len(latest.newer),
                    "безопасности": latest.security, "суток_отставания": days_between(ctx.now, latest.since)})
    reason = next((x.reason for x in (current, latest) if isinstance(x, (Unknown, Unreadable, NotInstalled))), "")
    if reason:
        row["причина"] = reason
    if state == "не_узнать_свежую":
        row["не_узнать_с"] = (prev_row or {}).get("не_узнать_с") or row["когда"]
    moved = (prev_row and prev_row.get("текущая") and row["текущая"] and prev_row["текущая"] not in (row["текущая"], getattr(current, "version", None))
             and part["свежая"]["источник"] not in DOOR_NOT_WATCHED)
    if moved:
        verdict, note = door_verdict(part, prev_row["текущая"], row["текущая"], ctx)
        row["заметка"] = note
        if verdict == "мимо":
            row["состояние"] = "обновлено_мимо_двери"
            row["было"] = prev_row["текущая"]
    return row


def measure(parts, ctx, prev=None, deferred=None):
    prev = prev or {}
    return [measure_part(part, ctx, deferred or {}, prev.get(part["имя"])) for part in parts]


def judged(rows):
    return [r for r in rows if r["состояние"] != "чужое"]


def exit_code(rows):
    if not judged(rows) or any(r["состояние"] == "не_узнать_текущую" for r in rows):
        return 2
    return 0


def python_minor():
    """Минор интерпретатора, на котором идёт замер: часть python3 меряет пакет python3.<минор>, не метапакет (его журнал — пересборка без изменений)."""
    return os.environ.get("HARNESS_STACK_PY_MINOR") or str(sys.version_info[1])


def fill_minor(value, minor):
    if isinstance(value, str):
        return value.replace("{минор}", minor)
    if isinstance(value, list):
        return [fill_minor(item, minor) for item in value]
    if isinstance(value, dict):
        return {key: fill_minor(item, minor) for key, item in value.items()}
    return value


def load_registry(path):
    try:
        data = copy_layer.load_registry("stack", path)
    except (OSError, yaml.YAMLError) as error:
        return Broken(f"реестр не прочитан: {error}")
    if not isinstance(data, dict) or not isinstance(data.get("части"), list):
        return Broken("в реестре нет списка «части»")
    for part in data["части"]:
        if not (isinstance(part, dict) and isinstance(part.get("имя"), str)
                and isinstance(part.get("свежая"), dict) and part["свежая"].get("источник") in SOURCES):
            return Broken(f"часть без имени или с неизвестным источником: {str(part)[:60]}")
    minor = python_minor()
    for part in data["части"]:
        for field_name in ("текущая", "свежая"):
            part[field_name] = fill_minor(part.get(field_name), minor)
    return Registry(data["части"], data.get("в_общей_строке_ОС") or [], data.get("не_судим") or {})


def format_rows(rows):
    lines = []
    for r in rows:
        days = "?" if r["суток_отставания"] is None else r["суток_отставания"]
        line = (f"{r['имя']} {r['состояние']} {r['текущая'] or '?'} → {r['свежая'] or '?'} "
                f"выпусков_новее={r['выпусков_новее']} безопасности={r['безопасности']} суток={days}")
        lines.append(line + (f" причина={r['причина']}" if r.get("причина") else ""))
    count = len(judged(rows))
    lines.append(f"судимых частей {count}" if count else "судить нечего: 0")
    return lines


# ── файлы состояния ─────────────────────────────────────────────────────────
@dataclass
class Env:
    ctx: Ctx
    log_dir: Path
    project_dir: Path
    owner_tz: str
    neighbours: list
    registry_path: Path

    @property
    def stack_dir(self):
        return self.log_dir / "stack"


def build_env():
    install = config.конфиг()
    conf = dict(config.из_файла(config.путь_harness_conf()))
    for key in ("OWNER_TZ", "STACK_NEIGHBOURS", "AUTO_REBOOT_IN_ROTATION"):
        conf[key] = os.environ.get(key) or conf.get(key, "")
    owner_tz = conf["OWNER_TZ"]
    if owner_tz:
        os.environ["TZ"] = owner_tz
        time.tzset()
    stamp = os.environ.get("HARNESS_STACK_NOW")
    now = (dt.datetime.fromisoformat(stamp) if stamp else dt.datetime.now(dt.timezone.utc)).astimezone()
    here = Path(__file__).resolve().parent
    registry = os.environ.get("HARNESS_STACK_REGISTRY")
    if not registry:
        registry = next((str(c) for c in (here.parent / "harness" / "config" / "stack.yaml",
                                          here.parent / "config" / "stack.yaml") if c.is_file()), "")
    sources = os.environ.get("HARNESS_STACK_SOURCES")
    ctx = Ctx(run=run_argv, now=now, sources=Path(sources) if sources else None,
              state_dir=Path(install["STATE_DIR"]),
              work_dir=Path(install["LOG_DIR"]) / "stack",
              boot_dir=Path(os.environ.get("HARNESS_STACK_BOOT_DIR", "/boot")),
              reboot_file=Path(os.environ.get("HARNESS_STACK_REBOOT_FILE", "/var/run/reboot-required")),
              apt_history=Path(os.environ.get("HARNESS_APT_HISTORY", "/var/log/apt/history.log")),
              apt_lists_stamp=Path(os.environ.get("HARNESS_STACK_APT_LISTS_STAMP",
                                                  "/var/lib/apt/periodic/update-success-stamp")),
              conf=dict(install, **conf))
    return Env(ctx, Path(install["LOG_DIR"]), Path(install.get("PROJECT_DIR") or project_root(here.parent)),
               owner_tz, conf["STACK_NEIGHBOURS"].split(), Path(registry))


def write_json_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def read_state_file(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def log_line(env, text):
    env.log_dir.mkdir(parents=True, exist_ok=True)
    with open(env.log_dir / "stack-watch.log", "a", encoding="utf-8") as out:
        out.write(f"{env.ctx.now.strftime('%Y-%m-%d %H:%M:%S')}  {text}\n")


def recommended_count(rows, deferred):
    return sum(1 for r in rows if r["состояние"] in STATE_OF_ATTENTION + ("обновлено_мимо_двери",)
               and deferred.get(r["имя"]) != r["свежая"])


def command_measure(env):
    registry = load_registry(env.registry_path)
    if isinstance(registry, Broken):
        print(f"реестр не разобран: {registry.reason}")
        return 2, []
    old = read_state_file(env.stack_dir / "замер.json") or {}
    prev = {r["имя"]: r for r in old.get("части", [])}
    deferred = old.get("отложено", {})
    rows = measure(registry.parts, env.ctx, prev, deferred)
    code = exit_code(rows)
    if not judged(rows):
        return code, rows
    events = [e for e in old.get("события", []) if (env.ctx.now - dt.datetime.fromisoformat(e["когда"])).days < 8]
    events += [{"имя": r["имя"], "было": r["было"], "стало": r["текущая"], "когда": r["когда"]}
               for r in rows if r["состояние"] == "обновлено_мимо_двери"]
    snapshot = {"когда": env.ctx.now.isoformat(), "части": rows, "отложено": deferred, "события": events,
                "рекомендовать": recommended_count(rows, deferred)}
    if old.get("сводка_отложена"):
        snapshot["сводка_отложена"] = old["сводка_отложена"]
    write_json_atomic(env.stack_dir / "замер.json", snapshot)
    log_line(env, f"замер: частей {len(judged(rows))}, к рекомендации {snapshot['рекомендовать']}, код {code}")
    for r in rows:
        if r.get("причина"):
            log_line(env, f"{r['имя']} {r['состояние']}: {r['причина']}")
    return code, rows
