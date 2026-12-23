#!/usr/bin/env python3
"""Проба уборки /var/tmp (scripts/persistent-tmp-sweep.py): удаляется только объявленное харнесом.

Механизм УДАЛЯЕТ (И-1): каждая защита — свой случай. Настоящий /var/tmp не участвует: ход идёт
по корню стенда `/tmp/proba-var-tmp-*/корень`, docker — заглушка в PATH, демон — со стендом
test_disk_report.py. «Старое» — это `now` на неделю вперёд: ctime подделать нельзя.

Прогон: python3 scripts/test_persistent_tmp_sweep.py [ИМЯ ...]
Итог: «УБОРКА VAR-TMP: случаев N, неудач M», код 0/1.
"""
import contextlib
import importlib.util
import io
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
TREE = HERE.parent
MECHANISM = HERE / "persistent-tmp-sweep.py"
REGISTRY = TREE / "harness/config/retention.yaml"
DEMON = TREE / "harness/demons/disk-cleanup.sh"
WEEK = 7 * 86400
PROBE_DIR = ".gates-snapshot-probe.a1LdxI"
COPY_DIR = "0a1b2c3d-4242-1797764560"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class Stand:
    def __init__(self, base):
        self.base = base
        self.root = base / "корень"
        (self.root / "door-checks").mkdir(parents=True)
        self.journal = base / "журнал.jsonl"
        self.sweeper = load("persistent_tmp_sweep_under_probe", MECHANISM)
        self.out = ""

    def make(self, name, files=("файл",)) -> Path:
        path = self.root / name
        path.mkdir(parents=True)
        for item in files:
            (path / item).parent.mkdir(parents=True, exist_ok=True)
            (path / item).write_bytes(b"x" * 4096)
        return path

    def holders(self, extra_paths=()):
        ts = self.sweeper.ts
        found = ts.collect_holders()
        return ts.Holders({tuple(i) for i in found["inodes"]}, [*found["paths"], *extra_paths], [])

    def sweep(self, **over):
        keys = {"protected": [], "get_holders": self.holders, "journal": str(self.journal),
                "now": time.time() + WEEK, "dry_run": False, **over}
        if "rules" not in keys:
            keys["rules"] = self.sweeper.load_rules(str(REGISTRY))
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            report = self.sweeper.sweep(str(self.root), "ночь", **keys)
        self.out = text.getvalue()
        return report

    def actions(self, name) -> list:
        lines = self.journal.read_text(encoding="utf-8").splitlines() if self.journal.exists() else []
        return [r["действие"] for r in map(json.loads, lines) if r["путь"].endswith("/" + name)]


def case_declared_removed(s, check):
    doomed = [s.make(PROBE_DIR), s.make("gates-bounds-snap-6i3o6_ja"), s.make(f"door-checks/{COPY_DIR}", ("m.sql",)),
              s.make(f"door-checks/{COPY_DIR}.results"), s.root / "door-checks" / f"{COPY_DIR}.tar"]
    doomed[-1].write_bytes(b"x")
    report = s.sweep()
    check("объявленное старше срока удалено: 5 записей", not any(p.exists() for p in doomed)
          and report.deleted == 5, s.out)
    check("каталог копий door-checks остался", (s.root / "door-checks").is_dir())
    check("каждое удаление в журнале", s.actions(COPY_DIR)[-1:] == ["удалено"], s.actions(COPY_DIR))


def case_young(s, check):
    path = s.make(PROBE_DIR)
    s.sweep(now=time.time() + 23 * 3600)
    check("23 ч при сроке 24 ч — цел", path.exists(), s.out)


def case_symlink(s, check):
    data = s.base / "данные"
    data.mkdir()
    (data / "база").write_text("x")
    link = s.root / PROBE_DIR
    link.symlink_to(data)
    s.sweep()
    check("ссылка с объявленным именем не тронута, цель цела", link.is_symlink() and (data / "база").exists(), s.out)
    check("отказ назван: ссылка", any("ссылка" in a for a in s.actions(PROBE_DIR)), s.actions(PROBE_DIR))


def case_symlinked_parent(s, check):
    data = s.base / "данные"
    (data / COPY_DIR).mkdir(parents=True)
    (s.root / "door-checks").rmdir()
    (s.root / "door-checks").symlink_to(data)
    s.sweep()
    check("door-checks — ссылка: внутрь не идём", (data / COPY_DIR).exists(), s.out)


