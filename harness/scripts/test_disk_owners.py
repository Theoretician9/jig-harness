#!/usr/bin/env python3
"""Проба описи диска по адресам (scripts/disk-owners.py) и двери удаления для её советов.

Главное — чего опись НЕ советует: живое, занятое, базу, секреты, чужое, последнюю копию; и что отказ
проверки (docker молчит) снимает советы, а не читается как «никто не держит». Стенд — своё маленькое дерево
под --корень; du, find и ionice настоящие, docker, sudo, df и crontab — заглушки. Большого диска проба не
касается: без --корень на конфигах стенда обход обязан отказаться (случай O8). Ничего, кроме стенда, не удаляется.

    python3 scripts/test_disk_owners.py [--случай O2,O5]
Итог: «ОПИСЬ ДИСКА: случаев N, неудач M», код 0/1.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
import copy_seal  # noqa: E402
import disk_owners  # noqa: E402
import neighbor  # noqa: E402
import test_protected_delete_word as base  # noqa: E402
from stand import git_with  # noqa: E402

SCRIPT = HERE / "disk-owners.py"
MB = 1024 * 1024
OLD_DAYS = 200
FAILED: list = []
git = git_with(config=("user.name=p", "user.email=p@p", "init.defaultBranch=main"), timeout=60)


def check(name: str, ok: bool, detail="") -> None:
    print(f"  ок    {name}" if ok else f"  ПЛОХО {name}: {str(detail)[:700]}")
    if not ok:
        FAILED.append(name)


def executable(path: Path, text: str) -> None:
    path.write_text(f"#!/bin/bash\n{text}\n", encoding="utf-8")
    path.chmod(0o755)


class Stand:
    """Дерево диска, конфиги и заглушки; дверь удаления судит носителем этого же стенда."""

    def __init__(self, yard: Path) -> None:
        self.door = base.Door(yard, "disk")
        self.dir, self.log = self.door.dir, self.door.log
        self.tree, self.bin = self.dir / "tree", self.dir / "bin"
        self.backups = self.tree / "copies"
        for path in (self.tree / "srv", self.tree / "etc/nginx", self.backups, self.bin, self.dir / "project"):
            path.mkdir(parents=True)
        self.volumes = self.tree / "var/lib/docker/volumes"
        self.conf(f'PRODUCT_DIR="shop"\nBACKUP_DIR="{self.backups}"\n')
        self.docker()
        (self.dir / "services").write_text("")
        self.sudo()
        executable(self.bin / "df", "printf 'Used\\n1000000\\n'")
        executable(self.bin / "crontab", "exit 1")
        # Дверь тоже спрашивает docker: свой у машины пробы мог бы и молчать.
        self.door.env["PATH"] = f"{self.bin}:{os.environ['PATH']}"

    def conf(self, extra: str) -> None:
        (self.dir / "install.conf").write_text(
            f'LOG_DIR="{self.log}"\nPROJECT_DIR="{self.dir}/project"\nSECRETS_DIR="{self.door.secrets}"\n'
            f'HEARTBEAT_DIR="{self.log}"\nTG_CHAT_ID="{base.ВЛАДЕЛЕЦ}"\nAGENT_USER="agent"\n', encoding="utf-8")
        (self.dir / "harness.conf").write_text(
            f"CONFIRM_MAX_AGE_MIN=60\nCONSENT_BUTTON_TTL_MIN=15\n{extra}", encoding="utf-8")
        self.door.carrier["паспорт"] = base.config.из_файла(str(self.dir / "install.conf"))
        self.door.carrier["ручки"] = base.config.из_файла(str(self.dir / "harness.conf"))

    def sudo(self, given: bool = True) -> None:
        """Право root: команды идут от себя, а настройки служб настоящей машины подменены файлом services."""
        executable(self.bin / "sudo", f'''[ "$1" = -n ] && shift
case " $* " in *" cat "*" /etc/"*|*" cat /home/"*/.config/*|*" cat /lib/"*) exec /bin/cat '{self.dir}/services' ;; esac
exec "$@"''' if given else "echo 'sudo: a password is required' >&2; exit 1")

    def docker(self, volumes: tuple = (), mounts: tuple = (), broken: bool = False,
               info: str = "/var/lib/docker\\t[]") -> None:
        listed = "".join(f"{name}\\n" for name in volumes)
        inspected = "".join(f"{name}\\t{self.volumes}/{name}/_data\\n" for name in volumes)
        executable(self.bin / "docker", f'''echo "$*" >> '{self.dir}/docker.log'
{"exit 1" if broken else ""}
case "$*" in
  info*) printf '{info}\n' ;;
  *"volume ls"*) printf '{listed}' ;;
  *"volume inspect"*) printf '{inspected}' ;;
  *"ps -aq"*) printf 'c1\\n' ;;
  *inspect*) printf '{"".join(f"{mount}\\n" for mount in mounts)}' ;;
  *) exit 1 ;;
esac''')

    def put(self, rel: str, days: float = OLD_DAYS, size: int = 2 * MB, name: str = "blob.bin") -> Path:
        """Каталог дерева с файлом; days старит файл и сам каталог."""
        folder = self.tree / rel
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x" * size)
        self.age(folder, days)
        return folder

    def age(self, folder: Path, days: float) -> None:
        when = time.time() - days * 86400
        for path in [*folder.rglob("*"), folder]:
            os.utime(path, (when, when))

    def night(self, hours: float, name: str = "%Y-%m-%d_%H%M", size: int = MB) -> Path:
        taken = dt.datetime.now() - dt.timedelta(hours=hours)
        folder = self.put(f"copies/{taken.strftime(name)}", hours / 24, size, "db-app.dump")
        self.seal(folder, hours / 24)
        return folder

    def seal(self, copy: Path, days: float) -> None:
        copy_seal.seal(copy)
        self.age(copy, days)

    def run(self, *args: str, root: bool = True, load: str = "1000", limit: str = "60") -> str:
        env = {**self.door.env, "PATH": f"{self.bin}:{os.environ['PATH']}", "LC_ALL": "C.UTF-8",
               "HOME": str(self.dir)}
        done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--обход", "--нагрузка-до", load, "--предел-с", limit,
                               "--порог-мб", "1", *(["--корень", str(self.tree)] if root else []), *args],
                              capture_output=True, text=True, env=env, timeout=180, cwd=self.dir)
        return (done.stdout + done.stderr).strip()

    def state(self) -> dict:
        return disk_owners.read_json(self.log / disk_owners.STATE, {})

    def report(self) -> dict:
        return self.state().get("report") or {}

    def offers(self) -> list:
        return [row["subject"] for row in self.report().get("offers", [])]

    def why(self, path: Path) -> str:
        return next((row["why"] for row in self.report().get("kept", []) if row["subject"] == str(path)), "")


def owners_of_paths(stand: Stand) -> None:
    owners = disk_owners.Owners(disk_owners.load_rules(), {
        "PRODUCT_DIR": "shop", "PROJECT_DIR": "/var/www/harness", "BACKUP_DIR": "/var/backups/harness",
        "PROTECTED_PATHS": "sample-22/app", "AGENT_USER": "agent", "BACKUP_AGE_PATHS": f"{stand.backups} /srv/backups/last.ok"})
    want = {"/var/lib/postgresql": "база", "/var/lib/containerd": "docker", "/var/lib/docker/overlay2": "docker",
            "/var/backups/harness/x": "копии", "/var/www/harness": "харнес", "/usr": "система", "/var/log": "система",
            "/srv/shop": "продукт", "/srv/shop-old": "продукт", "sample-22/app/db": "продукт", "sample-22/.cache": "кэши", "sample-22/.claude": "журналы сессий", "sample-22/.npm": "программы",
            "/tmp": "временное", str(stand.backups): "копии продукта", "/srv/backups/2026": "копии продукта",
            "/srv/shopping": "не знаю", "sample-22/android": "не знаю", "/var/www/harness-2": "не знаю"}
    got = {path: owners.of(path) for path in want}
    check("хозяева по путям и настройкам", got == want, {p: got[p] for p in want if got[p] != want[p]})


def whole_walk(stand: Stand) -> None:
    old, live = stand.put("srv/old"), stand.put("srv/live", days=3)
    stand.put("srv/shop/data")
    stand.put("usr/lib")
    stand.put("srv/tiny", size=1000)
    before = sorted(str(p) for p in stand.tree.rglob("*"))
    out = stand.run()
    report = stand.report()
    check("опись готова за один заход", "опись готова" in out and "walk" not in stand.state(), out)
    check("посоветовано только старое ничьё", stand.offers() == [str(old)], (stand.offers(), report))
    check("свежее ничьё названо с причиной и без совета", "меняли 3 дн. назад" in stand.why(live), report)
    totals = report.get("totals", {})
    check("продукт и система посчитаны по имени", totals.get("продукт", 0) >= 2048 and totals.get("система", 0) >= 2048, totals)
    check("не видно = занятое df минус измеренное",
          report.get("unseen_kb") == 1000000 - sum(totals.values()), (report.get("unseen_kb"), totals))
    check("обход ничего не удалил и не создал", before == sorted(str(p) for p in stand.tree.rglob("*")))
    check("опись свежая — второй раз не меряет", "опись свежая" in stand.run(), "")


def kept_back(stand: Stand) -> None:
    mounted, served, linked = stand.put("srv/mounted"), stand.put("srv/served"), stand.put("srv/release-1")
    based, secret, opened = stand.put("srv/based"), stand.put("srv/withsecret"), stand.put("srv/opened")
    free = stand.put("srv/free")
    (based / "pg/main").mkdir(parents=True)
    (based / "pg/main/PG_VERSION").write_text("16")
    (secret / "conf/secrets").mkdir(parents=True)
    for folder in (based, secret):
        stand.age(folder, OLD_DAYS)
    (stand.tree / "srv/current").symlink_to(linked)
    (stand.tree / "etc/nginx/nginx.conf").write_text(f"root {served};\nalias {stand.tree}/srv/current/;\n")
    stand.docker(mounts=(f"{mounted}/www",))
    holder = subprocess.Popen(["sleep", "120"], cwd=opened)
    try:
        out = stand.run()
    finally:
        holder.kill()
        holder.wait()
    check("свободное рядом посоветовано — случай не слеп", stand.offers() == [str(free)], (out, stand.report()))
    for name, path, word in (("берёт контейнер", mounted, "контейнер"), ("раздаёт веб-сервер", served, "настройках"),
                             ("раздаёт веб-сервер через ссылку", linked, "настройках"), ("внутри база", based, "база"),
                             ("внутри секреты", secret, "secrets"), ("открыто процессом", opened, "открыто")):
        check(f"БОЛЬНОЙ: {name} — не советуется, причина названа", word in stand.why(path), stand.why(path))


def docker_silent(stand: Stand) -> None:
    old = stand.put("srv/old")
    stand.docker(broken=True)
    stand.run()
    check("БОЛЬНОЙ: docker молчит — советов нет, место и причина названы",
          stand.offers() == [] and stand.why(old) == "docker не ответил"
          and stand.report().get("unproven") == "docker не ответил", stand.report())


def resumed(stand: Stand) -> None:
    """Одно место не укладывается в предел: готовое сохранено, тяжёлое поделено, следующий заход доканчивает."""
    quick = stand.put("srv/a-quick")
    for part in ("one", "two"):
        stand.put(f"srv/heavy/{part}")
    executable(stand.bin / "du", '''for a in "$@"; do last=$a; case "$a" in */heavy) stuck=1 ;; esac; done
if [ -n "$stuck" ]; then
    args=(); for a in "$@"; do case "$a" in */heavy) [ "${args[-1]}" = -- ] || /usr/bin/du "${args[@]}"; exec sleep 60 ;; esac; args+=("$a"); done
fi
exec /usr/bin/du "$@"''')
    first = stand.run(limit="6")
    state = stand.state()
    check("заход оборвался пределом, готовое записано", "продолжу" in first or "report" in state, (first, state))
    for _ in range(4):
        if stand.report():
            break
        stand.run(limit="6")
    heavy = str(stand.tree / "srv/heavy")
    sizes = {row["subject"]: row["kb"] for row in stand.report().get("offers", [])}
    check("следующие заходы доканчивают: тяжёлое посчитано по частям и посоветовано целиком",
          set(sizes) == {str(quick), heavy} and sizes[heavy] >= 4096, stand.state())


def busy_server(stand: Stand) -> None:
    stand.put("srv/old")
    executable(stand.bin / "du", f"touch '{stand.dir}/du-called'; exec /usr/bin/du \"$@\"")
    out = stand.run(load="0")
    check("сервер занят: du не зван, сказано словами", "сервер занят" in out and not (stand.dir / "du-called").exists(), out)


def real_disk_refused(stand: Stand) -> None:
    executable(stand.bin / "du", f"touch '{stand.dir}/du-called'; exit 1")
    out = stand.run(root=False)
    check("БОЛЬНОЙ: конфиги стенда без --корень — настоящий диск не обходится",
          "настоящий диск не обхожу" in out and not (stand.dir / "du-called").exists(), out)


def volumes(stand: Stand) -> None:
    for name in ("old", "pgdata", "fresh", "shop_db"):
        stand.put(f"var/lib/docker/volumes/{name}/_data", days=1 if name == "fresh" else OLD_DAYS,
                  name="PG_VERSION" if name == "pgdata" else "blob.bin")
    nameless = [letter * 64 for letter in "abc"]
    for name in nameless:
        stand.put(f"var/lib/docker/volumes/{name}/_data", days=1 if name[0] == "c" else 20, size=MB)
    stand.docker(volumes=("old", "pgdata", "fresh", "shop_db", *nameless))
    stand.run()
    rows = {row["name"]: row for row in stand.report().get("offers", [])}
    check("посоветованы старые ничьи тома; свежий и том продукта — нет",
          set(rows) == {"том docker old", "том docker pgdata", "безымянные тома docker, 2 шт."}, stand.report())
    check("безымянные остатки прогонов — одной кнопкой, вчерашний не вошёл",
          rows.get("безымянные тома docker, 2 шт.", {}).get("subject", "").split(" rm ")[-1].split() == nameless[:2], rows)
    check("предмет кнопки — точная команда на этой машине",
          rows.get("том docker old", {}).get("subject") == f"docker-volumes:{os.uname().nodename}:docker volume rm old", rows)
    check("о базе внутри тома сказано", "внутри база" in rows.get("том docker pgdata", {}).get("inside", ""), rows)
    check("сами тома не тронуты: docker только спрашивали",
          " rm" not in (stand.dir / "docker.log").read_text(), "")


def copies(stand: Stand) -> None:
    nights = [stand.night(2 + 24 * day) for day in range(9)]
    deploys = [stand.night(hours, "перед-выкатом-deploy-%Y%m%d-%H%M%S") for hours in (3, 30, 60, 90)]
    updates = [stand.night(5 + 24 * day, "обновление-%Y%m%d-%H%M%S") for day in range(6)]
    record = stand.backups / "раскладка/1.не-закончена.json"
    record.parent.mkdir()
    record.write_text(json.dumps({"копия": str(updates[5])}, ensure_ascii=False), encoding="utf-8")
    product = stand.put("srv/dumps", days=0.5, name="app.sql.gz")
    stand.conf(f'BACKUP_DIR="{stand.backups}"\nBACKUP_AGE_PATHS="{product}"\n')
    stand.run()
    rows = [row for row in stand.report().get("offers", []) if "paths" in row]
    check("БОЛЬНОЙ: старые копии — одним советом; семь ночных, две перед выкатом, три перед обновлением и та, которую "
          "ждёт незаконченное обновление, остаются", len(rows) == 1
          and set(rows[0]["paths"]) == {str(p) for p in (*nights[7:], *deploys[2:], *updates[3:5])}, stand.report())
    check("база копируется дважды — замечено", stand.report().get("copied_twice") is True, stand.report())
    check("ни одна копия не удалена", all(path.exists() for path in (*nights, *deploys, *updates)))
    (stand.log / disk_owners.STATE).unlink()
    for path in nights:
        (path / "db-app.dump").write_bytes(b"x")
    stand.run()
    check("БОЛЬНОЙ: целых свежих нет — копии не советуются",
          not [row for row in stand.report().get("offers", []) if "paths" in row], stand.report())


def sessions(stand: Stand) -> None:
    closed = stand.put("tmp/claude-1/proj/closed", days=9)
    live = stand.put("tmp/claude-1/proj/live", days=2)
    stand.run()
    check("закрытая сессия старше 7 дней — совет кнопкой, живая — нет",
          stand.offers() == [str(closed)] and live.exists() and closed.exists(), stand.report())


def door(stand: Stand) -> None:
    old, other = stand.put("srv/old"), stand.put("srv/other", days=3)
    stand.run()
    code, alive, out = stand.door.run(old)
    check("совет описи без «Да» — закрыто", (code, alive) == (1, True), (code, out))
    stand.door.yes(old)
    stand.door.yes(other)
    code, alive, out = stand.door.run(other)
    check("БОЛЬНОЙ: не названное описью дверь не берёт и по «Да»", (code, alive) == (2, True), (code, out))
    # Дерево стенда старилось до просьбы, а ctime у него нынешний: «Да» относится к виденному.
    time.sleep(1.1)
    stand.door.yes(old)
    code, alive, out = stand.door.run(old)
    check("названное описью по «Да» удалено", (code, alive) == (0, False), (code, out))
    report = stand.report()
    disk_owners.write_json(stand.log / disk_owners.STATE, {"report": {**report, "offers": [{"subject": "/usr/lib"}]}})
    check("БОЛЬНОЙ: подложенный в опись системный путь — не совет",
          not disk_owners.offered(stand.log, "/usr/lib", {}), "")


def last_copy(stand: Stand) -> None:
    fresh, old = stand.night(2), stand.night(26)
    time.sleep(1.1)
    stand.door.yes(old)
    seal = (fresh / copy_seal.SEAL).rename(fresh / copy_seal.STARTED)
    code, alive, out = stand.door.run(old)
    check("БОЛЬНОЙ: последнюю целую ночную копию не отдаёт и «Да»", code == 2 and alive and "свежей ночной" in out, (code, out))
    seal.rename(fresh / copy_seal.SEAL)
    code, alive, out = stand.door.run(old)
    check("рядом целая свежая — удалена", (code, alive) == (0, False), (code, out))


def shift_folders(stand: Stand) -> None:
    """Живой каталог с сотнями каталогов смен раскладывается; несохранённая работа внутри снимает совет."""
    work = stand.put("srv/work", days=1, size=10)
    closed, dirty, ahead, saved = (stand.put(f"srv/work/{name}") for name in ("closed", "dirty", "ahead", "saved"))
    stand.put("srv/work/today", days=0)
    origin = stand.dir / "origin.git"
    git = ["git", "-c", "user.name=p", "-c", "user.email=p@p", "-c", "init.defaultBranch=main"]

    def run(*args, at: Path) -> None:
        subprocess.run([*git, "-C", str(at), *args], check=True, capture_output=True, timeout=60)

    subprocess.run([*git, "init", "--bare", str(origin)], check=True, capture_output=True, timeout=60)
    for tree in (dirty, ahead, saved):
        run("init", at=tree)
        run("add", "-A", at=tree)
        run("commit", "-m", "x", at=tree)
        run("remote", "add", "origin", str(origin), at=tree)
    for tree in (dirty, saved):
        run("push", "origin", f"HEAD:{tree.name}", at=tree)
    (dirty / "new.txt").write_text("не закоммичено")
    for tree in (dirty, ahead, saved):
        stand.age(tree, OLD_DAYS)
    os.utime(work, None)
    rules = HERE.parent / "harness/config/tmp-sweep.yaml"
    module = neighbor.модуль("disk-owners")
    disk, loaded = module.Disk(str(stand.tree)), {**disk_owners.load_rules(), "делить_от_гб": 0.001}
    owners = disk_owners.Owners(loaded, {})
    walk = {"places": [str(work)], "sizes": {str(work): [20480, time.time()]}, "split": {}, "queue": [], "drilled": []}
    module.drill(disk, walk, loaded, owners, time.time())
    check("живой каталог заменён своими записями, они встали в очередь",
          {str(closed), str(ahead)} <= set(walk["places"]) and str(work) not in walk["places"]
          and set(walk["queue"]) == set(walk["places"]) and rules.is_file(), walk)
    os.environ.update({key: stand.door.env[key] for key in ("HARNESS_INSTALL_CONF", "HARNESS_CONF", "HARNESS_HOME")})
    evidence = type("Free", (), {"user_of": lambda self, path: ""})()
    judge = module.Judge(disk, loaded, evidence, time.time())
    old = time.time() - OLD_DAYS * 86400
    got = {path.name: judge.reason(str(path), disk_owners.DRAFTS, old, {}) for path in (closed, dirty, ahead, saved)}
    check("БОЛЬНОЙ: незакоммиченное и неотправленное не советуются, сохранённое и пустое — да",
          (got["closed"], got["saved"], got["dirty"], got["ahead"])
          == ("", "", "внутри незакоммиченное", "внутри коммиты, которых нет на удалённом"), got)


def settings_keep_guards(stand: Stand) -> None:
    """Настройки подписывают места и крутят сроки, но защиту не снимают."""
    live, old = stand.put("srv/live", days=3), stand.put("srv/old")
    based = stand.put("srv/shop/data")
    stand.conf(f'PRODUCT_DIR="shop"\nBACKUP_DIR="{stand.backups}"\nDISK_CACHE_DIRS="{live},{old},/srv/shop,/var/lib/postgresql"\n')
    stand.run()
    check("БОЛЬНОЙ: названное кэшем не становится советом удалить", stand.offers() == [], stand.report())
    owners = disk_owners.Owners(disk_owners.load_rules(), {"PRODUCT_DIR": "shop", "DISK_CACHE_DIRS": "/srv/shop,/var/lib/postgresql"})
    check("БОЛЬНОЙ: продукт и база, названные кэшем, остаются продуктом и базой",
          (owners.of("/srv/shop"), owners.of("/var/lib/postgresql")) == ("продукт", "база") and based.exists(), "")
    before = (stand.dir / "harness.conf").read_text(encoding="utf-8")
    env = {**stand.door.env, "PANEL_NO_SUDO": "1"}
    codes = {}
    for key, value in (("DOCKER_SWEEP_VOLUMES", "1"), ("DOCKER_SWEEP_OWN", ".*"), ("DOCKER_SWEEP_PROTECT", "x"),
                       ("DOCKER_KEEP_VERSIONS", "1"), ("DISK_TRIGGER_PCT", "99"), ("DISK_CACHE_DIRS", "/a b;rm")):
        codes[key] = subprocess.run([sys.executable, "-B", str(HERE / "write-key.py"), key, value], env=env,
                                    capture_output=True, text=True, timeout=60).returncode
    check("БОЛЬНОЙ: писатель настроек не пускает ослабить защиту, файл не тронут",
          all(code in (2, 3) for code in codes.values())
          and before == (stand.dir / "harness.conf").read_text(encoding="utf-8"), codes)
    done = subprocess.run([sys.executable, "-B", str(HERE / "write-key.py"), "DISK_TRIGGER_PCT", "70"], env=env,
                          capture_output=True, text=True, timeout=60)
    check("безопасную настройку писатель принимает",
          done.returncode == 0 and "DISK_TRIGGER_PCT=70" in (stand.dir / "harness.conf").read_text(encoding="utf-8"),
          done.stdout + done.stderr)


def mounted_disk(stand: Stand) -> None:
    """rmtree границы дисков не видит: подключённый внутри диск ушёл бы вместе с каталогом."""
    module = neighbor.модуль("protected-delete")
    plain, copy = stand.put("srv/plain"), stand.put("copies/old-copy")
    roots = [(stand.backups, "копии")]
    subjects = module.door_subjects

    def verdicts(points) -> list:
        subjects.mount_points = lambda: points
        return [module.place_refusal(str(plain), plain, [])[0], module.цель(str(copy), roots, True)[0]]

    real = getattr(subjects, "mount_points", None)
    try:
        free = verdicts(["/", "/proc", f"{plain}-2"])
        inner, itself, unread = verdicts([f"{plain}/disk", f"{copy}/disk"]), verdicts([str(plain), str(copy)]), verdicts(None)
    finally:
        subjects.mount_points = real
    check("без подключённого внутри дверь цели берёт", free == [plain, copy], free)
    check("БОЛЬНОЙ: внутри подключён другой диск — ни каталога, ни копии дверь не берёт", inner == [None, None], inner)
    check("БОЛЬНОЙ: сама цель — точка подключения либо список не прочитан", itself + unread == [None] * 4, (itself, unread))


def taken_after_yes(stand: Stand) -> None:
    """«Да» живёт сутки: место, занятое после описи, дверь не отдаёт, хотя содержимое то же."""
    held, silent, opened, free = (stand.put(f"srv/{name}") for name in ("held", "silent", "opened", "free"))
    stand.run()
    time.sleep(1.1)
    for path in (held, silent, opened, free):
        stand.door.yes(path)
    stand.docker(mounts=(str(held),))
    code, alive, out = stand.door.run(held)
    check("БОЛЬНОЙ: после «Да» каталог подключили к контейнеру — не удалён", (code, alive) == (2, True) and "контейнер" in out, (code, out))
    stand.docker(broken=True)
    code, alive, out = stand.door.run(silent)
    check("БОЛЬНОЙ: docker молчит — не удалён", (code, alive) == (2, True), (code, out))
    stand.docker()
    with open(opened / "blob.bin", "rb"):
        code, alive, out = stand.door.run(opened)
    check("БОЛЬНОЙ: файл внутри открыт программой — не удалён", (code, alive) == (2, True) and "открыто" in out, (code, out))
    code, alive, out = stand.door.run(free)
    check("место ничьё — «Да» удаляет", (code, alive) == (0, False), (code, out))


def deep_inside(stand: Stand) -> None:
    deep = "a/b/c/d/e"
    free = stand.put("srv/free")
    sick = {name: stand.put(f"srv/{name}") for name in ("base", "secret", "dump", "nested", "stash", "bare", "open", "backups")}
    for name, file in (("base", "PG_VERSION"), ("secret", ".env"), ("dump", "shop.sql.gz")):
        stand.put(f"srv/{name}/{deep}", name=file, size=10)
    for name in ("nested", "stash"):
        tree = stand.put(f"srv/{name}/{deep}", name="work.txt", size=10)
        git(tree, "init")
        git(tree, "add", "-A")
        git(tree, "commit", "-m", "x")
        git(tree, "update-ref", "refs/remotes/origin/main", "HEAD")
    (stand.tree / f"srv/nested/{deep}/new.txt").write_text("не закоммичено")
    (stand.tree / f"srv/stash/{deep}/work.txt").write_text("отложено")
    git(stand.tree / f"srv/stash/{deep}", "stash")
    git(sick["bare"], "init", "--bare", "store.git")
    for folder in sick.values():
        stand.age(folder, OLD_DAYS)
    with open(sick["open"] / "blob.bin", "rb"):
        out = stand.run()
    check("свободное рядом посоветовано — случай не слеп", str(free) in stand.offers(), (out, stand.report()))
    for name, word in (("base", "PostgreSQL"), ("secret", "секреты"), ("dump", "копия базы"), ("nested", "незакоммиченное"),
                       ("stash", "отложенные"), ("bare", "хранилище git"), ("open", "открыто"), ("backups", "копии")):
        why = stand.why(sick[name])
        check(f"БОЛЬНОЙ: {name} — не советуется, причина названа", str(sick[name]) not in stand.offers() and word in why, why)


def last_of_kind(stand: Stand) -> None:
    """Последняя целая копия любого рода не советуется, сколько бы ей ни было дней."""
    for hours in (3, 27, 51, 75):
        stand.night(hours)
    deploy = stand.night(24 * 60, "перед-выкатом-deploy-%Y%m%d-%H%M%S")
    update = stand.night(24 * 60, "обновление-%Y%m%d-%H%M%S")
    media = stand.put("copies/media-20260101", days=90)
    dumps = [stand.put(f"copies/files-2026010{day}", days=100 - day) for day in (1, 2)]
    stand.put("copies/files-20260103.part", days=50)
    stand.put("copies/files-20260104", days=50, size=1000)
    stand.run()
    offers = stand.offers()
    check("БОЛЬНОЙ: единственные копии перед выкатом, перед обновлением и чужая не советуются",
          not {str(deploy), str(update), str(media)} & set(offers), offers)
    check("БОЛЬНОЙ: из двух чужих советуется старая; недописанная и обрезанная рядом новую не заменяют",
          offers == [str(dumps[0])], offers)


def nights_without_dump(stand: Stand) -> None:
    for day in (9, 10):
        stand.night(24 * day)
    for day in range(8):
        night = stand.night(2 + 24 * day)
        (night / "db-app.dump").rename(night / "files.tar")
        stand.seal(night, day)
    stand.run()
    check("БОЛЬНОЙ: ночи без дампа не заменяют последние, где он есть", stand.report() and stand.offers() == [], stand.report())


def live_session(stand: Stand) -> None:
    folder = stand.put("tmp/claude-1/proj/sid-1", days=9)
    closed = stand.put("tmp/claude-1/proj/sid-2", days=9)
    stand.put("home/lev/.claude/projects/proj", days=0, size=10, name="sid-1.jsonl")
    stand.run()
    check("БОЛЬНОЙ: журнал сессии свежий — её рабочий каталог не советуется, закрытой — советуется",
          stand.offers() == [str(closed)] and stand.why(folder) == "сессия идёт", stand.report())


def volume_contents(stand: Stand) -> None:
    """Владелец решает по содержимому: база ли это и когда в неё писали."""
    database, empty, dump = (letter * 64 for letter in "abc")
    for name, file in ((database, "PG_VERSION"), (empty, "blob.bin"), (dump, "x.sql.gz")):
        stand.put(f"var/lib/docker/volumes/{name}/_data", days=40, name=file)
    stand.put("var/lib/docker/volumes/files/_data/client-ivanov", days=40)
    stand.age(stand.volumes / "files", 40)
    stand.docker(volumes=(database, empty, dump, "files"))
    stand.run()
    rows = {row["name"]: row["inside"] for row in stand.report().get("offers", [])}
    day = time.strftime("%d.%m.%Y", time.localtime(time.time() - 40 * 86400))
    check("БОЛЬНОЙ: безымянный том с базой — своей кнопкой, названы база и день последней записи",
          rows.get(f"безымянный том docker {database[:12]}") == f"внутри база PostgreSQL, писали {day}", rows)
    check("в общей кнопке только тома без баз, и это сказано", rows.get("безымянные тома docker, 1 шт.") ==
          f"баз внутри нет, писали не позже {day}", rows)
    check("БОЛЬНОЙ: том с дампом не советуется", len(rows) == 3, rows)
    check("БОЛЬНОЙ: имени каталога внутри в вести нет", rows and "ivanov" not in json.dumps(rows, ensure_ascii=False), rows)


def volume_replaced(stand: Stand) -> None:
    """«Да» живёт сутки: том, пересозданный под тем же именем после вопроса, — уже другой."""
    spec = importlib.util.spec_from_file_location("guard_bash_disk", HERE / "hooks/guard_bash.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    import delete_consent
    import docker_road
    goal, asked = guard.door_subjects.volume_subject("docker volume rm old"), time.time() - 600
    answer = {}
    guard.слово_вл.судить_кнопкой = lambda *_a, **_k: (True, "«Да» стенда")
    guard.слово_вл.последнее_решение = lambda *_a, **_k: {"nonce": "n"}
    guard.слово_вл.носитель = lambda: type("Carrier", (), {"папка": stand.log})()
    delete_consent.asked_at = lambda *_a: asked
    docker_road.run = lambda args, *_a, **_k: subprocess.CompletedProcess(args, answer["code"], answer["out"], answer["err"])
    os.environ["PATH"] = f"{stand.bin}:{os.environ['PATH']}"

    data = stand.put("volume")

    def opened(code: int, made: float | None, err: str = "") -> bool:
        stamp = f"{dt.datetime.fromtimestamp(made).astimezone().isoformat(timespec='seconds')}\t{data}\n" if made else ""
        answer.update(code=code, out=stamp, err=err)
        return guard._кнопка_на_цель(True, goal)[0] is not None

    check("БОЛЬНОЙ: в том писали после вопроса, хотя дата файлов прежняя, — закрыто", not opened(0, asked - 86400))
    asked = time.time() + 1
    check("том старше вопроса, после него не писали — «Да» открывает", opened(0, asked - 86400))
    real = guard.door_subjects.mount_points
    guard.door_subjects.mount_points = lambda: [f"{data}/disk"]
    check("БОЛЬНОЙ: внутри тома подключён другой диск — закрыто", not opened(0, asked - 86400))
    guard.door_subjects.mount_points = real
    data = stand.dir / "unseen"
    check("БОЛЬНОЙ: содержимое тома не прочитать — закрыто", not opened(0, asked - 86400))
    answer.update(code=0, out="\n", err="")
    check("БОЛЬНОЙ: docker не назвал ни даты, ни места тома — закрыто", guard._кнопка_на_цель(True, goal)[0] is None)
    check("БОЛЬНОЙ: том создан после вопроса — закрыто", not opened(0, asked + 60))
    check("БОЛЬНОЙ: docker не ответил — закрыто", not opened(1, None, "Cannot connect to the Docker daemon"))
    check("тома уже нет — стирать нечего, открыто", opened(1, None, "Error: No such volume: old"))


def without_root(stand: Stand) -> None:
    """Чужой процесс без root не виден: «никто не держит» было бы неправдой."""
    old, spare = stand.put("srv/old"), [stand.night(2 + 24 * day) for day in range(9)][7:]
    stand.run()
    check("root есть — место советуется", str(old) in stand.offers(), stand.report())
    time.sleep(1.1)
    stand.door.yes(old)
    stand.sudo(given=False)
    code, alive, out = stand.door.run(old)
    check("БОЛЬНОЙ: чужие процессы не видны — «Да» не удаляет, причина названа", (code, alive) == (2, True) and "root" in out, (code, out))
    (stand.log / disk_owners.STATE).unlink()
    stand.run()
    check("БОЛЬНОЙ: без root место не советуется, причина названа", str(old) not in stand.offers() and "root" in stand.why(old), stand.report())
    real = disk_owners.shutil.which, disk_owners.DOCKER_HOME
    disk_owners.shutil.which, disk_owners.DOCKER_HOME = (lambda _name: None), str(stand.dir)
    try:
        disk_owners.container_mounts()
        unseen = ""
    except disk_owners.Unproven as err:
        unseen = str(err)
    finally:
        disk_owners.shutil.which, disk_owners.DOCKER_HOME = real
    check("БОЛЬНОЙ: команды docker не найти, а его хранилище есть — не «контейнеров нет»", "docker" in unseen, unseen)
    check("старые копии и без root советуются",[row["paths"] for row in stand.report().get("offers", []) if "paths" in row]
          == [sorted(map(str, spare))], stand.report())


def changed_after_survey(stand: Stand) -> None:
    names = ("same", "repo", "link", "service", "dropped", "written", "free")
    places = {name: stand.put(f"srv/{name}") for name in names}
    named = stand.put("srv/site/data")
    stand.age(named.parent, OLD_DAYS)
    stand.run()
    report, survey = neighbor.модуль("disk-report"), stand.report()
    pair = {**survey, "offers": [row for row in survey["offers"] if row["name"].endswith(("/written", "/free"))]}
    before = len(report.fresh_offers(pair, time.time()))
    (places["written"] / "note.txt").write_text("новое")
    stand.age(places["written"], OLD_DAYS)
    shown = [row["subject"] for row in report.fresh_offers(pair, time.time())]
    check("БОЛЬНОЙ: записанное между описью и вестью владельцу не предлагается",
          before == 2 and shown == [str(places["free"])], (before, shown))
    time.sleep(1.1)
    for path in (*places.values(), named):
        stand.door.yes(path)
    time.sleep(1.1)
    blob = places["same"] / "blob.bin"
    old = blob.stat()
    blob.write_bytes(b"y" * old.st_size)
    os.utime(blob, ns=(old.st_atime_ns, old.st_mtime_ns))
    git(places["repo"], "init")
    (places["link"] / "out").symlink_to("/etc")
    for name in ("same", "repo", "link"):
        if name != "link":      # utime по ссылке ушёл бы в /etc
            stand.age(places[name], OLD_DAYS)
        code, alive, out = stand.door.run(places[name])
        check(f"перемена после вопроса ({name}) при прежних датах — не удалено", (code, alive) == (2, True) and "изменён" in out, (code, out))
    (stand.dir / "services").write_text(f"ExecStart={places['service']}/run\n")
    code, alive, out = stand.door.run(places["service"])
    check("БОЛЬНОЙ: после «Да» место назвала служба — не удалено", (code, alive) == (2, True) and "настройках" in out, (code, out))
    (stand.dir / "services").write_text("")
    rows = [row for row in survey["offers"] if row["subject"] not in (str(places["dropped"]), str(named.parent))]
    disk_owners.write_json(stand.log / disk_owners.OFFERS, {"rows": [{"subject": str(p)} for p in (places["dropped"], named)]})
    disk_owners.write_json(stand.log / disk_owners.STATE, {"report": {**survey, "offers": rows}})
    code, alive, out = stand.door.run(places["dropped"])
    check("БОЛЬНОЙ: новая опись место сняла — дверь не удаляет и не советует rm", (code, alive) == (2, True) and "rm полным" not in out, (code, out))
    stand.docker(mounts=(str(named),))
    code, alive, out = stand.door.run(named)
    check("БОЛЬНОЙ: снятые описью данные по имени берёт контейнер — не удалены", (code, alive) == (2, True) and "контейнер" in out, (code, out))
    stand.docker()
    code, alive, out = stand.door.run(places["free"])
    check("неизменное рядом удалено — случай не слеп", (code, alive) == (0, False), (code, out))


def one_filesystem(stand: Stand) -> None:
    """Подключённое уже во время стирания: список подключений прочитан раньше, чужой диск узнаётся по самому каталогу."""
    module = neighbor.модуль("protected-delete")
    tree, outside = stand.put("srv/tree/disk").parent, stand.put("srv/outside")
    (tree / "out").symlink_to(outside)
    inner = (tree / "disk").stat().st_ino
    real = getattr(module, "mount_of", None)
    module.mount_of = lambda folder: "чужой" if os.fstat(folder).st_ino == inner else "свой"
    try:
        module.remove(tree)
        failed = ""
    except OSError as err:
        failed = str(err)
    check("БОЛЬНОЙ: каталог на другом подключении не стёрт, стирание остановлено",
          "подключ" in failed and (tree / "disk/blob.bin").exists(), failed)
    if real:
        module.mount_of = real
        module.remove(tree)
    check("без чужого подключения дерево стёрто, цель ссылки цела", not tree.exists() and (outside / "blob.bin").exists(), real)


def interrupted(stand: Stand) -> None:
    """Обрыв на середине: след называет обрыв, остаток прежнее «Да» не стирает, повтор списка о нём говорит."""
    module = neighbor.модуль("protected-delete")
    first, second = stand.put("copies/one"), stand.put("copies/two")
    spent, said = [str(first), str(second)], []
    order = module.Order("список " + "0" * 64, {path: path for path in spent}, [(stand.backups, "копии")], {}, stand.log)
    module.слово_вл.судить_кнопкой = lambda *_a: (True, "«Да» стенда")
    module.Order.refusal = lambda *_a, **_k: ""
    module.Order.say = lambda _self, text: said.append(text)
    module.delete_consent.changed_since_asked = lambda *_a: ""
    module.delete_list.drift = lambda *_a: ""

    def fail(_path) -> None:
        raise OSError("диск отвалился")

    real, module.remove = module.remove, fail
    code = module.remove_order(order, spent, lambda _path: "")
    rows = [json.loads(row) for row in (stand.log / module.слово_вл.ЖУРНАЛ_УДАЛЕНИЙ).read_text(encoding="utf-8").splitlines()]
    check("БОЛЬНОЙ: обрыв записан в след, второй путь не тронут", code == 1 and "сорвал" in rows[-1].get("итог", "")
          and {row["файл"] for row in rows} == {str(first)} and second.exists(), rows)
    module.remove = real
    module.approved = lambda _goal: ([str(second)], time.time())
    said.clear()
    module.delete_order(order, dry=False, ask=False)
    check("БОЛЬНОЙ: повтор стирает только нетронутое и называет остаток", first.exists() and not second.exists()
          and any(str(first) in text for text in said), said)


def whole_stay(stand: Stand) -> None:
    """Заменяет старую только целая по печати: обрезанную копию без печати от целой не отличить."""
    kinds = {"%Y-%m-%d_%H%M": 7, "перед-выкатом-deploy-%Y%m%d-%H%M%S": 2, "обновление-%Y%m%d-%H%M%S": 3}
    left = {}
    copies = {name: [stand.night(24 * day - 20, name) for day in range(1, keep + 5)] for name, keep in kinds.items()}
    for name, keep in kinds.items():
        for copy in copies[name][1:keep]:
            (copy / copy_seal.SEAL).unlink()
    stand.run()
    lists = [path for row in stand.report().get("offers", []) for path in row.get("paths", ())]
    for name in kinds:
        left[name] = sum(copy_seal.is_whole(copy) and str(copy) not in lists for copy in copies[name])
    check("БОЛЬНОЙ: старая не советуется, пока новее неё нет обещанного числа целых по печати, в каждом роде",
          all(left[name] >= min(keep, 5) for name, keep in kinds.items()), (left, lists))
    module = neighbor.модуль("disk-owners")
    old = [stand.night(24 * day, "перед-выкатом-x-%Y%m%d-%H%M%S") for day in (40, 41, 42)]
    verdicts = [getattr(module, "still_extra", lambda _paths: None)([str(old[2])])]
    for copy in (old[0], *copies["перед-выкатом-deploy-%Y%m%d-%H%M%S"]):
        (copy / "db-app.dump").write_bytes(b"x")
    verdicts.append(getattr(module, "still_extra", lambda _paths: None)([str(old[2])]))
    check("БОЛЬНОЙ: новейшие испортились после «Да» — старая уже не лишняя", verdicts == [True, False], verdicts)
    fresh = stand.put("copies/media-20260102", days=50)
    stand.put("copies/media-20260101", days=90)
    (fresh / copy_seal.STARTED).touch()
    stand.age(fresh, 50)
    (stand.log / disk_owners.STATE).unlink()
    stand.run()
    check("БОЛЬНОЙ: начатая и брошенная копия не заменяет последнюю своего рода",
          stand.report() and str(stand.backups / "media-20260101") not in stand.offers(), stand.offers())


def quiet_reader(stand: Stand) -> None:
    """Опись только читает и видит службы, которые поднимутся по расписанию."""
    tree = stand.put("srv/repo", name="work.txt", size=2 * MB)
    git(tree, "init")
    git(tree, "add", "-A")
    git(tree, "commit", "-m", "x")
    git(tree, "update-ref", "refs/remotes/origin/main", "HEAD")
    nightly, extra = stand.put("srv/nightly"), stand.put("srv/extra")
    for rel, place in (("etc/cron.daily/job", nightly), ("etc/systemd/system/app.service.d/override.conf", extra)):
        (stand.tree / rel).parent.mkdir(parents=True)
        (stand.tree / rel).write_text(f"run {place}/go\n")
    stand.age(tree, OLD_DAYS)
    before = (tree / ".git/index").stat()
    stand.run()
    after = (tree / ".git/index").stat()
    check("БОЛЬНОЙ: опись не переписывает индекс чужого git", (before.st_ino, before.st_ctime_ns) == (after.st_ino, after.st_ctime_ns)
          and str(tree) in stand.offers(), stand.report())
    for name, place in (("ночное задание", nightly), ("дополнение службы", extra)):
        check(f"БОЛЬНОЙ: {name} называет место — не советуется", "настройках" in stand.why(place), stand.report())


def docker_keeps_images(stand: Stand) -> None:
    """Место образов называет сам docker: оно подписано и не советуется, где бы ни лежало."""
    root, box = stand.put("srv/images/overlay2").parent, stand.put("srv/box/ctrd").parent
    plain = stand.put("srv/old")
    for folder in (root, box):
        stand.age(folder, OLD_DAYS)
    stand.docker(info=f"{root}\\t[[\"driver-type\",\"io.containerd.snapshotter.v1\"]]")
    executable(stand.bin / "containerd", f"echo \"root = '{box}/ctrd'\"")
    stand.run()
    check("БОЛЬНОЙ: хранилища docker и containerd не советуются, даже внутри ничьего каталога; ничьё рядом — советуется",
          stand.offers() == [str(plain)], (stand.offers(), stand.report()))
    check("хранилище docker подписано хозяином", stand.report().get("totals", {}).get("docker", 0) >= 2048, stand.report())
    (stand.log / disk_owners.STATE).unlink()
    stand.docker(info="")
    stand.run()
    check("БОЛЬНОЙ: docker не назвал своё место — советов нет вовсе", stand.report() and not stand.offers(), stand.offers())
    report = neighbor.модуль("disk-report")
    places = {row[0]: row for row in report.load_classes({"CONTAINERD_ROOT": "/big/ctrd", "DOCKER_ROOT": "/big/docker"})}
    check("опись: образы containerd и тома docker — по названным местам, своими строками",
          places.get("/big/ctrd", [""] * 2)[1] == "образы docker (containerd)" and "/big/docker/volumes" in places
          and "/var/lib/docker" not in places, sorted(places))


def project_places(stand: Stand) -> None:
    """Копия называет свои каталоги в слое: опись их подписывает, а удаления это не открывает."""
    work, deep, plain = stand.put("srv/work"), stand.put("srv/box/keep"), stand.put("srv/old")
    sly = stand.put("srv/sly")
    stand.age(deep.parent, OLD_DAYS)
    layer = stand.dir / "layer"
    layer.mkdir()
    (layer / "tmp-sweep.local.yaml").write_text("свои_места:\n" + "".join(
        f"  - {{путь: {place}, чьё: {whose}}}\n" for place, whose in
        (("/srv/work", "рабочие копии"), ("/srv/box/keep", "эталоны"), ("/srv/sly", "не знаю"))), encoding="utf-8")
    stand.run()
    check("условие: без слоя все четыре ничьи и советуются", len(stand.offers()) == 4, stand.offers())
    (stand.log / disk_owners.STATE).unlink()
    stand.door.env["HARNESS_COPY_LAYER_DIR"] = str(layer)
    stand.run()
    totals = stand.report().get("totals", {})
    check("БОЛЬНОЙ: названное копией и каталог вокруг него не советуются, слово «не знаю» двери не открывает",
          stand.offers() == [str(plain)], (stand.offers(), work, deep, sly))
    check("место проекта подписано словами копии", totals.get("проект: рабочие копии", 0) >= 2048, totals)
    check("вложенное место проекта названо с размером",
          any("проект: эталоны" in row["name"] and row["kb"] >= 2048 for row in stand.report().get("hints", [])),
          stand.report().get("hints"))


def one_number(stand: Stand) -> None:
    """Сколько копий останется, кнопка обещает тем же числом, что держит уборка, а сама берёт с запасом."""
    nights = [stand.night(2 + 24 * day) for day in range(12)]

    def listed(days: str) -> tuple:
        (stand.log / disk_owners.STATE).unlink(missing_ok=True)
        stand.conf(f'BACKUP_DIR="{stand.backups}"\n{days}')
        stand.run()
        rows = [row for row in stand.report().get("offers", []) if "paths" in row]
        return (sorted(rows[0]["paths"]), rows[0]["fact"]) if rows else ([], "")
    _kept, silent = disk_owners.copies_kept(disk_owners.load_rules(), {})
    check("БОЛЬНОЙ: ключа BACKUP_UPDATE_KEEP нет — обещано 2, столько оставит уборка", silent["перед обновлением"] == 2, silent)
    for days, left, said in (("BACKUP_KEEP_DAYS=9\n", 9, 9), ("BACKUP_KEEP_DAYS=3\n", 7, 3), ("BACKUP_KEEP_DAYS=x\n", 7, 7)):
        paths, fact = listed(days)
        check(f"{days.strip()}: кнопка не трогает {left} новейших и обещает {said}",
              paths == sorted(map(str, nights[left:])) and fact.endswith(f"ночные {said}"), (len(paths), fact))


def built_go(stand: Stand) -> None:
    """Собранное Go — по метке сборки, а не по любому ELF."""
    folder = stand.dir / "drafts"
    folder.mkdir()
    mark, big = b"\x7fELF" + b"\0" * 60 + b"Go\0\0", b"x" * MB
    for name, body in (("server", mark + big), ("ruff", b"\x7fELF" + b"\0" * 64 + big), ("small", mark),
                       ("late", b"\x7fELF" + b"\0" * 5000 + b"Go\0\0" + big), ("notes", b"Go\0\0" + big)):
        (folder / name).write_bytes(body)
    (folder / "link").symlink_to(folder / "server")
    done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--собранное-go", str(folder)], capture_output=True,
                          text=True, env=stand.door.env, timeout=60)
    check("назван только ELF от 1 МБ с меткой Go в первых 4 КБ", done.stdout.splitlines() == [f"{folder}/server\t1"],
          done.stdout + done.stderr)


def claimed_everywhere(stand: Stand) -> None:
    """Названное копией закрыто, как бы оно ни было названо: ссылкой, корнем, среди копий и томов."""
    layer = stand.dir / "layer"
    layer.mkdir()
    stand.door.env["HARNESS_COPY_LAYER_DIR"] = str(layer)

    def survey(*places: str) -> list:
        (layer / "tmp-sweep.local.yaml").write_text("свои_места:\n" + "".join(
            f"  - {{путь: {place}, чьё: наше}}\n" for place in places), encoding="utf-8")
        (stand.log / disk_owners.STATE).unlink(missing_ok=True)
        stand.run()
        return stand.report().get("offers", [])

    real, plain = stand.put("srv/real"), stand.put("srv/old")
    (stand.tree / "srv/link").symlink_to(real)
    nights = [stand.night(2 + 24 * day) for day in range(12)]
    stand.put("var/lib/docker/volumes/keep/_data", name="a.txt")
    stand.docker(volumes=("keep",))
    volume, oldest = "volume:keep", str(nights[-1])
    before = survey("/srv/none")
    check("условие: том и старые копии советуются", any("keep" in row["name"] for row in before)
          and any(oldest in row.get("paths", ()) for row in before), (before, volume))
    offers = survey("/srv/link", f"/copies/{nights[-1].name}", "/var/lib/docker/volumes/keep/_data")
    subjects = [row["subject"] for row in offers]
    check("БОЛЬНОЙ: место названо ссылкой — цель ссылки не советуется", str(real) not in subjects and str(plain) in subjects, subjects)
    check("БОЛЬНОЙ: копия названа своей — в список старых не входит, остальные входят",
          [oldest in row["paths"] for row in offers if "paths" in row] == [False], offers)
    check("БОЛЬНОЙ: том назван своим — не советуется", not any("keep" in row["name"] for row in offers), offers)
    check("БОЛЬНОЙ: своим назван корень диска — не советуется ничего", stand.report() and survey("/") == [], stand.offers())
    check("корень диска вторым разом целиком не меряется", stand.report().get("missed") == 0 and not any(
        row["kb"] > sum(stand.report()["totals"].values()) for row in stand.report()["hints"]), stand.report())


def stores_behind_links(stand: Stand) -> None:
    """Хранилище docker бывает ссылкой на другой диск, а containerd может не ответить, где его корень."""
    real, plain = stand.put("srv/big"), stand.put("srv/old")
    (stand.tree / "srv/ctrd").symlink_to(real)
    snapshots = f"{stand.volumes.parent}\\t[[\"driver-type\",\"io.containerd.snapshotter.v1\"]]"
    stand.docker(info=snapshots)
    executable(stand.bin / "containerd", f"echo \"root = '{stand.tree}/srv/ctrd'\"")
    stand.run()
    check("БОЛЬНОЙ: цель ссылки хранилища не советуется", stand.offers() == [str(plain)], stand.offers())
    (stand.log / disk_owners.STATE).unlink()
    executable(stand.bin / "containerd", "exit 1")
    stand.run()
    check("БОЛЬНОЙ: containerd молчит — места образов не знаем, советов нет", stand.report() and not stand.offers(), stand.offers())


def busy_go(stand: Stand) -> None:
    """Запущенное и названное службой Go не предлагается, нечитаемое не роняет список."""
    folder = stand.dir / "drafts"
    body = b"\x7fELF" + b"\0" * 60 + b"Go\0\0" + b"x" * MB
    for name in ("free", "served", "app/bin/inner", "opened", "closed"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(body)
    (folder / "closed").chmod(0)
    (stand.dir / "services").write_text(f"ExecStart={folder}/served --port 1\nWorkingDirectory={folder}/app\n")
    (stand.tree / "etc/systemd/system").mkdir(parents=True)

    def listed() -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(SCRIPT), "--собранное-go", str(folder)], capture_output=True,
                              text=True, env=stand.door.env, timeout=60)
    with open(folder / "opened", "rb"):
        done = listed()
    check("БОЛЬНОЙ: открытое программой и стоящее в службе не предлагается, свободное — предлагается",
          done.stdout.splitlines() == [f"{folder}/free\t1"], done.stdout + done.stderr)
    stand.docker(broken=True)
    done = listed()
    check("БОЛЬНОЙ: docker молчит — не предлагается ничего, причина названа", not done.stdout and "docker" in done.stderr
          and done.returncode == 1, done.stdout + done.stderr)


CASES = {"O1": owners_of_paths, "O2": whole_walk, "O3": kept_back, "O4": docker_silent, "O5": resumed, "O6": busy_server,
         "O8": real_disk_refused, "O9": volumes, "O10": copies, "O11": sessions, "O12": door, "O13": last_copy, "O14": settings_keep_guards,
         "O15": shift_folders, "O16": mounted_disk, "O17": taken_after_yes, "O18": deep_inside, "O19": last_of_kind,
         "O20": live_session, "O21": volume_contents, "O22": volume_replaced, "O23": nights_without_dump, "O24": without_root,
         "O25": changed_after_survey, "O26": one_filesystem, "O27": interrupted, "O28": whole_stay, "O29": quiet_reader,
         "O30": docker_keeps_images, "O31": project_places, "O32": one_number, "O33": built_go,
         "O34": claimed_everywhere, "O35": stores_behind_links, "O36": busy_go}
# Дверь судит хозяина по настоящему пути, а во временном каталоге всё «временное»: их стенд — дома.
AT_HOME = {"O12", "O17", "O24", "O25"}


def main() -> int:
    wanted = sys.argv[sys.argv.index("--случай") + 1].split(",") if "--случай" in sys.argv else list(CASES)
    if not set(wanted) <= set(CASES):
        print(f"ОПИСЬ ДИСКА: случая {wanted} нет")
        return 2
    bad = 0
    for label in wanted:
        print(f"{label} {CASES[label].__name__}")
        before = len(FAILED)
        home = str(Path.home()) if label in AT_HOME else None
        with tempfile.TemporaryDirectory(prefix="disk-owners-proba-", dir=home) as yard:
            try:
                CASES[label](Stand(Path(os.path.realpath(yard))))
            except Exception as error:      # поломка пробы или механизма — красный случай, не трасса
                check(f"{label} дошёл до суда", False, f"{type(error).__name__}: {error}")
        bad += len(FAILED) > before
    print(f"ОПИСЬ ДИСКА: случаев {len(wanted)}, неудач {bad}")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main())
