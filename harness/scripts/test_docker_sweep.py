#!/usr/bin/env python3
"""Пробы уборки docker по правилам (Ф3 задачи pb.raise-disk-autocleanup-efficiency).

Что судится: `scripts/docker-sweep.py` РЯДОМ с пробой (мутации подставляют копию дерева)
убирает по возрасту и защите ровно то, что разрешают правила: старые неиспользуемые образы
(кроме latest/previous/тегов отката/защищённых и образов, у которых хоть один тег защищён),
остановленные контейнеры старше срока, безымянные тома без ссылок — только после выдержки
между двумя пометками; кэш сборки — отдельным ходом --кэш под своим ключом, без суда о томах и
образах, со сроком и пределом (K1–K3); без --разрешено и без --dry-run отказывается, не позвав docker; журнал удалений 0640; закрытый stdout ход не роняет.
Демон `harness/demons/disk-cleanup.sh` зовёт механизм дверью DOCKER_SWEEP_SCRIPT по
выключателю DOCKER_SWEEP_ENABLED; выкат его не зовёт (D13).

Механизм УДАЛЯЕТ, поэтому проба НИКОГДА не зовёт настоящий docker: PATH прогона состоит
только из каталогов стенда (`bin` с заглушкой `docker` и `py` с ссылкой на python), и перед
каждым прогоном `command -v docker` обязан вести в стенд — иначе «ПЛОХО СТЕНД» и выход.
Заглушка читает снимок из файлов стенда (dfv.json, df.txt, stopped.txt, inspect.json,
volinspect.json), пишет каждый вызов JSON-массивом в calls.log, на успешном удалении правит
снимок, по маркеру fail-<глагол> отказывает кодом 1, на незнакомый вызов — код 9.
Стенды — `mkdtemp(prefix="докер-стенд-")`; убираются только свои (живой pid — не трогается).

Правки ревью Ф3 (review-code-f3.md), контракт для кода — mutations-f3-todo.md задачи:
* C-1 — боевой ход ночью и по давлению требует `--свои <регулярка>` (данные DOCKER_SWEEP_OWN), пусто —
  отказ кодом 2 до docker (C1); контейнер снимается, только если его compose-проект или имя
  совпали со списком своих (C2, M4) и нет подключённого тома (C3); безымянный том — только если
  ход с --тома видел его подключённым к СВОЕМУ контейнеру (C4; D5, D5b, D11 эту историю дают).
* M-1 — возраст образа считается от первой встречи механизмом, не от CreatedAt (M1; D1, D3, D7,
  D8, D10, D11 проводят историю: образ появляется в час своей сборки).
* M-2 — итог «убрано» — сумма убранных классов; кэша сборки в нём нет (M2).
* M-3 — без --тома нет ни `volume inspect`, ни меток томов (D5).

D9 судится всегда: PATH без заглушки состоит из пустого каталога стенда, поэтому docker хоста
недостижим по имени, и прогон идёт только сухим.
D13 — ЕДИНСТВЕННАЯ текстовая проба: deploy.sh полным прогоном на стенде не запустить (он
поднимает стек, ставит теги и ходит в health), поэтому отсутствие вызова уборки судится по тексту.

Модуля нет — случаи D1–D11 красные «нет модуля», D12 и D13 красны нынешним демоном и выкатом.
Итог: «УБОРКА DOCKER: случаев N, неудач M», код 0/1. `--случай K1,D12` — только названные.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import glob
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWEEP = HERE / "docker-sweep.py"
DEPLOY = HERE / "deploy.sh"
DISK_PROBE = HERE / "test_disk_report.py"
STAND_PREFIX = "докер-стенд-"
CLI_TIMEOUT = 60
CLEANUP_TIMEOUT = 120
SWEEP_STUB_MARK = "ЗАГЛУШКА-ДОКЕР-УБОРКИ"
PROTECT = ("--защита", "neighbour-bot")
# Разрешающий список СВОИХ (C-1): compose-проект или имя контейнера. Без него боевой ход отказывает.
OWN_RE = "^jig-stand"
OWN = ("--свои", OWN_RE)
KEYS = (*OWN, *PROTECT)
OWN_LABELS = {"com.docker.compose.project": "jig-stand"}
CLASSES = ("контейнеры", "образы", "тома")
JOURNAL_KEYS = {"класс", "цель", "мб", "правило", "действие"}
NOW = int(dt.datetime(2026, 10, 25, 12, 0, tzinfo=dt.timezone.utc).timestamp())
H = 3600
DAY = 86400
TZ5 = dt.timezone(dt.timedelta(hours=5))


def hexid(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


class Probe:
    def __init__(self) -> None:
        self.cases = 0
        self.checks = 0
        self.failed_cases = 0
        self._case_failed = False

    def start(self, label: str, title: str) -> None:
        self.cases += 1
        self._case_failed = False
        print(f"{label} {title}")

    def check(self, label: str, name: str, ok: bool, detail="") -> bool:
        self.checks += 1
        if ok:
            print(f"  ок    {label} {name}")
        else:
            self._case_failed = True
            print(f"  ПЛОХО {label} {name}: {str(detail)[:700]}")
        return ok

    def fail(self, label: str, why: str) -> None:
        self.check(label, "случай не дошёл до суда", False, why)

    def finish(self) -> None:
        if self._case_failed:
            self.failed_cases += 1


PROBE = Probe()


# ─────────────────────────────── снимок docker ───────────────────────────────

def created_at(epoch: int) -> str:
    """Как `docker system df -v` печатает CreatedAt образа."""
    return dt.datetime.fromtimestamp(epoch, TZ5).strftime("%Y-%m-%d %H:%M:%S +0500 +05")


def iso_nano(epoch: int) -> str:
    """Как `docker inspect` печатает время: наносекунды и Z."""
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def image(repo: str, tag: str, ident: str, age_h: float, size: str, containers: int = 0) -> dict:
    return {"ID": f"sha256:{hexid(ident)}", "Repository": repo, "Tag": tag,
            "Containers": str(containers), "CreatedAt": created_at(int(NOW - age_h * H)),
            "Size": size, "SharedSize": "0B", "UniqueSize": size}


# Образ свой, если его репозиторий совпал со списком своих (T1): у образа в `system df -v` нет
# меток compose, имя — единственный признак. Висячий образ имени не имеет — он ничей и цел.
OLD_APP = "jig-stand-app:v1"
OLD_WORKER = "jig-stand-worker:v1"
DANGLING_OLD = f"sha256:{hexid('висячий-старый')}"
MID_APP = "jig-stand-mid:v1"


IMAGE_SPECS = (
    ("jig-stand-app", "v1", "old", 200, "500MB", 0),
    ("jig-stand-worker", "v1", "old-worker", 250, "100MB", 0),
    ("<none>", "<none>", "висячий-старый", 300, "300MB", 0),
    ("<none>", "<none>", "висячий-молодой", 5, "200MB", 0),
    # Охраняемые правилами образы — СВОИ: чужой отсеется принадлежностью раньше суда
    # правила, и мутация правила оставит D3 зелёным (чужие судит T1).
    ("jig-stand-used", "v1", "used", 400, "1.2GB", 1),
    ("jig-stand-young", "v1", "young", 10, "90MB", 0),
    ("jig-stand-svc", "latest", "svc-latest", 400, "700MB", 0),
    ("jig-stand-svc", "previous", "svc-previous", 400, "700MB", 0),
    ("jig-stand-svc", "20261001_1200_abcdef1", "svc-rollback", 400, "700MB", 0),
    ("jig-stand-neighbour-bot-web", "v3", "neighbour-bot", 400, "250MB", 0),
    ("jig-stand-multi", "v2", "multi", 400, "333MB", 0),
    ("jig-stand-multi", "latest", "multi", 400, "333MB", 0),
    ("jig-stand-mid", "v1", "mid", 72, "120MB", 0),
)


def images(min_age_h: float = 0) -> list:
    """Образы, которые уже были на машине за min_age_h часов до NOW."""
    return [image(repo, tag, ident, age, size, containers=used)
            for repo, tag, ident, age, size, used in IMAGE_SPECS if age >= min_age_h]


def container(name: str, image_ref: str, status: str, finished_age_h: float,
              labels: dict | None = None, mounts: tuple = ()) -> dict:
    return {"Id": hexid(f"контейнер-{name}"), "Name": f"/{name}",
            "Config": {"Image": image_ref, "Labels": dict(labels or {})},
            "State": {"Status": status, "FinishedAt": iso_nano(int(NOW - finished_age_h * H))},
            "Created": iso_nano(int(NOW - (finished_age_h + 1) * H)),
            "Mounts": [{"Type": "volume", "Name": v, "Source": f"/var/lib/docker/volumes/{v}/_data",
                        "Destination": "/data", "Driver": "local", "RW": True} for v in mounts]}


def containers() -> list:
    return [
        container("old_builder", "node:20", "exited", 48, labels=OWN_LABELS),
        container("young_builder", "node:20", "exited", 2, labels=OWN_LABELS),
        container("neighbour-bot-worker", "python:3.12", "exited", 48),
        container("plain_name", "neighbour-bot-api:1", "exited", 48),
        # Стоит в выдаче ps (гонка между ps и inspect): решает State.Status.
        # Свой: чужой отсеялся бы списком своих раньше, чем суд статуса.
        container("live_service", "jig-stand-svc:latest", "running", 300, labels=OWN_LABELS),
    ]


VOL_OLD = hexid("том-старый")
VOL_USED = hexid("том-занятый")
VOL_YOUNG = hexid("том-молодой")
VOL_NAMED = "pgdata"


def volume(name: str, links: int, anonymous: bool, age_d: float) -> tuple:
    row = {"Driver": "local", "Labels": "com.docker.volume.anonymous=" if anonymous
           else "com.docker.compose.project=shop", "Links": str(links),
           "Mountpoint": f"/var/lib/docker/volumes/{name}/_data", "Name": name,
           "Scope": "local", "Size": "1.5GB"}
    created = dt.datetime.fromtimestamp(int(NOW - age_d * DAY), TZ5).isoformat()
    return row, {"Name": name, "CreatedAt": created, "Driver": "local",
                 "Labels": {"com.docker.volume.anonymous": ""} if anonymous else {}}


def volumes(only=None) -> list:
    rows = [volume(VOL_OLD, 0, True, 30), volume(VOL_USED, 1, True, 30),
            volume(VOL_YOUNG, 0, True, 3), volume(VOL_NAMED, 0, False, 60)]
    return [r for r in rows if only is None or r[0]["Name"] in only]


DF_LINES = (
    {"Type": "Images", "TotalCount": "12", "Active": "2", "Size": "5.6GB", "Reclaimable": "3.1GB (55%)"},
    {"Type": "Containers", "TotalCount": "5", "Active": "1", "Size": "12MB", "Reclaimable": "9MB (75%)"},
    {"Type": "Local Volumes", "TotalCount": "4", "Active": "1", "Size": "6GB", "Reclaimable": "4.5GB (75%)"},
    {"Type": "Build Cache", "TotalCount": "40", "Active": "0", "Size": "30GB", "Reclaimable": "30GB (99%)"},
)

STUB = r'''#!@PY@
import json, sys, time
from pathlib import Path
S = Path(@STAND@)
args = sys.argv[1:]
with open(S / "calls.log", "a", encoding="utf-8") as log:
    log.write(json.dumps(args, ensure_ascii=False) + "\n")

def load(name):
    return json.loads((S / name).read_text(encoding="utf-8"))

def save(name, data):
    (S / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

def refuse_if_marked(verb, target):
    if (S / f"fail-{verb}").exists():
        sys.stderr.write(f"Error: conflict: unable to remove {target}: stand refuses\nsecond line of the error\n")
        sys.exit(1)

operands = [a for a in args[1:] if not a.startswith("-")]
head = args[:2]
if head[:2] == ["system", "df"]:
    if (S / "slow-df").exists():
        time.sleep(30)
    if "-v" in args:
        print(json.dumps(load("dfv.json"), ensure_ascii=False))
    else:
        sys.stdout.write((S / "df.txt").read_text(encoding="utf-8"))
elif head == ["image", "ls"]:
    if (S / "slow-images").exists():
        time.sleep(30)
    for row in load("dfv.json")["Images"]:
        print(json.dumps(row, ensure_ascii=False))
elif head == ["volume", "ls"]:
    dangling = "dangling=true" in args
    for row in load("dfv.json")["Volumes"]:
        if not dangling or int(row.get("Links") or 0) == 0:
            print(json.dumps({k: v for k, v in row.items() if k not in ("Links", "Size")}, ensure_ascii=False))
elif args[:1] == ["ps"]:
    sys.stdout.write((S / "stopped.txt").read_text(encoding="utf-8"))
elif args[:1] == ["inspect"] or head == ["container", "inspect"]:
    ids = [a for a in operands if a != "inspect"]
    rows = load("inspect.json")
    found = [r for r in rows if any(r["Id"].startswith(i) or r["Name"].lstrip("/") == i for i in ids)]
    print(json.dumps(found))
    if len(found) < len(ids):
        sys.stderr.write("Error: No such object\n")
        sys.exit(1)
elif head == ["network", "ls"]:
    print("\n".join(r["Id"] for r in load("networks.json")))
elif head == ["network", "inspect"]:
    print(json.dumps([r for r in load("networks.json") if r["Id"] in operands]))
elif head == ["network", "rm"]:
    save("networks.json", [r for r in load("networks.json") if r["Id"] not in operands[1:]])
elif head == ["volume", "inspect"]:
    names = operands[1:]
    found = [r for r in load("volinspect.json") if r["Name"] in names]
    print(json.dumps(found))
elif args[:1] == ["rmi"]:
    dfv = load("dfv.json")
    for target in operands:
        refuse_if_marked("rmi", target)
        dfv["Images"] = [r for r in dfv["Images"]
                         if f"{r['Repository']}:{r['Tag']}" != target and r["ID"] != target]
        print(f"Untagged: {target}")
    save("dfv.json", dfv)
elif args[:1] == ["rm"]:
    for target in operands:
        refuse_if_marked("rm", target)
        save("inspect.json", [r for r in load("inspect.json") if r["Id"] != target])
        lines = (S / "stopped.txt").read_text(encoding="utf-8").split()
        (S / "stopped.txt").write_text("".join(l + "\n" for l in lines if l != target), encoding="utf-8")
        print(target)
elif head == ["volume", "rm"]:
    for target in operands[1:]:
        refuse_if_marked("volume-rm", target)
        dfv = load("dfv.json")
        dfv["Volumes"] = [r for r in dfv["Volumes"] if r["Name"] != target]
        save("dfv.json", dfv)
        save("volinspect.json", [r for r in load("volinspect.json") if r["Name"] != target])
        print(target)
elif head == ["builder", "prune"]:
    refuse_if_marked("builder-prune", "build cache")
    import os
    (S / "builder-name").write_text(os.environ.get("BUILDX_BUILDER", ""), encoding="utf-8")
    # Как docker 29: предел меряется записями, не общими с образами («освобождаемо»), а в «Total»
    # попадают и общие слои — здесь лишние 3 ГБ.
    rows = [json.loads(l) for l in (S / "df.txt").read_text(encoding="utf-8").splitlines()]
    row = next(r for r in rows if r["Type"] == "Build Cache")
    keep = float(args[args.index("--keep-storage") + 1][:-2]) * 2**30 / 10**9    # docker читает GB как ГиБ
    free = float(row["Reclaimable"].split("GB")[0])
    freed = 0.0 if (S / "shared-first").exists() else max(0.0, free - keep)
    row["Reclaimable"] = f"{free - freed:g}GB"
    row["Size"] = f"{float(row['Size'][:-2]) - freed:g}GB"
    (S / "df.txt").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    if (S / "df-dies-after").exists():
        (S / "df.txt").write_text("", encoding="utf-8")
    total = f"{freed + 3:g}GB" if free > keep else "0B"
    print("Total:\t" + total if (S / "with-buildx").exists() else "Total reclaimed space: " + total)
else:
    sys.stderr.write("НЕИЗВЕСТНЫЙ ВЫЗОВ " + " ".join(args) + "\n")
    sys.exit(9)
'''


def write_snapshot(stand: Path, vols=None) -> None:
    vol_rows = volumes(vols)
    (stand / "dfv.json").write_text(json.dumps(
        {"Images": images(), "Containers": [], "Volumes": [r for r, _ in vol_rows], "BuildCache": []},
        ensure_ascii=False), encoding="utf-8")
    (stand / "volinspect.json").write_text(json.dumps([i for _, i in vol_rows], ensure_ascii=False),
                                           encoding="utf-8")
    (stand / "df.txt").write_text("".join(json.dumps(line) + "\n" for line in DF_LINES), encoding="utf-8")
    rows = containers()
    (stand / "inspect.json").write_text(json.dumps(rows), encoding="utf-8")
    (stand / "stopped.txt").write_text("".join(r["Id"] + "\n" for r in rows), encoding="utf-8")


def set_links(stand: Path, name: str, links: int) -> None:
    dfv = json.loads((stand / "dfv.json").read_text(encoding="utf-8"))
    for row in dfv["Volumes"]:
        if row["Name"] == name:
            row["Links"] = str(links)
    (stand / "dfv.json").write_text(json.dumps(dfv, ensure_ascii=False), encoding="utf-8")


def write_images(stand: Path, rows: list) -> None:
    dfv = json.loads((stand / "dfv.json").read_text(encoding="utf-8"))
    dfv["Images"] = rows
    (stand / "dfv.json").write_text(json.dumps(dfv, ensure_ascii=False), encoding="utf-8")


def add_container(stand: Path, row: dict) -> None:
    rows = json.loads((stand / "inspect.json").read_text(encoding="utf-8")) + [row]
    (stand / "inspect.json").write_text(json.dumps(rows), encoding="utf-8")
    (stand / "stopped.txt").write_text("".join(r["Id"] + "\n" for r in rows), encoding="utf-8")


def drop_container(stand: Path, name: str) -> None:
    """Контейнер снят мимо механизма (чужой `compose down`)."""
    rows = [r for r in json.loads((stand / "inspect.json").read_text(encoding="utf-8"))
            if r["Name"] != f"/{name}"]
    (stand / "inspect.json").write_text(json.dumps(rows), encoding="utf-8")
    (stand / "stopped.txt").write_text("".join(r["Id"] + "\n" for r in rows), encoding="utf-8")


# ─────────────────────────────── стенд ───────────────────────────────────────

def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sweep_dead_stands() -> int:
    """Только свои стенды умерших прогонов (SIGKILL пропускает finally)."""
    removed = 0
    for path in glob.glob(f"/tmp/{STAND_PREFIX}*"):
        try:
            pid = int(Path(path, "pid").read_text().strip())
        except (OSError, ValueError):
            pid = None
        if pid is not None and pid_alive(pid):
            continue
        if pid is None and time.time() - os.lstat(path).st_mtime < 3600:
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed += 1
    return removed


def make_stand(vols=None) -> Path:
    stand = Path(tempfile.mkdtemp(prefix=STAND_PREFIX, dir="/tmp"))
    (stand / "pid").write_text(str(os.getpid()))
    for sub in ("bin", "py", "empty", "etc", "история"):
        (stand / sub).mkdir()
    (stand / "py" / "python3").symlink_to(sys.executable)
    (stand / "calls.log").write_text("")
    stub = stand / "bin" / "docker"
    stub.write_text(STUB.replace("@PY@", sys.executable).replace("@STAND@", repr(str(stand))),
                    encoding="utf-8")
    stub.chmod(0o755)
    write_snapshot(stand, vols)
    return stand


def stand_env(stand: Path, with_docker: bool = True) -> dict:
    path = f"{stand}/bin:{stand}/py" if with_docker else f"{stand}/empty:{stand}/py"
    # Конфиг установки — стенда: умолчания механизма (свои из STACK_IMAGES, файл «был живым»)
    # иначе читались бы из /etc/harness машины.
    return {"PATH": path, "HOME": str(stand), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
            "TZ": "UTC", "PYTHONDONTWRITEBYTECODE": "1", "HARNESS_HOME": f"{stand}/etc",
            "HARNESS_CONF": f"{stand}/etc/harness.conf", "HARNESS_INSTALL_CONF": f"{stand}/etc/install.conf"}


def docker_seen_as(env: dict) -> str:
    return subprocess.run(["/bin/bash", "-c", "command -v docker || true"], env=env,
                          capture_output=True, text=True, timeout=CLI_TIMEOUT).stdout.strip()


def guard_stand(stand: Path, env: dict, with_docker: bool) -> None:
    where = docker_seen_as(env)
    want = f"{stand}/bin/docker" if with_docker else ""
    if where != want:
        print(f"ПЛОХО СТЕНД: docker → «{where or 'нет'}», ждал «{want or 'нет'}» — прогон не начат, проба остановлена")
        raise SystemExit(2)


def calls(stand: Path) -> list:
    return [json.loads(line) for line in
            (stand / "calls.log").read_text(encoding="utf-8").splitlines() if line]


def verb(call: list) -> str:
    if call[:2] in (["volume", "rm"], ["builder", "prune"], ["volume", "inspect"],
                    ["system", "df"], ["container", "inspect"], ["image", "ls"], ["volume", "ls"],
                    ["network", "ls"], ["network", "inspect"], ["network", "rm"]):
        return " ".join(call[:2])
    return call[0] if call else ""


MUTATING = ("rm", "rmi", "volume rm", "builder prune", "network rm")
KNOWN = MUTATING + ("system df", "ps", "inspect", "container inspect", "volume inspect", "image ls",
                    "volume ls", "network ls", "network inspect")


def mutating(stand: Path) -> list:
    return [c for c in calls(stand) if verb(c) in MUTATING]


def targets(stand: Path, which: str) -> list:
    skip = 2 if " " in which else 1
    return [a for c in calls(stand) if verb(c) == which for a in c[skip:] if not a.startswith("-")]


# Единственная разрешённая форма очистки кэша сборки: срок и предел обязательны.
CACHE_PRUNE = ["builder", "prune", "-a", "-f", "--filter", "until=168h", "--keep-storage", "5GB"]
CACHE_ARGS = ("--кэш", "--срок-ч", "168", "--оставить-гб", "5")


def forbidden(all_calls: list) -> list:
    bad = []
    for c in all_calls:
        v = verb(c)
        if len(c) >= 2 and c[1] == "prune" and c[0] in ("system", "volume", "image", "container"):
            bad.append(c)
        elif v == "builder prune" and c != CACHE_PRUNE:
            bad.append(c)
        elif v == "system df" and "-v" in c[2:]:
            # Опись томов с -v на 230 томах не укладывается в предел (находка sample-35-docker-sweep-df-timeout).
            bad.append(c)
        elif v in ("rm", "rmi", "volume rm") and any(
                a in ("-f", "--force", "-v", "--volumes") or re.fullmatch(r"-[a-z]*[fv][a-z]*", a) for a in c[1:]):
            bad.append(c)
    return bad


class Run:
    def __init__(self, proc: subprocess.CompletedProcess) -> None:
        self.rc = proc.returncode
        self.out = (proc.stdout or b"").decode("utf-8", "replace")
        self.err = (proc.stderr or b"").decode("utf-8", "replace")

    def __repr__(self) -> str:
        return f"rc={self.rc} out={self.out[:400]!r} err={self.err[-400:]!r}"

    def rows(self) -> dict:
        found = {}
        for line in self.out.splitlines():
            parts = line.split("\t")
            if len(parts) == 4 and parts[0] in CLASSES:
                found[parts[0]] = parts
        return found


def journal_path(stand: Path) -> Path:
    return stand / "уборка-docker.jsonl"


def marks_path(stand: Path) -> Path:
    return stand / "метки-томов.json"


def sweep(stand: Path, *args: str, now: int = NOW, stdout=None, with_docker: bool = True,
          log_dir: Path | None = None, keep: str | None = "0") -> Run:
    """keep — «--хранить-версий»: прежние случаи судят возраст и защиту, поэтому 0; None — умолчание механизма."""
    env = stand_env(stand, with_docker) | {"HARNESS_LOG_DIR": str(log_dir or stand)}
    guard_stand(stand, env, with_docker)
    if keep is not None and "--хранить-версий" not in args:
        args = (*args, "--хранить-версий", keep)
    full = [sys.executable, "-B", str(SWEEP), *args, "--сейчас", str(now),
            "--метки", str(marks_path(stand))]
    proc = subprocess.run(full, cwd=stand, env=env, stdin=subprocess.DEVNULL,
                          stdout=stdout if stdout is not None else subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=CLI_TIMEOUT,
                          preexec_fn=lambda: os.umask(0))   # режим 0640 обязан ставить сам механизм
    return Run(proc)


HOLD_ALL = ("--образы-ч", "1e9", "--контейнеры-ч", "1e9")


def image_history(stand: Path) -> None:
    """Образы появляются на машине в час своей сборки (M-1): возраст считается от появления.

    Ход в каждый такой час видит только уже появившиеся образы; пороги HOLD_ALL — ничего не
    убирается, свой журнал — журнал случая чист. Последний ход видит все образы снимка."""
    for age in sorted({spec[3] for spec in IMAGE_SPECS}, reverse=True):
        write_images(stand, images(min_age_h=age))
        sweep(stand, "--ночь", "--разрешено", *KEYS, *HOLD_ALL, now=int(NOW - age * H),
              log_dir=stand / "история")


OWN_DB = "jig-stand-db"


def own_volume_history(stand: Path, now: int, *vols: str) -> None:
    """Тома были подключены к СВОЕМУ контейнеру (ход с --тома это видит), потом контейнер снят
    мимо механизма и ссылок не стало — только такой безымянный том механизм вправе убрать (C-1)."""
    add_container(stand, container(OWN_DB, "postgres:17", "exited", 30, labels=OWN_LABELS, mounts=vols))
    for vol in vols:
        set_links(stand, vol, 1)
    sweep(stand, "--ночь", "--разрешено", "--тома", *KEYS, *HOLD_ALL, now=now,
          log_dir=stand / "история")
    drop_container(stand, OWN_DB)
    for vol in vols:
        set_links(stand, vol, 0)


def volume_marks(stand: Path) -> list:
    """Имена томов стенда, попавшие в файл меток (файла нет — пусто)."""
    if not marks_path(stand).exists():
        return []
    got = marks(stand)
    names = {VOL_OLD, VOL_USED, VOL_YOUNG, VOL_NAMED}
    return sorted(names & set(got)) if isinstance(got, dict) else ["нечитаемо"]


def journal(stand: Path) -> list:
    path = journal_path(stand)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            row = {}
        # Строка мимо конверта emit — не запись журнала: ключей удаления в ней проба не найдёт.
        whole = (row.get("v"), row.get("src"), row.get("event")) == (1, "scripts/docker-sweep.py", "docker.sweep")
        good = row.get("outcome") == ("refused" if str((row.get("data") or {}).get("действие")).startswith("отказ") else "ok")
        out.append(row["data"] if whole and good else {"класс": "?", "действие": "?", "цель": "?", "мб": "?", "нечитаемо": line})
    return out


def marks(stand: Path):
    try:
        return json.loads(marks_path(stand).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {"ошибка": str(error)}


def need_module(label: str) -> bool:
    if SWEEP.is_file():
        return True
    PROBE.check(label, "есть модуль", False, f"нет модуля {SWEEP}")
    return False


def mb_spellings(*decimal_mb: float) -> set:
    total = sum(decimal_mb)
    return {round(total), int(total), round(total * 1e6 / 1048576), int(total * 1e6 / 1048576)}


KEPT_IMAGES = ("jig-stand-used:v1", "jig-stand-young:v1", "jig-stand-svc:latest", "jig-stand-svc:previous",
               "jig-stand-svc:20261001_1200_abcdef1", "jig-stand-neighbour-bot-web:v3", "jig-stand-multi:v2",
               "jig-stand-multi:latest", MID_APP, DANGLING_OLD)


def image_ids_of(*refs: str) -> set:
    return {r["ID"] for r in images() if f"{r['Repository']}:{r['Tag']}" in refs}


# ─────────────────────────────── случаи ──────────────────────────────────────

def case_d1(stand: Path) -> None:
    """Сухой прогон: ничего не меняет, журнала нет, опись называет образы, кэша в ней нет, итог с МБ."""
    if not need_module("D1"):
        return
    image_history(stand)
    run = sweep(stand, "--ночь", "--dry-run", *KEYS)
    PROBE.check("D1", "код 0", run.rc == 0, run)
    PROBE.check("D1", "изменяющих вызовов нет", not mutating(stand), mutating(stand))
    PROBE.check("D1", "журнал удалений не создан", not journal_path(stand).exists())
    rows = run.rows()
    img = rows.get("образы")
    want_mb = mb_spellings(500, 100)
    PROBE.check("D1", f"строка «образы»: 2 шт., МБ ∈ {sorted(want_mb)}",
                img is not None and img[1] == "2" and img[2].isdigit()
                and any(abs(int(img[2]) - m) <= 1 for m in want_mb), rows)
    PROBE.check("D1", "строки «кэш сборки» нет", not re.search(r"^кэш", run.out, re.M), run)
    total = re.search(r"^docker: убрал бы (\d+), (\d+) МБ$", run.out, re.M)
    PROBE.check("D1", "итог «docker: убрал бы N, M МБ», M не меньше образов",
                total is not None and int(total.group(2)) >= min(want_mb) - 1, run)


def case_d2(stand: Path) -> None:
    """Боевой ход без --разрешено: отказ кодом 2 со словом выключателя, docker не зван."""
    if not need_module("D2"):
        return
    run = sweep(stand, "--ночь", *KEYS)
    PROBE.check("D2", "код 2 и слово DOCKER_SWEEP_ENABLED",
                run.rc == 2 and "DOCKER_SWEEP_ENABLED" in run.out + run.err, run)
    PROBE.check("D2", "calls.log пуст", calls(stand) == [], calls(stand))


def case_d3(stand: Path) -> None:
    """Образы: убираются ровно два старых СВОИХ; висячий без имени и остальные по своим правилам целы."""
    if not need_module("D3"):
        return
    image_history(stand)
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    PROBE.check("D3", "код 0", run.rc == 0, run)
    got = targets(stand, "rmi")
    PROBE.check("D3", f"rmi ровно {{{OLD_APP}, {OLD_WORKER}}}",
                sorted(got) == sorted([OLD_APP, OLD_WORKER]), got)
    kept_ids = image_ids_of(*KEPT_IMAGES)
    touched = [t for t in got if t in KEPT_IMAGES or t in kept_ids
               or t == f"sha256:{hexid('висячий-молодой')}"]
    foreign = [r for r in KEPT_IMAGES if r != DANGLING_OLD and not re.match(OWN_RE, r)]
    PROBE.check("D3", "охраняемые образы стенда свои — судит правило, а не принадлежность",
                not foreign, foreign)
    PROBE.check("D3", "целы: используемый, молодой, latest, previous, откат, защищённый, "
                "двутеговый, оба висячих, 72-часовой", not touched, touched)
    rmi_flags = [c for c in calls(stand) if verb(c) == "rmi" and any(a.startswith("-") for a in c[1:])]
    PROBE.check("D3", "rmi без флагов", not rmi_flags, rmi_flags)
    rows = [r for r in journal(stand) if r.get("класс") == "образы"]
    PROBE.check("D3", "журнал: 2 строки образов «удалено» со всеми ключами",
                len(rows) == 2 and all(r.get("действие") == "удалено" and JOURNAL_KEYS <= set(r) for r in rows)
                and sorted(r.get("цель") for r in rows) == sorted([OLD_APP, OLD_WORKER]),
                journal(stand))


def case_d14(stand: Path) -> None:
    """Правило защиты одно: что назвал --защищённые (его зовёт дверь выката), то и цело у уборки."""
    if not need_module("D14"):
        return
    image_history(stand)
    # Второе имя старого образа — чужое и под защитой: образ защищён целиком.
    listing = json.loads((stand / "dfv.json").read_text(encoding="utf-8"))
    listing["Images"].append(image("neighbour-bot-keep", "v9", "old", 200, "500MB"))
    (stand / "dfv.json").write_text(json.dumps(listing, ensure_ascii=False), encoding="utf-8")
    run = sweep(stand, "--защищённые", *PROTECT)
    want = sorted([OLD_APP, "neighbour-bot-keep:v9", "jig-stand-neighbour-bot-web:v3"])
    PROBE.check("D14", f"--защищённые: код 0 и ровно {want}", run.rc == 0 and sorted(run.out.split()) == want, run)
    PROBE.check("D14", "--защищённые ничего не меняет", not mutating(stand), mutating(stand))
    run = sweep(stand, "--защищённые", "--защита", "[")
    PROBE.check("D14", "негодная регулярка: код 1 и имя ключа", run.rc == 1 and "DOCKER_SWEEP_PROTECT" in run.out, run)
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    PROBE.check("D14", f"уборка по тому же правилу: снят только {OLD_WORKER}",
                run.rc == 0 and targets(stand, "rmi") == [OLD_WORKER], (run, targets(stand, "rmi")))


def case_d4(stand: Path) -> None:
    """Контейнеры: остановленный старше 24 ч — `rm <полный id>`; молодой, running, защищённые целы."""
    if not need_module("D4"):
        return
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    old = hexid("контейнер-old_builder")
    got = targets(stand, "rm")
    PROBE.check("D4", "код 0, rm ровно [полный id old_builder]", run.rc == 0 and got == [old], (run, got))
    flags = [c for c in calls(stand) if verb(c) == "rm" and len(c) != 2]
    PROBE.check("D4", "rm без -v/-f, по одному id", not flags, flags)


def case_d5(stand: Path) -> None:
    """Тома: без --тома не трогаются и не помечаются; свой отвязанный — метка → 2 ч ничего → 25 ч удалён."""
    if not need_module("D5"):
        return
    base = ("--ночь", "--разрешено", *KEYS)
    # Свои все три: иначе именованный и молодой отсеялись бы принадлежностью раньше своих правил,
    # а ход без --тома не нашёл бы кандидатов и при снятом выключателе.
    own_volume_history(stand, NOW, VOL_OLD, VOL_NAMED, VOL_YOUNG)
    sweep(stand, *base, now=NOW + H // 2)
    PROBE.check("D5", "без --тома: volume rm не зван", not targets(stand, "volume rm"), calls(stand))
    looked = [c for c in calls(stand) if verb(c) == "volume inspect"]
    PROBE.check("D5", "без --тома: volume inspect не зван, тома не помечены (M-3)",
                not looked and not volume_marks(stand), (looked, volume_marks(stand)))
    first = sweep(stand, *base, "--тома", now=NOW + H)
    m1 = marks(stand)
    PROBE.check("D5", "первый проход с --тома: код 0, удалений томов нет",
                first.rc == 0 and not targets(stand, "volume rm"), (first, targets(stand, "volume rm")))
    PROBE.check("D5", "метка: старый безымянный помечен эпохой прохода; занятый, именованный и молодой — нет",
                isinstance(m1, dict) and m1.get(VOL_OLD) == NOW + H
                and VOL_USED not in m1 and VOL_NAMED not in m1 and VOL_YOUNG not in m1, m1)
    sweep(stand, *base, "--тома", now=NOW + 3 * H)
    PROBE.check("D5", "через 2 ч: не удаляет, метка прежняя",
                not targets(stand, "volume rm") and marks(stand).get(VOL_OLD) == NOW + H,
                (targets(stand, "volume rm"), marks(stand)))
    third = sweep(stand, *base, "--тома", now=NOW + 26 * H)
    PROBE.check("D5", "через 25 ч: volume rm ровно [старый безымянный]",
                third.rc == 0 and targets(stand, "volume rm") == [VOL_OLD], (third, targets(stand, "volume rm")))
    PROBE.check("D5", "volume prune не зван ни разу", not any(c[:2] == ["volume", "prune"] for c in calls(stand)))


def case_d5b(stand: Path) -> None:
    """Том стал занятым между проходами: не удалён, метка снята."""
    if not need_module("D5b"):
        return
    write_snapshot(stand, vols={VOL_OLD, VOL_USED, VOL_NAMED})
    base = ("--ночь", "--разрешено", "--тома", *KEYS)
    own_volume_history(stand, NOW - H, VOL_OLD)
    sweep(stand, *base)
    PROBE.check("D5b", "первый проход пометил старый безымянный", marks(stand).get(VOL_OLD) == NOW, marks(stand))
    set_links(stand, VOL_OLD, 1)
    run = sweep(stand, *base, now=NOW + 25 * H)
    PROBE.check("D5b", "через 25 ч при Links 1: не удалён, код 0",
                run.rc == 0 and not targets(stand, "volume rm"), (run, targets(stand, "volume rm")))
    PROBE.check("D5b", "в метках нет ни одного тома стенда", volume_marks(stand) == [], marks(stand))


def case_d7(stand: Path) -> None:
    """Порог давления: образ 72 ч по давлению убран, ночью цел."""
    if not need_module("D7"):
        return
    sweep(stand, "--ночь", "--разрешено", *KEYS)
    PROBE.check("D7", f"ночью (168 ч) {MID_APP} цел", MID_APP not in targets(stand, "rmi"), targets(stand, "rmi"))
    other = make_stand()
    try:
        image_history(other)
        run = sweep(other, "--давление", "--разрешено", *KEYS)
        PROBE.check("D7", f"по давлению (48 ч) {MID_APP} убран, код 0",
                    run.rc == 0 and MID_APP in targets(other, "rmi"), (run, targets(other, "rmi")))
        PROBE.check("D7", "по давлению молодой (10 ч) цел", "jig-stand-young:v1" not in targets(other, "rmi"),
                    targets(other, "rmi"))
    finally:
        leak = forbidden(calls(other))
        PROBE.check("D7", "второй стенд: запретных вызовов нет", not leak, leak)
        shutil.rmtree(other, ignore_errors=True)


def case_d8(stand: Path) -> None:
    """Отказ rmi: обе попытки сделаны, в журнале две строки «отказ: <первая строка>», код 0."""
    if not need_module("D8"):
        return
    image_history(stand)
    (stand / "fail-rmi").write_text("")
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    PROBE.check("D8", "код 0, rmi звана 2 раза (отказ первой не останавливает вторую)",
                run.rc == 0 and sorted(targets(stand, "rmi")) == sorted([OLD_APP, OLD_WORKER]),
                (run, targets(stand, "rmi")))
    refused = [r for r in journal(stand) if r.get("класс") == "образы"]
    want = {t: f"отказ: Error: conflict: unable to remove {t}: stand refuses" for t in (OLD_APP, OLD_WORKER)}
    PROBE.check("D8", "журнал: две строки «отказ: <первая строка ошибки docker>»",
                len(refused) == 2 and all(want.get(r.get("цель")) == r.get("действие") for r in refused),
                journal(stand))


def case_d9(stand: Path) -> None:
    """Нет docker в PATH: «docker не установлен», код 0 (PATH — пустой каталог стенда)."""
    if not need_module("D9"):
        return
    run = sweep(stand, "--ночь", "--dry-run", *KEYS, with_docker=False)
    PROBE.check("D9", "код 0 и «docker не установлен»", run.rc == 0 and "docker не установлен" in run.out, run)
    PROBE.check("D9", "заглушка не звана (её нет в PATH)", calls(stand) == [], calls(stand))


def case_d10(stand: Path) -> None:
    """Журнал 0640 (как у всех журналов emit) при umask 0; stdout в /dev/full — код 0, удаление дошло."""
    if not need_module("D10"):
        return
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    mode = journal_path(stand).stat().st_mode & 0o777 if journal_path(stand).exists() else None
    PROBE.check("D10", "журнал есть, посторонним закрыт: режим 0640 (umask прогона 0)", run.rc == 0 and mode == 0o640,
                (run, oct(mode) if mode is not None else "нет"))
    other = make_stand()
    try:
        image_history(other)
        with open("/dev/full", "wb") as full:
            closed = sweep(other, "--ночь", "--разрешено", *KEYS, stdout=full)
        PROBE.check("D10", f">/dev/full: код 0, rmi {OLD_APP} и rm дошли",
                    closed.rc == 0 and OLD_APP in targets(other, "rmi") and targets(other, "rm"),
                    (closed, targets(other, "rmi")))
    finally:
        shutil.rmtree(other, ignore_errors=True)


def case_d11(stand: Path) -> None:
    """Все режимы подряд: ни одного prune-всего, rm/rmi с -f/-v, builder prune; а работа была."""
    if not need_module("D11"):
        return
    image_history(stand)
    own_volume_history(stand, NOW - 2 * H, VOL_OLD)
    for args, now in ((("--ночь", "--dry-run", "--тома"), NOW),
                      (("--ночь", "--разрешено", "--тома"), NOW),
                      (("--давление", "--разрешено", "--тома"), NOW + H),
                      (("--после-выката", "--разрешено"), NOW + 2 * H),
                      (("--ночь", "--разрешено", "--тома"), NOW + 26 * H)):
        sweep(stand, *args, *KEYS, now=now)
    every = calls(stand)
    PROBE.check("D11", "запретных вызовов нет", not forbidden(every), forbidden(every))
    PROBE.check("D11", "проба не пуста: rmi, rm и volume rm случились",
                all(any(verb(c) == v for c in every) for v in ("rmi", "rm", "volume rm")),
                sorted({verb(c) for c in every}))


OLD_BUILDER = hexid("контейнер-old_builder")


def case_c1(stand: Path) -> None:
    """Список своих пуст или не задан: боевой ход ночью и по давлению отказывает, docker не зван (C-1)."""
    if not need_module("C1"):
        return
    for label, args in (("без --свои, ночь", ("--ночь", "--разрешено", *PROTECT)),
                        ("--свои \"\", ночь", ("--ночь", "--разрешено", "--свои", "", *PROTECT)),
                        ("без --свои, давление", ("--давление", "--разрешено", *PROTECT))):
        run = sweep(stand, *args)
        PROBE.check("C1", f"{label}: код 2 и слово DOCKER_SWEEP_OWN",
                    run.rc == 2 and "DOCKER_SWEEP_OWN" in run.out + run.err, run)
    PROBE.check("C1", "calls.log пуст (отказ до первого вызова docker)", calls(stand) == [], calls(stand))


def case_c2(stand: Path) -> None:
    """Чужой compose-проект без --защита: его остановленный контейнер цел, снят только свой (C-1)."""
    if not need_module("C2"):
        return
    add_container(stand, container("shop-postgres-1", "postgres:17", "exited", 48,
                                   labels={"com.docker.compose.project": "shop"}))
    run = sweep(stand, "--ночь", "--разрешено", *OWN)
    got = targets(stand, "rm")
    PROBE.check("C2", "код 0, rm ровно [old_builder]: shop-postgres-1, neighbour-bot-worker, plain_name целы",
                run.rc == 0 and got == [OLD_BUILDER], (run, got))


def case_c3(stand: Path) -> None:
    """Свой остановленный контейнер с подключённым томом не снимается (C-1)."""
    if not need_module("C3"):
        return
    add_container(stand, container(OWN_DB, "postgres:17", "exited", 48, labels=OWN_LABELS, mounts=(VOL_USED,)))
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    got = targets(stand, "rm")
    PROBE.check("C3", f"код 0, {OWN_DB} (том подключён) цел, old_builder снят",
                run.rc == 0 and hexid(f"контейнер-{OWN_DB}") not in got and OLD_BUILDER in got, (run, got))


def case_c4(stand: Path) -> None:
    """Безымянный том чужого проекта после его `compose down` не удаляется даже с --тома (C-1)."""
    if not need_module("C4"):
        return
    write_snapshot(stand, vols={VOL_OLD})
    foreign = "neighbour-bot-postgres-1"
    add_container(stand, container(foreign, "postgres:15-alpine", "running", 0,
                                   labels={"com.docker.compose.project": "neighbour-bot"}, mounts=(VOL_OLD,)))
    set_links(stand, VOL_OLD, 1)
    base = ("--ночь", "--разрешено", "--тома", *KEYS)
    sweep(stand, *base)
    drop_container(stand, foreign)
    set_links(stand, VOL_OLD, 0)
    for hours in (1, 3, 26, 50):
        sweep(stand, *base, now=NOW + hours * H)
    PROBE.check("C4", "за 50 ч после отвязки volume rm не зван ни разу",
                not targets(stand, "volume rm"), targets(stand, "volume rm"))


POSTGIS = "jig-stand-postgis:16-3.4"


def case_m1(stand: Path) -> None:
    """Возраст образа — от появления на машине: скачанный сегодня образ двухлетней сборки цел (M-1)."""
    if not need_module("M1"):
        return
    rows = json.loads((stand / "dfv.json").read_text(encoding="utf-8"))["Images"]
    write_images(stand, rows + [image("jig-stand-postgis", "16-3.4", "postgis", 17000, "400MB")])
    for hours, gone in ((0, False), (24, False), (170, True)):
        sweep(stand, "--ночь", "--разрешено", *KEYS, now=NOW + hours * H)
        PROBE.check("M1", f"через {hours} ч после появления: {POSTGIS} {'снят' if gone else 'цел'}",
                    (POSTGIS in targets(stand, "rmi")) == gone, targets(stand, "rmi"))


def case_m2(stand: Path) -> None:
    """Итог «убрано» — сумма строк классов; 30 ГБ кэша сборки снимка и приманка prune-reclaimed в нём не видны."""
    if not need_module("M2"):
        return
    image_history(stand)
    (stand / "prune-reclaimed").write_text("1.5GB")
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    rows = run.rows()
    total = re.search(r"^docker: убрано (\d+), (\d+) МБ$", run.out, re.M)
    want = mb_spellings(500, 100)
    PROBE.check("M2", f"итог: убрано 3 (2 своих образа и old_builder), МБ ∈ {sorted(want)}",
                run.rc == 0 and total is not None and total.group(1) == "3"
                and any(abs(int(total.group(2)) - m) <= 1 for m in want), run)
    PROBE.check("M2", "итог — сумма строк контейнеров, образов и томов",
                total is not None and set(rows) == set(CLASSES)
                and sum(int(r[1]) for r in rows.values()) == int(total.group(1))
                and sum(int(r[2]) for r in rows.values()) == int(total.group(2)), (rows, run))


def case_m4(stand: Path) -> None:
    """Остановленный руками контейнер (`docker run`, без метки compose, имя не своё) цел (M-4)."""
    if not need_module("M4"):
        return
    add_container(stand, container("tool", "busybox:latest", "exited", 48))
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    got = targets(stand, "rm")
    PROBE.check("M4", "код 0, tool цел, old_builder снят",
                run.rc == 0 and hexid("контейнер-tool") not in got and OLD_BUILDER in got, (run, got))


DAEMON_STUB = f'''#!/usr/bin/env python3
import sys
with open(sys.argv[0].rsplit("/project/", 1)[0] + "/calls.log", "a", encoding="utf-8") as log:
    log.write("docker-sweep\\t{SWEEP_STUB_MARK} " + " ".join(sys.argv[1:]) + "\\n")
'''


def load_disk_probe():
    spec = importlib.util.spec_from_file_location("test_disk_report_stand", DISK_PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def daemon_script(label: str):
    """disk-cleanup.sh рядом с пробой, если он читает дверь DOCKER_SWEEP_SCRIPT; иначе None."""
    disk = load_disk_probe()
    script = disk.cleanup_script()
    if not PROBE.check(label, "демон читает дверь DOCKER_SWEEP_SCRIPT (иначе не запускаю: пошёл бы настоящий)",
                       "DOCKER_SWEEP_SCRIPT" in script.read_text(encoding="utf-8"), script):
        return None, None
    return disk, script


def install_layout(stand: Path, script: Path) -> Path:
    """Копия демона в раскладке установки (razlozhit-harnes.sh: harness/demons → harness/demons,
    harness/scripts → scripts): демон ищет scripts/lib по пути «../../scripts» от себя, а в пакете
    рядом с harness/demons лежит не scripts, а harness/scripts. Каталог scripts установки — каталог
    этой пробы: и в проекте, и в пакете она лежит среди scripts."""
    demons = stand / "install/harness/demons"
    demons.mkdir(parents=True)
    copy = demons / script.name
    shutil.copy2(script, copy)
    (stand / "install/scripts").symlink_to(HERE, target_is_directory=True)
    return copy


def run_daemon(disk, script: Path, label: str, conf: str, args: tuple = (), pct: str = "50") -> tuple:
    """Прогон демона на стенде test_disk_report: docker и docker-sweep.py — заглушки с журналом вызовов.

    Возвращает (код, аргументы вызовов заглушки docker-sweep, вывод, аргументы вызовов docker)."""
    stand = disk.make_stand()
    try:
        script = install_layout(stand, script)
        door = stand / "project/scripts/docker-sweep.py"
        door.write_text(DAEMON_STUB, encoding="utf-8")
        door.chmod(0o755)
        env = disk.stand_env(stand) | {"DOCKER_SWEEP_SCRIPT": str(door)}
        bad = disk.stubs_in_front(stand) or disk.sweep_door_off_stand(stand, script)
        if bad or not Path(env["DOCKER_SWEEP_SCRIPT"]).resolve().is_relative_to(stand.resolve()):
            print(f"ПЛОХО СТЕНД: {bad or 'DOCKER_SWEEP_SCRIPT вне стенда'} — демон не запущен, проба остановлена")
            raise SystemExit(2)
        disk.set_conf(stand, disk.REPEAT_H, conf)
        (stand / "pct").write_text(pct)
        proc = subprocess.run(["bash", str(script), *args], cwd=stand, env=env, capture_output=True,
                              timeout=CLEANUP_TIMEOUT)
        out = proc.stdout.decode("utf-8", "replace")
        log = disk.calls(stand)
        sweeps = [a for n, a, *_ in log if n == "docker-sweep"]
        real = [f"{n} {a}" for n, a, *_ in log
                if (n == "docker-sweep" and not a.startswith(SWEEP_STUB_MARK))
                or (n == "docker" and "system df" in a and "-v" in a.split())]
        PROBE.check(label, f"страж — настоящий docker-sweep.py не ходил ({conf.strip() or 'нет ключа'})",
                    not real, real)
        return proc.returncode, [s.split()[1:] for s in sweeps], out, [a for n, a, *_ in log if n == "docker"]
    finally:
        shutil.rmtree(stand, ignore_errors=True)


def case_d12(_stand: Path) -> None:
    """Демон: дверь DOCKER_SWEEP_SCRIPT, выключатель DOCKER_SWEEP_ENABLED (умолчание 1), ключи по режиму."""
    disk, script = daemon_script("D12")
    if disk is None:
        return
    seen = {}
    for label, conf, args, pct in (("нет ключа", "", (), "50"),
                                   ("ключ 0", "DOCKER_SWEEP_ENABLED=0\n", (), "50"),
                                   ("ключ 1", "DOCKER_SWEEP_ENABLED=1\nDOCKER_SWEEP_OWN=^jig-stand\n", (), "50"),
                                   ("сети 0", "DOCKER_SWEEP_NETWORKS=0\n", (), "50"),
                                   ("ключ 1 --dry-run", "DOCKER_SWEEP_ENABLED=1\n", ("--dry-run",), "50"),
                                   ("ключ 1 --по-давлению", "DOCKER_SWEEP_ENABLED=1\n", ("--по-давлению",), "86")):
        seen[label] = run_daemon(disk, script, "D12", conf, args, pct)[:3]
    off_line = lambda out: any("выключена" in l and re.search(r"docker|DOCKER_SWEEP", l) for l in out.splitlines())
    rc, sweeps, out = seen["ключ 0"]
    PROBE.check("D12", "ключ 0: код 0, строка «… docker … выключена», заглушка не звана",
                rc == 0 and not sweeps and off_line(out), (rc, sweeps, out[-500:]))
    rc, sweeps, out = seen["нет ключа"]
    PROBE.check("D12", "нет ключа (конфиг копии старше ключа): уборка включена, --разрешено и реестр сетей",
                rc == 0 and len(sweeps) == 1 and {"--разрешено", "--реестр"} <= set(sweeps[0]),
                (rc, sweeps, out[-500:]))
    rc, sweeps, out = seen["сети 0"]
    PROBE.check("D12", "DOCKER_SWEEP_NETWORKS=0: ход зван, но без реестра сетей",
                rc == 0 and len(sweeps) == 1 and "--разрешено" in sweeps[0] and "--реестр" not in sweeps[0],
                (rc, sweeps, out[-500:]))
    rc, sweeps, out = seen["ключ 1"]
    PROBE.check("D12", "ключ 1: заглушка звана 1 раз с --ночь и --разрешено",
                rc == 0 and len(sweeps) == 1 and {"--ночь", "--разрешено"} <= set(sweeps[0])
                and "--dry-run" not in sweeps[0], (rc, sweeps, out[-500:]))
    PROBE.check("D12", "ключ 1: список своих DOCKER_SWEEP_OWN доходит ключом «--свои ^jig-stand»",
                len(sweeps) == 1 and any(sweeps[0][i:i + 2] == ["--свои", "^jig-stand"]
                                         for i in range(len(sweeps[0]))), (sweeps, out[-500:]))
    rc, sweeps, out = seen["ключ 1 --dry-run"]
    PROBE.check("D12", "--dry-run демона: заглушка с --dry-run и без --разрешено",
                rc == 0 and len(sweeps) == 1 and "--dry-run" in sweeps[0] and "--разрешено" not in sweeps[0],
                (rc, sweeps, out[-500:]))
    rc, sweeps, out = seen["ключ 1 --по-давлению"]
    PROBE.check("D12", "--по-давлению: заглушка с --давление и --разрешено",
                len(sweeps) == 1 and {"--давление", "--разрешено"} <= set(sweeps[0]) and "--ночь" not in sweeps[0],
                (rc, sweeps, out[-500:]))


def case_d13(_stand: Path) -> None:
    """Выкат не убирает docker: ни docker-sweep, ни prune (текстовая проба). Уборка идёт только
    у демона ночью и по давлению под выключателем, где её держит deploy.lock."""
    lines = DEPLOY.read_text(encoding="utf-8").splitlines()
    final = next((i for i, l in enumerate(lines) if re.match(r'\s*say "deploy ok', l)), None)
    PROBE.check("D13", "итоговая строка say \"deploy ok есть (текст выката прочитан)", final is not None)
    sweeps = [(i + 1, l.strip()) for i, l in enumerate(lines)
              if not l.lstrip().startswith("#") and ("docker-sweep" in l or re.search(r"\bprune\b", l))]
    PROBE.check("D13", "вызова docker-sweep и prune нет (вне комментариев)", not sweeps, sweeps)


# Чужие проекты этой машины (запрет владельца): старые, без контейнеров, вне --защита.
FOREIGN_IMAGES = (("other_bot-web", "v1", "чужой-ob"), ("other-app", "v2", "чужой-oa"),
                  ("dbadmin/dbadmin", "5.2", "чужой-dba"), ("neighbour_1-api", "v1", "чужой-n1"),
                  ("neighbour-bot-api", "v7", "чужой-nb"))


def case_t1(stand: Path) -> None:
    """Образы: снимается только СВОЙ (репозиторий в списке своих); чужие и висячий без имени целы."""
    if not need_module("T1"):
        return
    foreign = [image(repo, tag, ident, 400, "200MB") for repo, tag, ident in FOREIGN_IMAGES]
    for mode in ("--ночь", "--давление"):
        # Свой стенд на режим: первый ход снял бы свой образ и обеднил снимок второго.
        here = stand if mode == "--ночь" else make_stand()
        try:
            write_images(here, images() + foreign)
            # Защита пуста: чужое должно уцелеть по принадлежности, а не по списку защиты.
            # Первая встреча за 500 ч до хода: возраст от появления (M-1) уже не держит ни один образ.
            sweep(here, mode, "--разрешено", *OWN, now=NOW - 500 * H)
            run = sweep(here, mode, "--разрешено", *OWN)
            got = targets(here, "rmi")
            hit = sorted({t for t in got if not t.startswith("jig-stand")})
            PROBE.check("T1", f"{mode}: rmi чужих и висячего нет", run.rc == 0 and not hit, (run, hit))
            PROBE.check("T1", f"{mode}: свой старый {OLD_APP} снят", OLD_APP in got, got)
        finally:
            if here is not stand:
                leak = forbidden(calls(here))
                PROBE.check("T1", "второй стенд: запретных вызовов нет", not leak, leak)
                shutil.rmtree(here, ignore_errors=True)


def case_t2(stand: Path) -> None:
    """Кэш сборки: `builder prune` не зовётся ни в одном режиме; сухой ход и ход после выката ничего не меняют."""
    if not need_module("T2"):
        return
    image_history(stand)
    for args in (("--ночь", "--dry-run"), ("--после-выката", "--разрешено")):
        sweep(stand, *args, *KEYS, "--кэш-гб", "2")
    PROBE.check("T2", "сухой ход и после выката: изменяющих вызовов нет", not mutating(stand), mutating(stand))
    for args in (("--ночь", "--разрешено"), ("--давление", "--разрешено")):
        sweep(stand, *args, *KEYS, "--кэш-гб", "2")
    # Кэш не несёт меток проекта: любой builder prune чистит кэш всех проектов машины.
    prunes = [c for c in calls(stand) if verb(c) == "builder prune"]
    PROBE.check("T2", "ни одного builder prune в четырёх режимах", not prunes, prunes)
    PROBE.check("T2", "проба не пуста: ночью снят свой образ", OLD_APP in targets(stand, "rmi"),
                targets(stand, "rmi"))


def hold_deploy_lock(stand: Path):
    """deploy.lock держит выкат (flock), как scripts/deploy.sh. Место — locks/ рядом с журналом
    уборки: журнал и лок оба живут в LOG_DIR у демона и у выката."""
    path = stand / "locks" / "deploy.lock"
    path.parent.mkdir(exist_ok=True)
    handle = open(path, "a")
    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    handle.write(f"{os.getpid()}\nвыкат пробы T3\n")
    handle.flush()
    return handle


def case_t3(stand: Path) -> None:
    """Идёт выкат (deploy.lock держится): ночью и по давлению ничего не удаляется, причина названа;
    лок-файл без держателя (после выката он остаётся) уборку не останавливает."""
    if not need_module("T3"):
        return
    image_history(stand)
    lock = hold_deploy_lock(stand)
    try:
        for mode in ("--ночь", "--давление"):
            run = sweep(stand, mode, "--разрешено", *KEYS)
            PROBE.check("T3", f"{mode} при держимом deploy.lock: изменяющих вызовов нет",
                        not mutating(stand), mutating(stand))
            PROBE.check("T3", f"{mode}: код 0 и причина со словом deploy.lock",
                        run.rc == 0 and "deploy.lock" in run.out + run.err, run)
    finally:
        lock.close()
    run = sweep(stand, "--ночь", "--разрешено", *KEYS)
    PROBE.check("T3", "лок отпущен, файл лежит: уборка идёт (rmi своего старого)",
                run.rc == 0 and OLD_APP in targets(stand, "rmi"), (run, targets(stand, "rmi")))


def case_t6(stand: Path) -> None:
    """deploy.lock есть, но не читается: идёт ли выкат — неизвестно, поэтому ничего не удаляется."""
    if not need_module("T6"):
        return
    image_history(stand)
    lock = stand / "locks" / "deploy.lock"
    lock.parent.mkdir(exist_ok=True)
    lock.write_text("")
    lock.chmod(0)
    try:
        try:
            open(lock).close()
            unreadable = False
        except PermissionError:
            unreadable = True
        # Под root права 000 не держат: без нечитаемого замка случай ничего не судит.
        if not PROBE.check("T6", "стенд: замок нечитаем", unreadable, lock):
            return
        for mode in ("--ночь", "--давление"):
            run = sweep(stand, mode, "--разрешено", *KEYS)
            PROBE.check("T6", f"{mode} при нечитаемом deploy.lock: изменяющих вызовов нет",
                        not mutating(stand), mutating(stand))
            PROBE.check("T6", f"{mode}: код 0 и причина со словом deploy.lock",
                        run.rc == 0 and "deploy.lock" in run.out + run.err, run)
    finally:
        lock.chmod(0o600)


def daemon_prunes(docker_calls: list) -> list:
    return [a for a in docker_calls if re.search(r"\bprune\b", a)]


def case_t4(_stand: Path) -> None:
    """Демон: голого prune по всему docker нет ни при выключателе 0, ни при 1 (при 1 docker убирает
    только docker-sweep.py со списком своих)."""
    disk, script = daemon_script("T4")
    if disk is None:
        return
    for conf in ("", "DOCKER_SWEEP_ENABLED=0\n", "DOCKER_SWEEP_ENABLED=1\nDOCKER_SWEEP_OWN=^jig-stand\n"):
        rc, sweeps, out, docker_calls = run_daemon(disk, script, "T4", conf)
        PROBE.check("T4", f"{conf.strip() or 'нет ключа'}: ни одного docker … prune",
                    rc == 0 and not daemon_prunes(docker_calls), (rc, daemon_prunes(docker_calls), out[-300:]))
        want = 0 if "ENABLED=0" in conf else 1
        PROBE.check("T4", f"{conf.strip() or 'нет ключа'}: docker-sweep.py зван {want} раз",
                    len(sweeps) == want, sweeps)


def case_t5(_stand: Path) -> None:
    """Срок остановленных контейнеров — только DOCKER_STOPPED_KEEP_H, и только через docker-sweep.py.

    Форма «шаг 2б удалён»: шаг с `container prune` при ключе 0 нарушил бы T4, а при ключе 1 он
    дублирует класс «контейнеры» механизма без списка своих. Приманка STOPPED_KEEP_H=5 (имя, которое
    нигде не задаётся) не должна дойти ни до одного вызова."""
    disk, script = daemon_script("T5")
    if disk is None:
        return
    conf = "DOCKER_SWEEP_ENABLED=1\nDOCKER_SWEEP_OWN=^jig-stand\nDOCKER_STOPPED_KEEP_H=48\nSTOPPED_KEEP_H=5\n"
    rc, sweeps, out, docker_calls = run_daemon(disk, script, "T5", conf)
    container_prunes = [a for a in docker_calls if a.startswith("container prune")]
    PROBE.check("T5", "container prune демоном не зван", not container_prunes, container_prunes)
    PROBE.check("T5", "docker-sweep.py получил «--контейнеры-ч 48»",
                len(sweeps) == 1 and any(sweeps[0][i:i + 2] == ["--контейнеры-ч", "48"]
                                         for i in range(len(sweeps[0]))), (sweeps, out[-300:]))
    decoy = [a for a in docker_calls if "until=5h" in a] + [l for l in out.splitlines() if "старше 5ч" in l]
    PROBE.check("T5", "приманка STOPPED_KEEP_H=5 не дошла ни до вызова, ни до вывода", not decoy, decoy)


# ─────────────── С12-B: версии, живые образы, предел опроса, свои по умолчанию ───────────────

APP_VERSIONS = tuple(("jig-stand-app", f"v{i}", f"app-v{i}", 400 - 10 * i, "100MB") for i in range(1, 6))


def first_seen_then_sweep(stand: Path, *args: str, keep: str | None) -> Run:
    """Первая встреча за 500 ч до хода (M-1 не держит), затем боевой ход в NOW."""
    sweep(stand, "--ночь", "--разрешено", *args, now=NOW - 500 * H, keep=keep)
    return sweep(stand, "--ночь", "--разрешено", *args, keep=keep)


def case_v1(stand: Path) -> None:
    """Хранить N последних версий репозитория: новейшие по сборке N целы, старше — сняты; умолчание 3."""
    if not need_module("V1"):
        return
    for keep, gone in (("2", ("v1", "v2", "v3")), ("0", ("v1", "v2", "v3", "v4", "v5")), (None, ("v1", "v2"))):
        here = make_stand()
        try:
            write_images(here, [image(*spec) for spec in APP_VERSIONS])
            run = first_seen_then_sweep(here, *KEYS, keep=keep)
            got = sorted(targets(here, "rmi"))
            want = sorted(f"jig-stand-app:{v}" for v in gone)
            PROBE.check("V1", f"--хранить-версий {keep or 'не задан (умолчание)'}: rmi ровно {want}",
                        run.rc == 0 and got == want, (run, got))
        finally:
            shutil.rmtree(here, ignore_errors=True)


def live_record(path: Path, ref: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"тег": "deploy-proba", "sha": "abcdef123456",
                                "образы": {ref.split(":")[0]: next(iter(image_ids_of(ref)))}},
                               ensure_ascii=False), encoding="utf-8")


def case_v2(stand: Path) -> None:
    """Живые образы целы: из «был живым» (явный путь и место по паспорту), по ссылке контейнера;
    нечитаемая запись «был живым» — ни одного rmi."""
    if not need_module("V2"):
        return
    image_history(stand)
    live = stand / "live" / "deploy-live.json"
    live_record(live, OLD_APP)
    run = sweep(stand, "--ночь", "--разрешено", *KEYS, "--живые", str(live))
    got = targets(stand, "rmi")
    PROBE.check("V2", f"--живые: {OLD_APP} цел, {OLD_WORKER} снят", run.rc == 0 and OLD_APP not in got
                and OLD_WORKER in got, (run, got))
    other = make_stand()
    try:
        image_history(other)
        state = other / "state"
        (other / "etc" / "install.conf").write_text(f'STATE_DIR="{state}"\n', encoding="utf-8")
        live_record(state / "deploy-live.json", OLD_APP)
        rows = json.loads((other / "dfv.json").read_text(encoding="utf-8"))["Images"]
        worker_id = next(iter(image_ids_of(OLD_WORKER)))
        for row in rows:
            if row["ID"] == worker_id:
                row["Containers"] = "N/A"    # как печатает `docker image ls`: счёта контейнеров нет
        write_images(other, rows)
        add_container(other, {**container("worker_once", OLD_WORKER, "exited", 1, labels=OWN_LABELS),
                              "Image": worker_id})
        run = sweep(other, "--ночь", "--разрешено", *KEYS)
        got = targets(other, "rmi")
        PROBE.check("V2", "без --живые: «был живым» найден по STATE_DIR паспорта — "
                    f"{OLD_APP} цел; {OLD_WORKER} под контейнером (Containers N/A) цел",
                    run.rc == 0 and OLD_APP not in got and OLD_WORKER not in got, (run, got))
    finally:
        shutil.rmtree(other, ignore_errors=True)
    broken = make_stand()
    try:
        image_history(broken)
        bad = broken / "live" / "deploy-live.json"
        bad.parent.mkdir()
        bad.write_text("{не json", encoding="utf-8")
        run = sweep(broken, "--ночь", "--разрешено", *KEYS, "--живые", str(bad))
        PROBE.check("V2", "запись «был живым» нечитаема: rmi нет, код 0, причина со словом «был живым»",
                    run.rc == 0 and not targets(broken, "rmi") and "был живым" in run.out, run)
    finally:
        shutil.rmtree(broken, ignore_errors=True)


def case_v3(stand: Path) -> None:
    """Опрос docker без -v и под пределом: сводка места есть; медленный df — запись и уборка идёт;
    медленная опись образов — запись «уборка не выполнена», не молчаливый пропуск."""
    if not need_module("V3"):
        return
    image_history(stand)
    run = sweep(stand, "--ночь", "--dry-run", *KEYS)
    dfs = [c for c in calls(stand) if verb(c) == "system df"]
    PROBE.check("V3", "system df зван, ни разу с -v; строка «docker: место:» с кэшем сборки",
                bool(dfs) and all("-v" not in c for c in dfs)
                and re.search(r"^docker: место: .*кэш сборки", run.out, re.M) is not None, (dfs, run))
    (stand / "slow-df").write_text("")
    started = time.monotonic()
    slow = sweep(stand, "--ночь", "--разрешено", *KEYS, "--предел-с", "2")
    took = time.monotonic() - started
    PROBE.check("V3", f"df виснет: ход уложился (прошло {took:.1f} с), код 0, строка «не уложился в 2 с»",
                slow.rc == 0 and took < 25 and re.search(r"system df не уложился в 2 с", slow.out), slow)
    PROBE.check("V3", f"df виснет: уборка не пропущена — {OLD_APP} снят", OLD_APP in targets(stand, "rmi"),
                targets(stand, "rmi"))
    (stand / "slow-df").unlink()
    (stand / "slow-images").write_text("")
    before = len(targets(stand, "rmi"))
    hung = sweep(stand, "--давление", "--разрешено", *KEYS, "--предел-с", "2")
    PROBE.check("V3", "опись образов виснет: код 0, «не уложился в 2 с» и «уборка не выполнена», rmi нет",
                hung.rc == 0 and "не уложился в 2 с" in hung.out and "уборка не выполнена" in hung.out
                and len(targets(stand, "rmi")) == before, hung)


def case_v4(stand: Path) -> None:
    """Список своих пуст: свои — репозитории STACK_IMAGES паспорта (точное имя); пусто и там — отказ."""
    if not need_module("V4"):
        return
    (stand / "etc" / "harness.conf").write_text('STACK_IMAGES="jig-stand-app jig-stand-worker"\n',
                                                encoding="utf-8")
    run = first_seen_then_sweep(stand, *PROTECT, keep="0")
    got = sorted(targets(stand, "rmi"))
    PROBE.check("V4", f"без --свои при STACK_IMAGES: код 0, rmi ровно {sorted([OLD_APP, OLD_WORKER])}",
                run.rc == 0 and got == sorted([OLD_APP, OLD_WORKER]), (run, got))
    PROBE.check("V4", "контейнер чужого по точному имени compose-проекта (jig-stand) цел",
                not targets(stand, "rm"), targets(stand, "rm"))
    PROBE.check("V4", "вывод называет источник своих — STACK_IMAGES", "STACK_IMAGES" in run.out, run)


def sample_conf() -> Path | None:
    for candidate in (HERE.parent / "harness/config/harness.conf", HERE.parent / "config/harness.conf"):
        if candidate.is_file():
            return candidate
    return None


def case_v5(_stand: Path) -> None:
    """Образец harness.conf: уборка docker включена (1), тома выключены (0) — решение владельца."""
    conf = sample_conf()
    if not PROBE.check("V5", "образец harness.conf найден рядом с пробой", conf is not None, HERE):
        return
    spec = importlib.util.spec_from_file_location("harness_config", HERE / "lib" / "config.py")
    loader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loader)
    keys = {k: v for k, v in loader.из_файла(str(conf)).items() if k.startswith(("DOCKER_SWEEP_", "DOCKER_CACHE_"))}
    PROBE.check("V5", "DOCKER_SWEEP_ENABLED=1", keys.get("DOCKER_SWEEP_ENABLED") == "1", keys)
    PROBE.check("V5", "DOCKER_SWEEP_NETWORKS=1", keys.get("DOCKER_SWEEP_NETWORKS") == "1", keys)
    PROBE.check("V5", "DOCKER_SWEEP_VOLUMES=0", keys.get("DOCKER_SWEEP_VOLUMES") == "0", keys)
    PROBE.check("V5", "чистка кэша сборки выключена", keys.get("DOCKER_CACHE_SWEEP_ENABLED") == "0", keys)
    PROBE.check("V5", "предел кэша 5 ГБ, срок 168 ч",
                (keys.get("DOCKER_CACHE_KEEP_GB"), keys.get("DOCKER_CACHE_KEEP_H")) == ("5", "168"), keys)


def network(name: str, age_h: float, busy: bool = False) -> dict:
    return {"Name": name, "Id": hexid("сеть" + name), "Created": iso_nano(NOW - int(age_h * H)),
            "Labels": {}, "Containers": {hexid("c"): {"Name": "c"}} if busy else {}}


NET_REGISTRY = HERE.parent / "harness/config/retention.yaml"
DEAD_NET = "shop-check-4242-1797764560-api"
DEAD_TOY = "typical-toy-4242-0a1b2c3d_default"


def case_n1(stand: Path) -> None:
    """Пустые сети: снимаются только созданные харнесом, без контейнеров и старше срока; список
    своих пуст — образы не трогаются, а сети всё равно убираются."""
    stopped = network("shop-check-4243-1797764560-web", 100)
    keep = [network("bridge", 9999), network("host", 9999), network("none", 9999),
            network("shop_default", 9999), network("klon-pomoshchnika_default", 9999),
            network("shop-check", 9999), network("shop-check-4242-1797764560", 9999),
            network("typical-toy-moe_default", 9999), stopped,
            network("shop-check-4244-1797764560-young", 5), network("shop-check-4245-1797764560-busy", 100, busy=True)]
    rows = [*keep, network(DEAD_NET, 7), network(DEAD_TOY, 7)]
    (stand / "networks.json").write_text(json.dumps(rows), encoding="utf-8")
    row = container("ostanovlen", "jig-stand-app:v1", "exited", 1)
    row["NetworkSettings"] = {"Networks": {stopped["Name"]: {"NetworkID": stopped["Id"]}}}
    add_container(stand, row)
    dry = sweep(stand, "--ночь", "--dry-run", "--реестр", str(NET_REGISTRY))
    PROBE.check("N1", "сухой ход: обе названы, ничего не снято", not mutating(stand)
                and DEAD_NET in dry.out and DEAD_TOY in dry.out and "сетей харнеса убрал бы 2" in dry.out, dry)
    bare = sweep(stand, "--ночь", "--реестр", str(NET_REGISTRY))
    PROBE.check("N1", "без --разрешено сети не снимаются", not mutating(stand), bare)
    run = sweep(stand, "--ночь", "--разрешено", "--реестр", str(NET_REGISTRY))
    PROBE.check("N1", "сняты ровно две мёртвые сети харнеса", targets(stand, "network rm")
                == [hexid("сеть" + DEAD_NET), hexid("сеть" + DEAD_TOY)], run)
    left = {r["Name"] for r in json.loads((stand / "networks.json").read_text(encoding="utf-8"))}
    PROBE.check("N1", "системные, продукта, клонов, молодая, занятая, с остановленным контейнером целы",
                left == {r["Name"] for r in keep}, left)
    PROBE.check("N1", "пустые чужие названы числом (5)", "пустых не наших 5" in run.out, run)
    PROBE.check("N1", "удаление в журнале", [r["цель"] for r in journal(stand)] == [DEAD_NET, DEAD_TOY],
                journal(stand))


def case_n2(stand: Path) -> None:
    """Негодные записи реестра: по ним не снята ни одна сеть, годная рядом работает, образы убираются."""
    import yaml
    good = {"имя": "годная", "где": "docker networks", "маска": "typical-toy-[0-9]+-[0-9a-f]{8}_default",
            "вид": "сеть", "срок_ч": 6, "уборщик": "scripts/docker-sweep.py: сети"}
    young = network("typical-toy-4343-0a1b2c3d_default", 1)
    bad = {"строка": "просто строка", "широкая": good | {"маска": r"\S+"}, "короткая": good | {"маска": "shop.+"},
           "nan": good | {"срок_ч": float("nan")}, "ноль": good | {"срок_ч": 0},
           "не то место": good | {"где": "/var/tmp"}, "меньше часа": good | {"срок_ч": 1e-9},
           "место списком": good | {"где": ["docker networks"], "маска": "shop[a-z_]+"},
           "не компилируется": good | {"маска": "typical-toy-(?<=a+)[a-z]+"}, "тёзка": good | {"срок_ч": 1}}
    for label, row in bad.items():
        # Негодный срок судится один: рядом с годной строкой действовал бы больший из двух.
        rows = [row] if label in ("nan", "ноль", "меньше часа") else [row, good]
        if label == "тёзка":
            rows = [good | {"маска": "shop_default_[a-z]+"}, good]
        elif isinstance(row, dict):
            rows[0] = row | {"имя": label}
        registry = stand / "реестр.yaml"
        registry.write_text(yaml.safe_dump({"создатели": rows}, allow_unicode=True), encoding="utf-8")
        (stand / "networks.json").write_text(
            json.dumps([network("shop_default", 9999), young, network(DEAD_TOY, 7)]), encoding="utf-8")
        run = sweep(stand, "--ночь", "--разрешено", "--свои", "^jig-stand", "--реестр", str(registry))
        left = {r["Name"] for r in json.loads((stand / "networks.json").read_text(encoding="utf-8"))}
        fair = len(rows) == 2 and label != "тёзка"
        want = {"shop_default", young["Name"]} | (set() if fair else {DEAD_TOY})
        PROBE.check("N2", f"{label}: снято только по годной записи", left == want, (left, run))
        PROBE.check("N2", f"{label}: названа в журнале",
                    sum("негодная запись" in r["действие"] for r in journal(stand)) == (2 if label == "тёзка" else 1),
                    journal(stand))
        PROBE.check("N2", f"{label}: уборка образов дошла до итога", run.rc == 0 and "docker: убрано" in run.out, run)
        for path in stand.glob("*.jsonl"):
            path.unlink()


def set_cache_row(stand: Path, **fields) -> None:
    rows = [line | fields if line["Type"] == "Build Cache" else line for line in DF_LINES]
    (stand / "df.txt").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def cache_prunes(stand: Path, *args: str) -> tuple:
    before = len(calls(stand))
    run = sweep(stand, *args)
    return [c for c in calls(stand)[before:] if verb(c) in MUTATING], run


def case_k1(stand: Path) -> None:
    """Кэш сборки: ход --кэш зовёт одну форму prune и ничего больше, даже если рядом стоит --тома."""
    for label, extra in (("один", ()), ("с --тома и --ночь", ("--тома", "--ночь", *KEYS))):
        got, run = cache_prunes(stand, *CACHE_ARGS, "--разрешено", *extra)
        PROBE.check("K1", f"{label}: единственный изменяющий вызов — prune кэша со сроком и пределом",
                    run.rc == 0 and got == [CACHE_PRUNE], (got, run))
    touched = [c for c in calls(stand) if c[0] in ("volume", "image", "rm", "rmi", "network", "ps")]
    PROBE.check("K1", "тома, образы и контейнеры даже не опрошены", not touched, touched)
    name = stand / "builder-name"
    PROBE.check("K1", "buildx чистит строителя docker, а не выбранного чужого",
                name.exists() and name.read_text() == "default", name)
    # Числа sample-35 26.12: весь кэш 71,03 ГБ, без общих с образами слоёв — 18,5.
    for label, back, freed in (("освобождаемо больше предела", "18.5GB", 13131),
                               ("освобождаемо меньше предела", "4GB", 0)):
        set_cache_row(stand, Size="71.03GB", Reclaimable=back)
        promise = sweep(stand, *CACHE_ARGS, "--dry-run")
        got, run = cache_prunes(stand, *CACHE_ARGS, "--разрешено")
        rows = [r for r in journal(stand) if r["класс"] == "кэш сборки"]
        PROBE.check("K1", f"{label}: обещано и снято {freed} МБ, общие слои не в счёт",
                    f"до {freed} МБ" in promise.out and f"снято {freed} МБ" in run.out
                    and bool(rows) and (rows[-1]["мб"], rows[-1]["действие"]) == (freed, "удалено"),
                    (promise, rows[-1:], run))
        PROBE.check("K1", f"{label}: про общие слои не сказано — причина не в них",
                    "следующими проходами" not in run.out, run)
    (stand / "shared-first").touch()
    for label in ("docker", "buildx"):
        set_cache_row(stand)
        got, run = cache_prunes(stand, *CACHE_ARGS, "--разрешено")
        PROBE.check("K1", f"проход ушёл на общие слои, ответ {label}: «снято 0 МБ» с причиной",
                    "снято 0 МБ" in run.out and "остаток уйдёт следующими проходами" in run.out, run)
        (stand / "with-buildx").touch()
    (stand / "shared-first").unlink()
    set_cache_row(stand)
    (stand / "df-dies-after").touch()
    got, run = cache_prunes(stand, *CACHE_ARGS, "--разрешено")
    PROBE.check("K1", "docker замолчал после чистки: снято, а объём назван неизвестным",
                got == [CACHE_PRUNE] and "объём не известен" in run.out
                and "объём не известен" in journal(stand)[-1]["действие"], (run, journal(stand)[-1:]))


def case_k2(stand: Path) -> None:
    """Кэш сборки не трогается, когда нельзя, и причина названа."""
    image_history(stand)
    allowed = (*CACHE_ARGS, "--разрешено")

    def refused(label: str, word: str, *args: str) -> None:
        got, run = cache_prunes(stand, *args)
        PROBE.check("K2", f"{label}: не тронут, названо «{word}»", not got and word in run.out, (got, run))

    refused("сухой ход", "вернул бы до 24631 МБ", *CACHE_ARGS, "--dry-run")
    refused("без --разрешено", "DOCKER_CACHE_SWEEP_ENABLED", *CACHE_ARGS)
    for label, key, value in (("срок 0", "--срок-ч", "0"), ("срок 23 ч", "--срок-ч", "23"),
                              ("срок словом", "--срок-ч", "неделя"), ("предел словом", "--оставить-гб", "много"),
                              ("предел отрицательный", "--оставить-гб", "-1"), ("предел пуст", "--оставить-гб", "")):
        args = list(allowed)
        args[args.index(key) + 1] = value
        refused(label, "DOCKER_CACHE_KEEP_", *args)
    with hold_deploy_lock(stand):
        refused("идёт выкат", "выкат", *allowed)
    lock = stand / "locks" / "product-tree.lock"
    lock.parent.mkdir(exist_ok=True)
    with open(lock, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        refused("идёт --проверка (замок дерева)", "выкат", *allowed)
    set_cache_row(stand, Active="6")
    refused("идёт сборка", "сборка", *allowed)
    (stand / "df.txt").write_text("", encoding="utf-8")
    refused("docker не ответил про кэш", "не известно", *allowed)
    set_cache_row(stand)
    journal_path(stand).touch()
    journal_path(stand).chmod(0o400)
    refused("журнал удалений не пишется", "журнал удалений", *allowed)
    before = len(mutating(stand))
    night = sweep(stand, "--ночь", "--разрешено", *KEYS)
    PROBE.check("K2", "журнал не пишется: и ночная уборка ничего не удаляет",
                night.rc == 1 and len(mutating(stand)) == before, (night, mutating(stand)))
    journal_path(stand).chmod(0o640)
    (stand / "fail-builder-prune").touch()
    got, run = cache_prunes(stand, *allowed)
    PROBE.check("K2", "отказ docker назван и в журнале",
                "не снят" in run.out and "отказ" in journal(stand)[-1]["действие"], (run, journal(stand)[-1:]))


def case_k3(_stand: Path) -> None:
    """Демон: ключ кэша и ключ уборки docker не включают друг друга; умолчание кэша — выключено."""
    disk, script = daemon_script("K3")
    if disk is None:
        return
    on = "DOCKER_CACHE_SWEEP_ENABLED=1\n"
    for label, conf, args, want_cache, want_sweep in (
            ("нет ключа", "", (), 0, 1),
            ("кэш 1, уборка 0", on + "DOCKER_SWEEP_ENABLED=0\nDOCKER_SWEEP_VOLUMES=1\n", (), 1, 0),
            ("кэш 1, уборка 1", on, (), 1, 1),
            ("кэш 1, --dry-run", on + "DOCKER_CACHE_KEEP_H=72\nDOCKER_CACHE_KEEP_GB=9\n", ("--dry-run",), 1, 1)):
        rc, sweeps, out, _ = run_daemon(disk, script, "K3", conf, args)
        cache = [s for s in sweeps if "--кэш" in s]
        PROBE.check("K3", f"{label}: ходов кэша {want_cache}, прочей уборки {want_sweep}",
                    rc == 0 and (len(cache), len(sweeps) - len(cache)) == (want_cache, want_sweep), (rc, sweeps, out[-300:]))
        PROBE.check("K3", f"{label}: ход кэша не несёт ключа томов", not any("--тома" in s for s in cache), cache)
        dry = "--dry-run" in args
        PROBE.check("K3", f"{label}: право удалять {'не ' if dry else ''}дано, срок и предел из ключей",
                    all(("--разрешено" in s, "--dry-run" in s) == (not dry, dry)
                        and s[s.index("--срок-ч") + 1] == ("72" if dry else "168")
                        and s[s.index("--оставить-гб") + 1] == ("9" if dry else "5") for s in cache), cache)


CASES = (
    ("K1", "кэш сборки: одна форма и ничего больше", case_k1),
    ("K2", "кэш сборки: отказы", case_k2),
    ("K3", "демон: ключ кэша отдельно", case_k3),
    ("N1", "пустые сети харнеса", case_n1),
    ("N2", "негодные записи реестра сетей", case_n2),
    ("D1", "сухой прогон", case_d1),
    ("D2", "без --разрешено — отказ", case_d2),
    ("D3", "правила образов", case_d3),
    ("D4", "правила контейнеров", case_d4),
    ("D5", "тома: две пометки и выдержка", case_d5),
    ("D5b", "том стал занятым", case_d5b),
    ("D7", "порог давления 48 ч", case_d7),
    ("D8", "отказ docker rmi", case_d8),
    ("D9", "docker не установлен", case_d9),
    ("D10", "журнал 0600 и /dev/full", case_d10),
    ("D11", "запретные вызовы за все режимы", case_d11),
    ("D12", "демон: дверь и выключатель", case_d12),
    ("D13", "выкат не убирает docker", case_d13),
    ("D14", "правило защиты одно с дверью выката", case_d14),
    ("C1", "пустой список своих — отказ", case_c1),
    ("C2", "чужой compose-проект цел", case_c2),
    ("C3", "контейнер с томом цел", case_c3),
    ("C4", "безымянный том чужого проекта цел", case_c4),
    ("M1", "возраст образа от появления", case_m1),
    ("M2", "итог без кэша сборки", case_m2),
    ("M4", "контейнер, остановленный руками, цел", case_m4),
    ("T1", "образы: только свои", case_t1),
    ("T2", "кэш сборки не чистится", case_t2),
    ("T3", "идёт выкат — уборка стоит", case_t3),
    ("T4", "демон: голого prune нет", case_t4),
    ("T5", "срок контейнеров — DOCKER_STOPPED_KEEP_H", case_t5),
    ("T6", "замок выката не читается — уборка стоит", case_t6),
    ("V1", "хранить N последних версий", case_v1),
    ("V2", "живые образы целы", case_v2),
    ("V3", "опрос без -v под пределом", case_v3),
    ("V4", "свои по умолчанию — STACK_IMAGES", case_v4),
    ("V5", "образец: уборка включена, тома нет", case_v5),
)


def main() -> int:
    removed = sweep_dead_stands()
    print(f"модуль: {SWEEP}" + ("" if SWEEP.is_file() else " — НЕТ"))
    print(f"стендов умерших прогонов убрано: {removed}")
    only = sys.argv[sys.argv.index("--случай") + 1].split(",") if "--случай" in sys.argv[:-1] else None
    chosen = [c for c in CASES if only is None or c[0] in only]
    if not chosen:      # опечатка в имени случая не должна быть зелёной
        print(f"УБОРКА DOCKER: случая {only} нет")
        return 2
    for label, title, case in chosen:
        PROBE.start(label, title)
        stand = None
        try:
            stand = make_stand()
            case(stand)
        except subprocess.TimeoutExpired as error:
            PROBE.fail(label, f"превышен предел {error.timeout} с")
        except Exception as error:      # поломка пробы или механизма — красный случай, не трасса
            PROBE.fail(label, f"{type(error).__name__}: {error}")
        finally:
            if stand is not None:
                every = calls(stand)
                PROBE.check(label, "страж: запретных вызовов docker нет", not forbidden(every), forbidden(every))
                unknown = [c for c in every if verb(c) not in KNOWN]
                PROBE.check(label, "страж: незнакомых вызовов docker нет", not unknown, unknown)
                shutil.rmtree(stand, ignore_errors=True)
            PROBE.finish()
    print(f"проверок {PROBE.checks}")
    print(f"УБОРКА DOCKER: случаев {PROBE.cases}, неудач {PROBE.failed_cases}")
    return 0 if PROBE.failed_cases == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