def case_foreign_owner(s, check):
    path = s.make(PROBE_DIR, ("чужой", "свой"))

    def lstat(name, *, dir_fd=None):
        st = os.lstat(name, dir_fd=dir_fd)
        if os.path.basename(name) != "чужой":
            return st
        fields = list(st)
        fields[4] = 0       # st_uid: файл root без root не создать
        return os.stat_result(fields)
    s.sweep(lstat=lstat)
    check("файл чужого хозяина внутри — каталог цел", path.exists(), s.out)
    check("отказ назван: чужой хозяин", s.actions(PROBE_DIR) == ["отказ: чужой хозяин"], s.actions(PROBE_DIR))


def case_live_process(s, check):
    path = s.make(PROBE_DIR)
    holder = subprocess.Popen(["sleep", "60"], cwd=path)
    try:
        s.sweep()
        check("каталог живого процесса цел", path.exists() and s.actions(PROBE_DIR) == ["отказ: держит процесс"],
              (s.out, s.actions(PROBE_DIR)))
    finally:
        holder.kill()
        holder.wait()
    s.sweep()
    check("процесс умер — удалён: отказ был из-за него", not path.exists(), s.out)


def case_container(s, check):
    path = s.make(f"door-checks/{COPY_DIR}")
    s.sweep(get_holders=lambda: s.holders([str(path)]))
    check("каталог, подключённый в контейнер, цел", path.exists(), s.out)
    s.sweep(get_holders=lambda: s.holders([str(path.parent)]))
    check("каталог над ним подключён в контейнер — цел", path.exists(), s.out)
    s.sweep(get_holders=lambda: s.sweeper.ts.NoRight("docker не ответил"))
    check("держатели неизвестны — не удалено ничего, причина названа",
          path.exists() and "docker не ответил" in s.out, s.out)
    stub = s.base / "bin"
    stub.mkdir()
    before = os.environ["PATH"]
    for body, want in (("exit 1", None), ('[ "$1" = ps ] && echo id1 || echo /var/tmp/x', ["/var/tmp/x"])):
        (stub / "docker").write_text(f"#!/bin/bash\n{body}\n")
        (stub / "docker").chmod(0o755)
        os.environ["PATH"] = f"{stub}:{before}"
        try:
            got = s.sweeper.container_binds()
        finally:
            os.environ["PATH"] = before
        check(f"подключённые каталоги при docker «{body[:8]}» → {want}", got == want, got)


def case_data_inside(s, check):
    made = {item: s.make(f"gates-bounds-snap-0000000{i}", (item,)) for i, item in enumerate(
        ("base/PG_VERSION", "app.sqlite3", "ночь.dump", "db.sql.gz", "x/.env", "id_ed25519", "server.key"))}
    s.sweep()
    gone = [item for item, path in made.items() if not path.exists()]
    check("каталог с базой, копией или ключом цел", not gone, gone)


def case_lookalike(s, check):
    # «otchet» — 6 знаков, случайный хвост mkdtemp — ровно 8.
    top = (PROBE_DIR + ".bak", "x" + PROBE_DIR, ".gates-snapshot-probe.важное", "gates-bounds-snap-otchet",
           "gates-bounds-snap-6i3o6_ja-dannye", "harness-drafts", "proba-c11a2-", "backup-20261201")
    paths = [s.make(name) for name in (*top, f"door-checks/{COPY_DIR}-kopiya", "door-checks/0a1b2c3d")]
    report = s.sweep()
    check("имя, лишь похожее на маску, цело", all(p.exists() for p in paths) and report.deleted == 0,
          [str(p) for p in paths if not p.exists()])
    check(f"не объявленное сосчитано: {len(top)}", f"не объявлено харнесом {len(top)} " in s.out, s.out)


def case_config_place(s, check):
    held = s.make(PROBE_DIR)
    (held / "копии").mkdir()
    link = s.base / "ссылка-на-копии"
    link.symlink_to(held / "копии")
    places = s.sweeper.protected_paths({"BACKUP_DIR": str(link), "DEPLOY_CHECK_WORK_ROOT": str(s.root)}, str(s.root))
    s.sweep(protected=places)
    check("каталог, внутри которого BACKUP_DIR (и через ссылку), цел",
          held.exists() and places == [str(held / "копии")], (places, s.out))


