#!/usr/bin/env python3
"""Уборка docker: старые свои образы, остановленные контейнеры, безымянные тома.

Механизм УДАЛЯЕТ (И-1). Боевой ход идёт только с --разрешено (его добавляет демон под
выключателем DOCKER_SWEEP_ENABLED), иначе отказ до первого вызова docker. Каждое
правило безопасности — отдельный случай scripts/test_docker_sweep.py.
Не вызываются никогда: system/volume/image/container prune, rm и rmi с -f/-v,
builder prune — они не различают своё и чужое (кэш сборки общий на машину и хозяина не
имеет, поэтому класса «кэш сборки» нет). Тома снимаются только под отдельным выключателем,
включать его — решение владельца.
Опись — `image ls` и `volume ls`, а не `system df -v`: на 230 томах -v считает размер каждого
тома и не укладывается в предел. `system df` без -v даёт только сводку места для журнала.
Сети (--реестр) — отдельный ход, список своих ему не нужен: снимаются только сети, чьё имя целиком
подходит под маску создателя из retention.yaml, без контейнеров и старше срока.
Образ цел, если он среди --хранить-версий новейших своего репозитория, под контейнером
или в записи «был живым» выката (deploy-live.json); запись нечитаема — образы не снимаются.
"""
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402

HOUR = 3600
DAY = 86400
# Выдержка между пометкой тома и удалением: том хранит данные, и «безымянный без ссылок»
# в миг опроса может быть томом контейнера, который сейчас пересоздаётся.
VOLUME_GRACE = 24 * HOUR
PROTECTED_TAGS = ("latest", "previous")
# Теги отката ставит tag-current.sh, чистит их шаг 4 демона со своим счётом «последние N».
ROLLBACK_TAG = re.compile(r"^\d{8}_\d{4}_[0-9a-f]+$")
ANONYMOUS_LABEL = "com.docker.volume.anonymous"
COMPOSE_PROJECT = "com.docker.compose.project"
UNITS = {"B": 1, "KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}
CLASSES = ("контейнеры", "образы", "тома")
# Сколько новейших версий своего репозитория остаётся при любом возрасте: текущая и два шага
# отката — столько же, сколько рекомендовано STACK_KEEP_RELEASE_TAGS.
KEEP_VERSIONS = 3
# Предел одного вызова docker, с: опрос, который не уложился, пишется строкой, а не молчит.
DOCKER_LIMIT_S = 120.0
SYSTEM_NETWORKS = ("bridge", "host", "none")
LIVE_NAME = "deploy-live.json"
DF_KINDS = {"Images": "образы", "Containers": "контейнеры", "Local Volumes": "тома",
            "Build Cache": "кэш сборки"}
MODES = {"--ночь": "ночь", "--давление": "давление"}


def say(text: str) -> None:
    # Закрытый stdout (>/dev/full) не должен ронять ход посреди удаления.
    try:
        print(text, flush=True)
    except OSError:
        sys.stdout = open(os.devnull, "w")


def to_bytes(text: str) -> int:
    match = re.match(r"\s*([\d.]+)\s*([kKMGT]?B)", text or "")
    if not match:
        return 0
    return int(float(match.group(1)) * UNITS[match.group(2).upper()])


def to_mb(nbytes: int) -> int:
    return round(nbytes / 10**6)


def parse_image_time(text: str) -> float:
    # «2026-10-07 13:03:10 +0500 +05»: хвост с именем пояса лишний.
    return datetime.strptime(" ".join(text.split()[:3]), "%Y-%m-%d %H:%M:%S %z").timestamp()


def parse_iso_time(text: str) -> float:
    # docker печатает наносекунды и Z, а fromisoformat принимает не больше микросекунд.
    text = re.sub(r"(\.\d{6})\d*", r"\1", text).replace("Z", "+00:00")
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


@dataclass
class Config:
    now: float
    image_hours: float
    stopped_hours: float
    volume_days: float
    protect: re.Pattern | None
    own: re.Pattern | None
    volumes_on: bool
    keep_versions: int
    limit: float


@dataclass
class Item:
    klass: str
    ident: str
    nbytes: int
    rule: str
    argv: list


def protected(cfg: Config, *names: str) -> bool:
    return cfg.protect is not None and any(cfg.protect.search(n) for n in names if n)


def is_own(cfg: Config, name: str, labels: dict) -> bool:
    # Демон docker общий для всех проектов машины: снимается только то, что названо СВОИМ
    # (compose-проект или имя), а не всё, что не попало в список защиты.
    if cfg.own is None:
        return False
    return bool(cfg.own.search(labels.get(COMPOSE_PROJECT, "")) or cfg.own.search(name))


class DockerDown(Exception):
    pass


class LiveUnknown(Exception):
    """Запись «был живым» есть, но не прочитана: какой образ живой — неизвестно."""


def bare(ident: str) -> str:
    return ident.removeprefix("sha256:")


def docker(limit: float, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=limit)


def docker_out(limit: float, *args: str) -> str:
    result = docker(limit, *args)
    if result.returncode:
        raise DockerDown((result.stderr.strip().splitlines() or ["код %d" % result.returncode])[0])
    return result.stdout


def docker_json(limit: float, *args: str):
    return json.loads(docker_out(limit, *args))


def docker_lines(limit: float, *args: str) -> list:
    return [json.loads(line) for line in docker_out(limit, *args).splitlines() if line.strip()]


def space_summary(limit: float) -> str:
    try:
        result = docker(limit, "system", "df", "--format", "{{json .}}")
    except subprocess.TimeoutExpired:
        return f"docker: system df не уложился в {limit:g} с — сводки места нет, уборка идёт по описи образов"
    if result.returncode:
        return f"docker: system df отказал: {(result.stderr.strip().splitlines() or ['код %d' % result.returncode])[0]}"
    parts = []
    for line in result.stdout.splitlines():
        if line.strip():
            row = json.loads(line)
            parts.append(f"{DF_KINDS.get(row['Type'], row['Type'])} {row['Size']} "
                         f"(освобождаемо {row['Reclaimable']})")
    return "docker: место: " + "; ".join(parts)


def settings() -> dict:
    """harness.conf (окружение старше файла) поверх паспорта установки — как у disk-report.py."""
    return {**config.конфиг(config.путь_harness_conf()), **config.конфиг()}


def default_own(values: dict) -> str:
    # Свои по умолчанию — образы выката копии: точное имя репозитория, без префиксного совпадения.
    names = values.get("STACK_IMAGES", "").split()
    return "^(" + "|".join(re.escape(n) for n in names) + ")$" if names else ""


def live_image_ids(path: str) -> set:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    except OSError as exc:
        raise LiveUnknown(f"{path}: {exc.strerror}")
    try:
        return {bare(i) for i in json.loads(text)["образы"].values()}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise LiveUnknown(f"{path}: {type(exc).__name__}")


def live_path(argv: list) -> str:
    if "--живые" in argv:
        return arg_value(argv, "--живые", "")
    try:
        return config.agent_state_path(LIVE_NAME)
    except PermissionError as exc:
        raise LiveUnknown(str(exc))


# --- отбор ----------------------------------------------------------------------

def newest_versions(image_rows: list, cfg: Config) -> set:
    """id новейших по сборке cfg.keep_versions образов каждого своего репозитория."""
    by_repo: dict = {}
    for row in image_rows:
        if row["Repository"] != "<none>" and is_own(cfg, row["Repository"], {}):
            by_repo.setdefault(row["Repository"], {})[row["ID"]] = parse_image_time(row["CreatedAt"])
    kept = set()
    for built in by_repo.values():
        kept.update(sorted(built, key=built.get, reverse=True)[:cfg.keep_versions])
    return kept


def in_use(rows: list) -> bool:
    # `image ls` печатает Containers «N/A»: число есть только у `system df -v`, поэтому
    # занятость судит ещё и ссылка контейнера (held_ids у image_items).
    return any((r.get("Containers") or "0").isdigit() and int(r["Containers"]) for r in rows)


def image_items(image_rows: list, cfg: Config, hours: float, first_seen: dict, held_ids: set) -> list:
    """held_ids — id (без sha256:) образов под контейнером и из записи «был живым»."""
    groups: dict = {}
    for row in image_rows:
        groups.setdefault(row["ID"], []).append(row)
    newest = newest_versions(image_rows, cfg)
    items = []
    for ident, rows in groups.items():
        # Висячий образ без имени и чужой репозиторий не свои: демон docker общий для проектов машины.
        refs = [f"{r['Repository']}:{r['Tag']}" for r in rows
                if r["Repository"] != "<none>" and r["Tag"] != "<none>" and is_own(cfg, r["Repository"], {})]
        if not refs or ident in newest or bare(ident) in held_ids or in_use(rows):
            continue
        if any(r["Tag"] in PROTECTED_TAGS or ROLLBACK_TAG.match(r["Tag"]) for r in rows):
            continue
        if protected(cfg, *refs, ident):
            continue
        # Возраст от первой встречи механизмом: CreatedAt — час сборки у автора, и только
        # что скачанный образ двухлетней сборки ушёл бы в первую же ночь.
        if cfg.now - first_seen.get(ident, cfg.now) < hours * HOUR:
            continue
        size = to_bytes(rows[0].get("UniqueSize") or "") or to_bytes(rows[0].get("Size") or "")
        for target in refs:
            items.append(Item("образы", target, size // len(refs), "образ без контейнера, старше срока",
                              ["rmi", target]))
    return items


def inspect_containers(limit: float) -> list:
    ids = docker_out(limit, "ps", "-a", "-q", "--no-trunc").split()
    return docker_json(limit, "inspect", *ids) if ids else []


def used_image_ids(rows: list) -> set:
    return {bare(r["Image"]) for r in rows if r.get("Image")}


def attached_volumes(row: dict) -> list:
    return [m["Name"] for m in row.get("Mounts") or [] if m.get("Type") == "volume"]


def container_items(cfg: Config, rows: list) -> list:
    items = []
    for row in rows:
        if row["State"]["Status"] not in ("exited", "created", "dead"):
            continue
        name = row["Name"].lstrip("/")
        labels = row["Config"].get("Labels") or {}
        if not is_own(cfg, name, labels) or protected(cfg, name, row["Config"]["Image"]):
            continue
        # Подключённый том — данные: контейнер с ним не снимается, чтобы том не остался без хозяина.
        if attached_volumes(row):
            continue
        finished = row["State"].get("FinishedAt") or ""
        stamp = parse_iso_time(finished) if finished and not finished.startswith("0001") \
            else parse_iso_time(row["Created"])
        if cfg.now - stamp < cfg.stopped_hours * HOUR:
            continue
        # Без -v: анонимные тома контейнера остаются и уходят только классом «тома» с выдержкой.
        items.append(Item("контейнеры", row["Id"], 0, "остановлен, старше срока", ["rm", row["Id"]]))
    return items


def own_attached(cfg: Config, rows: list) -> set:
    return {v for r in rows if is_own(cfg, r["Name"].lstrip("/"), r["Config"].get("Labels") or {})
            for v in attached_volumes(r)}


def volume_candidates(dangling: list, cfg: Config, own_volumes: set) -> list:
    """dangling — `volume ls --filter dangling=true`: тома без единой ссылки контейнера."""
    rows = [v for v in dangling
            if v["Name"] in own_volumes
            and (ANONYMOUS_LABEL in (v.get("Labels") or "")) and not protected(cfg, v["Name"])]
    if not rows:
        return []
    created = {v["Name"]: parse_iso_time(v["CreatedAt"])
               for v in docker_json(cfg.limit, "volume", "inspect", *[r["Name"] for r in rows])}
    return [Item("тома", r["Name"], to_bytes(r.get("Size") or ""), "безымянный без ссылок, старше срока",
                 ["volume", "rm", r["Name"]])
            for r in rows if r["Name"] in created and cfg.now - created[r["Name"]] >= cfg.volume_days * DAY]


def network_rules(registry: str) -> tuple:
    """([(маска имени, срок в часах)] годных создателей сетей, [(имя, где, причина)] негодных)."""
    import retention_rules      # тянет yaml: без него встают только сети, а не вся уборка docker
    rows, bad = retention_rules.split_rows(retention_rules.read_creators(registry), retention_rules.NETWORK_CLEANER)
    return [(re.compile(row["маска"]), row["срок_ч"]) for row in rows], bad


def tell_bad_rows(bad: list, journal_path: str, now: float, dry: bool) -> None:
    for name, _, reason in bad:
        say(f"docker: {name}: негодная запись реестра ({reason}) — по ней сети не убираю")
    if bad and not dry:
        with open_journal(journal_path) as journal:
            for name, _, reason in bad:
                journal_row(journal, Item("сети", name, 0, reason, []), now, "отказ: негодная запись реестра")


def held_networks(containers: list) -> set:
    """Имена и id сетей всех контейнеров: `network inspect` показывает только работающие, а
    остановленный без своей сети больше не запустится."""
    held = set()
    for row in containers:
        held.add((row.get("HostConfig") or {}).get("NetworkMode"))
        for name, link in ((row.get("NetworkSettings") or {}).get("Networks") or {}).items():
            held |= {name, (link or {}).get("NetworkID")}
    return held


def network_items(networks: list, containers: list, rules: list, now: float, protect) -> tuple:
    """(к снятию, сколько пустых не наших)."""
    held = held_networks(containers)
    items, foreign = [], 0
    for row in networks:
        name = row["Name"]
        if name in SYSTEM_NETWORKS or row.get("Containers") or {name, row["Id"]} & held:
            continue
        terms = [hours for mask, hours in rules if mask.fullmatch(name)]
        if not terms or (protect and protect.search(name)):
            foreign += 1
        elif now - parse_iso_time(row["Created"]) >= max(terms) * HOUR:
            items.append(Item("сети", name, 0, "сеть харнеса без контейнеров, старше срока",
                              ["network", "rm", row["Id"]]))
    return items, foreign


# --- метки томов и журнал --------------------------------------------------------

def read_marks(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_marks(path: str, marks: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(marks, handle, ensure_ascii=False)
    os.replace(tmp, path)


def read_history(path: str) -> dict:
    data = read_marks(path)
    return {"образы": data.get("образы") or {}, "тома_свои": data.get("тома_свои") or []}


def open_journal(path: str):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, "a", encoding="utf-8")


def journal_row(journal, item: Item, now: float, action: str) -> None:
    row = {"когда": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
           "класс": item.klass, "идентификатор": item.ident, "мб": to_mb(item.nbytes),
           "правило": item.rule, "действие": action}
    journal.write(json.dumps(row, ensure_ascii=False) + "\n")
    journal.flush()


def execute(items: list, journal, now: float, limit: float) -> list:
    done = []
    for item in items:
        try:
            result = docker(limit, *item.argv)
        except subprocess.TimeoutExpired:
            journal_row(journal, item, now, "отказ: предел времени")
            continue
        if result.returncode:
            reason = (result.stderr.strip().splitlines() or ["код %d" % result.returncode])[0]
            journal_row(journal, item, now, f"отказ: {reason}")
        else:
            journal_row(journal, item, now, "удалено")
            done.append(item)
    return done


# --- ход --------------------------------------------------------------------------

def mature_volumes(candidates: list, marks: dict, now: float) -> tuple:
    names = {c.ident for c in candidates}
    kept = {n: t for n, t in marks.items() if n in names}
    for name in names:
        kept.setdefault(name, now)
    ripe = [c for c in candidates if now - kept[c.ident] >= VOLUME_GRACE]
    return kept, ripe


def summarize(plan: dict, verb: str, dry: bool) -> None:
    total_n = total_mb = 0
    for klass in CLASSES:
        items = plan.get(klass, [])
        mb = to_mb(sum(i.nbytes for i in items))
        say(f"{klass}\t{len(items)}\t{mb}\t{verb}")
        total_n += len(items)
        total_mb += mb
    say(f"docker: {'убрал бы' if dry else 'убрано'} {total_n}, {total_mb} МБ")


def arg_value(argv: list, name: str, default):
    return type(default)(argv[argv.index(name) + 1]) if name in argv else default


def deploy_running(journal_path: str) -> bool:
    # Файл замка остаётся лежать после выката, поэтому судит захват, а не наличие.
    path = os.path.join(os.path.dirname(journal_path), "locks", "deploy.lock")
    try:
        handle = open(path)
    except FileNotFoundError:
        return False
    except OSError:
        # Не смогли прочесть замок — не знаем, идёт ли выкат: лучше не убирать.
        return True
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def take_lock(journal_path: str):
    lock = open(journal_path + ".lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def sweep_networks(argv: list) -> None:
    dry = "--dry-run" in argv
    journal_path = arg_value(argv, "--журнал", "docker-sweep.jsonl")
    if (not dry and "--разрешено" not in argv) or shutil.which("docker") is None or deploy_running(journal_path):
        return      # причину называет sweep(): у него те же условия
    lock = take_lock(journal_path)
    if lock is None:
        return
    limit = arg_value(argv, "--предел-с", DOCKER_LIMIT_S)
    now = float(arg_value(argv, "--сейчас", time.time()))
    protect = arg_value(argv, "--защита", "")
    with lock:
        try:
            rules, bad = network_rules(argv[argv.index("--реестр") + 1])
            tell_bad_rows(bad, journal_path, now, dry)
            if not rules:
                return
            ids = docker_out(limit, "network", "ls", "-q", "--no-trunc").split()
            networks = docker_json(limit, "network", "inspect", *ids) if ids else []
            items, foreign = network_items(networks, inspect_containers(limit), rules, now,
                                           re.compile(protect) if protect else None)
        except subprocess.TimeoutExpired:
            say(f"docker: опись сетей не уложилась в {limit:g} с — сети не убираются")
            return
        except (DockerDown, ImportError, OSError, ValueError, KeyError, TypeError, re.error) as exc:
            say(f"docker: сети не описаны ({exc}) — сети не убираются")
            return
        if not dry:
            with open_journal(journal_path) as journal:
                items = execute(items, journal, now, limit)
    names = f": {', '.join(i.ident for i in items)}" if items else ""
    say(f"docker: сетей харнеса {'убрал бы' if dry else 'убрано'} {len(items)}{names}; "
        f"пустых не наших {foreign} — не трогаю")


def sweep(argv: list) -> int:
    modes = [m for m in MODES if m in argv]
    dry = "--dry-run" in argv
    if len(modes) != 1:
        say("docker: нужен один режим --ночь или --давление")
        return 2
    if not dry and "--разрешено" not in argv:
        say("docker: боевой ход выключен (DOCKER_SWEEP_ENABLED=0), ничего не убрано")
        return 2
    own = arg_value(argv, "--свои", "")
    if not own:
        own = default_own(settings())
        if own:
            say(f"docker: список своих пуст — свои по STACK_IMAGES: {own}")
    if not dry and not own:
        # Пустой список своих значил бы «снимай всё чужое»: отказ до первого вызова docker.
        say("docker: не задан список своих (DOCKER_SWEEP_OWN, пуст и STACK_IMAGES) — боевой ход отказан, "
            "ничего не убрано")
        return 2
    if shutil.which("docker") is None:
        say("docker не установлен — уборка пропущена")
        return 0
    mode = MODES[modes[0]]
    now = arg_value(argv, "--сейчас", time.time())
    protect = arg_value(argv, "--защита", "")
    cfg = Config(
        now=float(now),
        image_hours=arg_value(argv, "--образы-ч", 168.0),
        stopped_hours=arg_value(argv, "--контейнеры-ч", 24.0),
        volume_days=arg_value(argv, "--тома-дней", 14.0),
        protect=re.compile(protect) if protect else None,
        own=re.compile(own) if own else None,
        volumes_on="--тома" in argv,
        keep_versions=arg_value(argv, "--хранить-версий", KEEP_VERSIONS),
        limit=arg_value(argv, "--предел-с", DOCKER_LIMIT_S))
    image_hours = arg_value(argv, "--образы-давление-ч", 48.0) if mode == "давление" else cfg.image_hours
    journal_path = arg_value(argv, "--журнал", "docker-sweep.jsonl")
    marks_path = arg_value(argv, "--метки", "docker-sweep-marks.json")
    history_path = marks_path + ".история"

    if deploy_running(journal_path):
        # Выкат пересоздаёт контейнеры и образы: уборка в этот миг снимет то, что вот-вот понадобится.
        say("docker: идёт выкат (занят deploy.lock) — ничего не убрано")
        return 0

    lock = take_lock(journal_path)
    if lock is None:
        say("docker: другой ход уже идёт — выхожу")
        return 0

    plan: dict = {k: [] for k in CLASSES}
    history = read_history(history_path)
    try:
        live_ids = live_image_ids(live_path(argv))
    except LiveUnknown as exc:
        say(f"docker: запись «был живым» не прочитана ({exc}) — образы не убираются")
        live_ids = None
    say(space_summary(cfg.limit))
    try:
        image_rows = docker_lines(cfg.limit, "image", "ls", "--no-trunc", "--format", "{{json .}}")
        rows = inspect_containers(cfg.limit)
        # Первая встреча пишется на каждом боевом ходе независимо от порогов: иначе
        # история копится только когда образ уже подходит под снятие.
        history["образы"] = {r["ID"]: history["образы"].get(r["ID"], cfg.now) for r in image_rows}
        first_seen = dict(history["образы"])
        plan["контейнеры"] = container_items(cfg, rows)
        if live_ids is not None:
            plan["образы"] = image_items(image_rows, cfg, image_hours, first_seen,
                                         used_image_ids(rows) | live_ids)
        candidates = []
        if cfg.volumes_on:
            present = {v["Name"] for v in docker_lines(cfg.limit, "volume", "ls", "--format", "{{json .}}")}
            history["тома_свои"] = sorted((set(history["тома_свои"]) | own_attached(cfg, rows)) & present)
            dangling = docker_lines(cfg.limit, "volume", "ls", "--filter", "dangling=true",
                                    "--format", "{{json .}}")
            candidates = volume_candidates(dangling, cfg, set(history["тома_свои"]))
        kept, ripe = mature_volumes(candidates, read_marks(marks_path), cfg.now)
        plan["тома"] = ripe
    except subprocess.TimeoutExpired as exc:
        say(f"docker: {' '.join(exc.cmd[1:3])} не уложился в {cfg.limit:g} с — уборка не выполнена")
        return 0
    except (DockerDown, ValueError, KeyError) as exc:
        say(f"docker не отвечает или ответил непонятно: {exc} — уборка пропущена")
        return 0

    if dry:
        summarize(plan, "убрал бы", True)
        return 0

    done: dict = {k: [] for k in CLASSES}
    with open_journal(journal_path) as journal:
        for klass in CLASSES:
            done[klass] = execute(plan[klass], journal, cfg.now, cfg.limit)
    write_marks(history_path, history)
    if cfg.volumes_on:
        gone = {i.ident for i in done["тома"]}
        write_marks(marks_path, {n: t for n, t in kept.items() if n not in gone})
    summarize(done, "убрано", False)
    return 0


if __name__ == "__main__":
    if "--реестр" in sys.argv[1:-1]:
        sweep_networks(sys.argv[1:])
    sys.exit(sweep(sys.argv[1:]))