def case_dry(s, check):
    path = s.make(PROBE_DIR)
    s.sweep(dry_run=True)
    check("сухой ход: цел, журнала нет, имя названо", path.exists() and not s.journal.exists()
          and re.search(rf"убрал бы\t.*{re.escape(PROBE_DIR)}", s.out) is not None, s.out)


def case_root(s, check):
    path = s.make(PROBE_DIR)
    s.sweep(geteuid=lambda: 0)
    check("под root — отказ", path.exists() and "root" in s.out, s.out)


def case_creators(s, check):
    """Имя, которое ставит САМ создатель, подходит под его маску; создателя без строки нет."""
    import yaml
    masks = [r.mask for r in s.sweeper.load_rules(str(REGISTRY)) if not r.sub]
    for prefix in ("gates-bounds-snap-", "proba-c11a2-", "уборка-стенд-дом-"):
        made = [Path(tempfile.mkdtemp(prefix=prefix, dir=s.root)).name for _ in range(20)]
        check(f"mkdtemp «{prefix}» — под маской", all(any(m.fullmatch(n) for m in masks) for n in made), made[:3])
    made = subprocess.run(["mktemp", "-u", ".gates-snapshot-probe.XXXXXX"], capture_output=True, text=True).stdout.strip()
    check("mktemp снимков ворот — под маской", any(m.fullmatch(made) for m in masks), made)
    rows = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))["создатели"]
    declared = {row["создатель"].split(":")[0] for row in rows if row["уборщик"] == s.sweeper.CLEANER}
    creates = re.compile(r"(mkdtemp|mktemp|TemporaryDirectory)\b.*(/var/tmp|OUTSIDE_TMP)|:-/var/tmp/")
    found = set()
    for path in [*HERE.rglob("*.py"), *HERE.rglob("*.sh"), *(TREE / "harness/demons").glob("*.sh")]:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if path != Path(__file__).resolve() and any(
                creates.search(line) and not line.lstrip().startswith("#") for line in lines):
            found.add(str(path.relative_to(TREE)))
    check("создатели в /var/tmp из кода = строки реестра", len(found) >= 4 and found == declared, (found, declared))


def run_python(*args):
    return subprocess.run([sys.executable, "-B", *map(str, args)], capture_output=True, text=True, timeout=60)


def case_cli(s, check):
    bare = run_python(MECHANISM, "--ночь", "--реестр", REGISTRY)
    check("без --разрешено и без --dry-run — код 2", bare.returncode == 2 and "--разрешено" in bare.stdout, bare)
    missing = run_python(MECHANISM, "--ночь", "--разрешено", "--реестр", s.base / "нет.yaml")
    check("реестра нет — не убирается ничего, код 0", missing.returncode == 0 and "пропущен" in missing.stdout, missing)
    bad = s.base / "плохой.yaml"
    gate = run_python(HERE / "check-retention.py", "--создатели", "--данные", REGISTRY)
    check("гейт реестра: живой раздел цел", gate.returncode == 0, gate)
    bad.write_text('создатели:\n  - {имя: x, создатель: "вне харнеса: я", где: /var/tmp, маска: "a.*", вид: стенд, '
                   'уборщик: "вне харнеса: я", хранить: "-"}\n', encoding="utf-8")
    gate = run_python(HERE / "check-retention.py", "--создатели", "--данные", bad)
    check("гейт реестра: маска «a.*» и нет срока — красный, оба названы",
          gate.returncode == 1 and "срок_ч" in gate.stdout and "любые символы" in gate.stdout, gate)


def case_daemon(s, check):
    """Шаг 10а: без ключа включён, ключ 0 выключает, --dry-run демона не даёт права удалять."""
    if "VAR_TMP_SWEEP_SCRIPT" not in DEMON.read_text(encoding="utf-8"):
        check("демон читает дверь VAR_TMP_SWEEP_SCRIPT (иначе не запускаю: пошёл бы настоящий)", False)
        return
    disk = load("test_disk_report_for_var_tmp", HERE / "test_disk_report.py")
    seen = {}
    for label, conf, args in (("нет ключа", "", ()), ("ключ 0", "VAR_TMP_SWEEP_ENABLED=0\n", ()),
                              ("сухой", "", ("--dry-run",))):
        stand = disk.make_stand()
        try:
            door, log = stand / "var-tmp-stub.py", stand / "var-calls"
            door.write_text(f"import sys\nopen({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n")
            disk.set_conf(stand, disk.REPEAT_H, conf + "DOCKER_SWEEP_ENABLED=0\n")
            subprocess.run(["bash", str(DEMON), *args], cwd=stand, capture_output=True, timeout=120,
                           env={k: v for k, v in disk.stand_env(stand).items() if k != "VAR_TMP_SWEEP_ENABLED"}
                           | {"VAR_TMP_SWEEP_SCRIPT": str(door)})
            seen[label] = log.read_text(encoding="utf-8").split() if log.exists() else []
        finally:
            shutil.rmtree(stand, ignore_errors=True)
    check("нет ключа — зван с --разрешено и реестром", "--разрешено" in seen["нет ключа"]
          and any(a.endswith("harness/config/retention.yaml") for a in seen["нет ключа"]), seen)
    check("ключ 0 — не зван", seen["ключ 0"] == [], seen)
    check("--dry-run — без --разрешено", "--dry-run" in seen["сухой"] and "--разрешено" not in seen["сухой"], seen)


def case_address_pool(s, check):
    """Дверь выката называет причину: у docker кончились адреса сетей (выкат sample-34 отменён 22.12)."""
    stub = s.base / "bin"
    stub.mkdir()
    (stub / "docker").write_text(
        '#!/bin/bash\ncase "$1 $2" in\n'
        '"network create") echo "all predefined address pools have been fully subnetted" >&2; exit 1;;\n'
        '"network ls") printf "a\\nb\\nc\\n";;\nesac\n')
    (stub / "docker").chmod(0o755)
    run = subprocess.run(["bash", "-c", 'source "$1"; say() { :; }; DCHK_CONT=x-check-1; DCHK_REASON=""; '
                          'STACK_STAND_IMAGES="pg=a redis=b"; dchk_stand_up "$2"; echo "$DCHK_REASON"', "_",
                          str(HERE / "lib/door_checks.sh"), str(s.base / "лог")], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{stub}:{os.environ['PATH']}"}, timeout=60)
    check("причина названа: кончились адреса, сетей 3", "кончились адреса" in run.stdout and "сетей 3" in run.stdout, run)


GOOD_MASK = "gates-bounds-snap-[a-z0-9_]{8}"
DOOR_MASK = r"[0-9a-f]{8}-[0-9]+-[0-9]{10}(\.results|\.tar)?"
# {R} — корень уборки: у гейта настоящий /var/tmp (он только читает), у уборщика — корень стенда.
BAD_ROWS = {
    "где через ..": {"где": "{R}/../снаружи"},
    "где с //": {"где": "{R}//opt/x"},
    "где с / на конце": {"где": "{R}/"},
    "где вне корня": {"где": "/home"},
    "где — сосед по имени": {"где": "{R}-sosed"},
    "где не строка": {"где": 5},
    "маска [^/]+": {"маска": "[^/]+"},
    "маска \\S+": {"маска": r"\S+"},
    "маска [a-z-]*": {"маска": "[a-z-]*"},
    "маска с широкой второй ветвью": {"маска": GOOD_MASK + r"|\S+"},
    "маска с коротким началом": {"маска": "harn[a-z-]+"},
    "маска .* после начала": {"маска": "gates-bounds-snap-.*"},
    "маска не разбирается": {"маска": "gates-bounds-snap-["},
    "маска пуста": {"маска": None},
    "маска копий door-checks в самом корне": {"маска": DOOR_MASK},
    "широкая маска в door-checks": {"где": "{R}/door-checks", "маска": "[^/]+"},
    "срок .nan": {"срок_ч": float("nan")},
    "срок .inf": {"срок_ч": float("inf")},
    "срок 0": {"срок_ч": 0},
    "срок -5": {"срок_ч": -5},
    "срок строкой": {"срок_ч": "24"},
    "срок да/нет": {"срок_ч": True},
    "срока нет": {"срок_ч": None},
    "срок 1e-9": {"срок_ч": 1e-9},
    "срок чуть меньше часа": {"срок_ч": 0.99},
    "маска разбирается, но не компилируется": {"маска": "gates-bounds-snap-(?<=a+)[a-z]+"},
    "где с нулевым байтом": {"где": "{R}/door\0checks"},
    "где списком": {"где": ["{R}"]},
    "где списком у сети, маска короткая": {"где": ["docker networks"], "маска": "shop[a-z_]+", "вид": "сеть"},
    "запись-строка": "просто строка",
}


def registry_row(sweeper, root, over):
    if not isinstance(over, dict):
        return over
    row = {"имя": "проба", "создатель": "вне харнеса: проба", "где": "{R}", "маска": GOOD_MASK, "вид": "стенд",
           "срок_ч": 24, "уборщик": sweeper.CLEANER, "хранить": "-", **over}
    if isinstance(row["где"], str):
        row["где"] = row["где"].replace("{R}", str(root))
    return row


def write_registry(path, rows) -> Path:
    import yaml
    path.write_text(yaml.safe_dump({"создатели": rows}, allow_unicode=True), encoding="utf-8")
    return path


def case_bad_rows(s, check):
    """Негодная запись не удаляет ничего и не мешает соседней; гейт на ней красный."""
    s.sweeper.ROOT = str(s.root)
    outside = s.base / "снаружи"
    good = {"имя": "годная", "маска": r"\.gates-snapshot-probe\.[A-Za-z0-9]{6}"}
    registry = s.base / "реестр.yaml"
    for label, over in BAD_ROWS.items():
        kept = [s.make("harness-drafts"), s.make("gates-bounds-snap-6i3o6_ja"), s.make("door-checks/zametki"),
                s.make(COPY_DIR), outside / "gates-bounds-snap-6i3o6_ja"]
        kept[-1].mkdir(parents=True)
        fair = s.make(PROBE_DIR)
        write_registry(registry, [registry_row(s.sweeper, s.root, over), registry_row(s.sweeper, s.root, good)])
        error = ""
        try:
            s.sweep(rules=s.sweeper.load_rules(str(registry)))
        except Exception as exc:  # падение на записи — тоже ответ: соседняя осталась неубранной
            error = f"{type(exc).__name__}: {exc}"
        gone = [str(p.relative_to(s.base)) for p in kept if not p.exists()]
        check(f"{label}: уборщик не удалил ничего по записи", not gone, gone)
        check(f"{label}: соседняя годная запись убрана", not error and not fair.exists(), error or s.out)
        write_registry(registry, [registry_row(s.sweeper, "/var/tmp", over)])
        gate = run_python(HERE / "check-retention.py", "--создатели", "--данные", registry)
        check(f"{label}: гейт красный словами", gate.returncode == 1 and "✗ создатели" in gate.stdout
              and "Traceback" not in gate.stderr, (gate.returncode, gate.stdout, gate.stderr[-300:]))
        for path in (*kept, fair, outside):
            shutil.rmtree(path, ignore_errors=True)


def case_same_name(s, check):
    """Тёзки: срок действовал бы по последней записи, поэтому не действует ни одна."""
    s.sweeper.ROOT = str(s.root)
    fair_row = registry_row(s.sweeper, s.root, {"имя": "годная", "маска": r"\.gates-snapshot-probe\.[A-Za-z0-9]{6}"})
    twins = [{"имя": "тёзка"}, {"имя": "тёзка", "маска": "proba-c11a2-[a-z0-9_]{8}", "срок_ч": 1}]
    # Второй ряд: тёзка у другого уборщика, имя повторено на весь раздел.
    for label, over in (("обе наши", twins), ("одна чужая", [twins[0], {**twins[1], "уборщик": "вне харнеса: я"}])):
        kept = [s.make("gates-bounds-snap-6i3o6_ja"), s.make("proba-c11a2-6i3o6_ja")]
        fair = s.make(PROBE_DIR)
        registry = write_registry(s.base / "реестр.yaml", [registry_row(s.sweeper, s.root, o) for o in over] + [fair_row])
        s.sweep(rules=s.sweeper.load_rules(str(registry)))
        gone = [p.name for p in kept if not p.exists()]
        check(f"{label}: ни по одной из тёзок не удалено", not gone, gone)
        check(f"{label}: соседняя годная запись убрана", not fair.exists(), s.out)
        write_registry(registry, [registry_row(s.sweeper, "/var/tmp", o) for o in over])
        gate = run_python(HERE / "check-retention.py", "--создатели", "--данные", registry)
        check(f"{label}: гейт красный, тёзка названа", gate.returncode == 1 and "тёзка" in gate.stdout, gate)
        for path in (*kept, fair):
            shutil.rmtree(path, ignore_errors=True)


def case_killed_leftover(s, check):
    """Ход убит между переносом и сверкой: остаток карантина ждёт держателя и по прежнему пути."""
    answers = [s.holders()]     # второго ответа нет: ход обрывается сразу после переноса
    for name, held in ((PROBE_DIR, PROBE_DIR), (f"door-checks/{COPY_DIR}", "door-checks")):
        path = s.make(name)
        answers[:] = [s.holders()]
        try:
            s.sweep(get_holders=lambda: answers.pop(0))
        except IndexError:
            pass
        left = list((s.root / s.sweeper.ts.QUARANTINE).glob("*/*"))
        check(f"условие: {name} остался в карантине", not path.exists() and len(left) == 1, (left, s.out))
        s.sweep(now=time.time() + 2 * WEEK, get_holders=lambda: s.holders([str(s.root / held)]))
        check(f"держат {held}: остаток цел", len(left) == 1 and left[0].exists(), s.out)
        s.sweep(now=time.time() + 2 * WEEK)
        check(f"держателя {held} нет — остаток удалён", len(left) == 1 and not left[0].exists(), s.out)


def case_linked_place(s, check):
    """«где» идёт через ссылку: и последним звеном, и средним."""
    s.sweeper.ROOT = str(s.root)
    victim = s.base / "данные/внутри/gates-bounds-snap-6i3o6_ja"
    victim.mkdir(parents=True)
    (s.root / "ссылка").symlink_to(s.base / "данные")
    for place in ("{R}/ссылка", "{R}/ссылка/внутри"):
        registry = write_registry(s.base / "реестр.yaml", [registry_row(s.sweeper, s.root, {"где": place})])
        rules = s.sweeper.load_rules(str(registry))
        check(f"{place}: запись не принята", rules == [], rules)
        s.sweep(rules=rules)
        check(f"{place}: цель ссылки цела", victim.exists(), s.out)


def case_bad_rows_journal(s, check):
    """Дверь целиком: негодная запись названа в журнале, сухой ход журнала не пишет. Реестр
    только из негодных, а корень — стенд (check_root его не примет): до удаления ход не дойдёт."""
    s.sweeper.ROOT = s.sweeper.ts.ROOT = str(s.root)
    registry = write_registry(s.base / "реестр.yaml", [registry_row(s.sweeper, s.root, over) for over in
                                                       ({"срок_ч": 0}, "просто строка")])
    journal, before = s.base / s.sweeper.JOURNAL, os.environ.get("LOG_DIR")
    os.environ["LOG_DIR"] = str(s.base)
    seen = {}
    try:
        for flag in ("--dry-run", "--разрешено"):
            text = io.StringIO()
            with contextlib.redirect_stdout(text):
                code = s.sweeper.main(["--ночь", flag, "--реестр", str(registry)])
            seen[flag] = (code, text.getvalue(), journal.read_text(encoding="utf-8") if journal.exists() else "")
    finally:
        if before is None:
            del os.environ["LOG_DIR"]
        else:
            os.environ["LOG_DIR"] = before
    code, out, log = seen["--dry-run"]
    check("сухой ход: записи названы, журнала нет", code == 0 and out.count("негодная запись") == 2 and not log, seen)
    rows = [json.loads(line)["действие"] for line in seen["--разрешено"][2].splitlines()]
    check("боевой ход: обе в журнале с причиной", len(rows) == 2 and all("негодная запись" in r for r in rows)
          and "срок_ч" in rows[0], seen)


def case_string_row_readers(s, check):
    """Запись-строка не отнимает маски у остальных читателей реестра."""
    row = registry_row(s.sweeper, "/var/tmp", {})
    registry = write_registry(s.base / "реестр.yaml", ["просто строка", row])
    masks = run_python(HERE / "check-retention.py", "--маски", s.sweeper.CLEANER, "--данные", registry)
    check("--маски отдаёт годную строку", masks.returncode == 0 and GOOD_MASK in masks.stdout, masks)
    report = load("disk_report_for_var_tmp", HERE / "disk-report.py")
    places = report.creator_places({"создатели": ["просто строка", {**row, "вид": "файл"}]}, {})
    check("опись диска видит годную строку", [p[0] for p in places] == ["/var/tmp"], places)


def case_holder_after_move(s, check):
    """Держатель появился между судом и переносом и называет СТАРЫЙ путь (docker, доводы команды)."""
    for name, held in ((PROBE_DIR, PROBE_DIR), (f"door-checks/{COPY_DIR}", f"door-checks/{COPY_DIR}/код"),
                       (f"door-checks/{COPY_DIR}", "door-checks")):
        path = s.make(name)
        answers = [s.holders(), s.holders([str(s.root / held)])]
        s.sweep(get_holders=lambda: answers.pop(0))
        check(f"держат {held}: {name} возвращён", path.exists() and s.actions(path.name)[-1:] == ["возвращено"],
              (s.out, s.actions(path.name)))
        s.sweep()
        check(f"держателя {held} нет — удалён", not path.exists(), s.out)


def case_stopped_container(s, check):
    """docker ps без -a остановленного не показывает; без каталога он больше не запустится."""
    stub = s.base / "bin"
    stub.mkdir()
    (stub / "docker").write_text('#!/bin/bash\n[ "$1" = inspect ] && { echo /var/tmp/x; exit; }\n'
                                 'case " $* " in *" -a "*|*" -aq "*|*" --all "*) echo ostanovlen;; esac\n')
    (stub / "docker").chmod(0o755)
    before = os.environ["PATH"]
    os.environ["PATH"] = f"{stub}:{before}"
    try:
        got = s.sweeper.container_binds()
    finally:
        os.environ["PATH"] = before
    check("каталог остановленного контейнера — занят", got == ["/var/tmp/x"], got)


def case_reaper(s, check):
    """test_door_checks.sh: невидимый pid — ещё не мёртвый прогон (другое пространство pid)."""
    source = (HERE / "test_door_checks.sh").read_text(encoding="utf-8")
    body = re.search(r"^reap_dead_runs\(\) \{\n.*?^\}\n", source, re.S | re.M)
    check("функция найдена", body is not None)
    if body is None:
        return
    now, no_pid = int(time.time()), 2 ** 22 + 1      # больше pid_max: такого процесса нет
    young, old = f"dc{no_pid}t{now - 1800}-check-1-pg", f"dc{no_pid}t{now - 8 * 3600}-check-1-pg"
    alive = f"dc{os.getpid()}t{now - 8 * 3600}-check-1-pg"
    neighbour = f"other-check-{no_pid}t{now - 1800}-pg"
    stub, log = s.base / "bin", s.base / "вызовы"
    stub.mkdir()
    (stub / "docker").write_text(
        '#!/bin/bash\ncase "$1 $2" in\n'
        f'"ps -a") printf "%s\\n" {young} {old} {alive} {neighbour};;\n'
        '"network ls") echo shop_default;;\n'
        f'*) echo "$*" >> "{log}";;\nesac\n')
    (stub / "docker").chmod(0o755)
    run = subprocess.run(["bash", "-uc", body.group(0) + "reap_dead_runs"], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PATH": f"{stub}:{os.environ['PATH']}"})
    called = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    check("снят только старый прогон с мёртвым pid", called == [f"rm -f {old}", f"network rm {old}"],
          (called, run.stderr))


def case_stand_switch(s, check):
    """Стенды проб демона выключают уборку /var/tmp явно, а не отсутствием реестра на стенде."""
    disk = load("test_disk_report_for_switch", HERE / "test_disk_report.py")
    check("test_disk_report.py (и test_docker_sweep.py через него)",
          disk.stand_env(s.base).get("VAR_TMP_SWEEP_ENABLED") == "0")
    for name in ("test_watchers_wave2.sh", "test_disk_cleanup_selftest.sh", "test_retention_creators.sh"):
        check(name, re.search(r'^VAR_TMP_SWEEP_ENABLED="?0"?$', (HERE / name).read_text(encoding="utf-8"), re.M)
              is not None)


CASES = {name.removeprefix("case_"): body for name, body in list(globals().items()) if name.startswith("case_")}


def run_case(name) -> bool:
    bad = []

    def check(what, ok, detail=""):
        print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}: {what}" + ("" if ok else f": {str(detail)[:600]}"))
        if not ok:
            bad.append(what)
    base = Path(tempfile.mkdtemp(prefix="proba-var-tmp-", dir="/tmp"))
    try:
        CASES[name](Stand(base), check)
    except Exception as error:  # поломка механизма — красный случай, не трасса
        check("случай дошёл до суда", False, f"{type(error).__name__}: {error}")
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return not bad


def main() -> int:
    wanted = sys.argv[1:] or list(CASES)
    failed = sum(not run_case(name) for name in wanted)
    print(f"УБОРКА VAR-TMP: случаев {len(wanted)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
