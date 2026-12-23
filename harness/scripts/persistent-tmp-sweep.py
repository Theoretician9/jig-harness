#!/usr/bin/env python3
"""Уборка /var/tmp: только то, что создал сам харнес и объявил в retention.yaml.

Механизм УДАЛЯЕТ (И-1). Запись снимается, если её имя ЦЕЛИКОМ подходит под маску создателя
(раздел «создатели», уборщик CLEANER), она наша, старше срока создателя, её никто не держит, а
внутри нет базы, копии или ключа. Необъявленное не трогается никогда: его размер называет
тревога диска (disk-report.py). Держатели, перенос перед удалением, повторная проверка и
журнал — у tmp-sweep.py; здесь только правила этого корня.

    persistent-tmp-sweep.py --ночь|--давление (--dry-run | --разрешено) --реестр <retention.yaml>

--разрешено добавляет disk-cleanup.sh под ключом VAR_TMP_SWEEP_ENABLED; без него боевого хода нет.
"""
import importlib.util
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import retention_rules  # noqa: E402

ROOT = retention_rules.VAR_TMP
CLEANER = retention_rules.VAR_TMP_CLEANER
JOURNAL = "уборка-var-tmp.jsonl"
DOCKER_LIMIT_S = 60
# Окончания имён файлов, с которыми запись — данные, копия или секрет: такая не удаляется
# и после срока, а называется отказом. «.sql» здесь нет: миграции лежат в каждой копии продукта.
DATA_SUFFIXES = ("PG_VERSION", "ibdata1", ".sqlite", ".sqlite3", ".db", ".rdb", ".dump", ".sql.gz",
                 ".bak", ".env", ".pem", ".key", "id_rsa", "id_ed25519")
# Корень самих копий проверки выката: его ключ не делает содержимое защищённым местом.
OWN_ROOT_KEYS = ("DEPLOY_CHECK_WORK_ROOT",)


def load_tmp_sweep():
    """Свой экземпляр tmp-sweep.py: его ROOT — корень этой уборки, боевой /tmp он не видит."""
    spec = importlib.util.spec_from_file_location("tmp_sweep_for_var_tmp", HERE / "tmp-sweep.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.ROOT = ROOT
    return module


ts = load_tmp_sweep()


class Rule(NamedTuple):
    name: str
    sub: str          # подкаталог корня; пусто — сам корень
    mask: re.Pattern
    hours: float


def load_rules(registry: str, journal: str | None = None) -> list:
    """Годные строки реестра, где уборщик — этот ход. Нет файла или строк — пусто: убирать нечего.
    Негодная строка названа вслух и в журнале (сухой ход журнала не даёт), остальные действуют."""
    rows, bad = retention_rules.split_rows(retention_rules.read_creators(registry), CLEANER, ROOT)
    for name, where, reason in bad:
        ts.say(f"var-tmp: {name}: негодная запись реестра ({reason}) — по ней ничего не убираю")
        if journal:
            ts.journal_write(journal, {"когда": ts._stamp(), "путь": where, "класс": name,
                                       "действие": f"отказ: негодная запись реестра: {reason}"})
    return [Rule(row["имя"], row["где"][len(ROOT) + 1:], re.compile(row["маска"]), row["срок_ч"]) for row in rows]


def protected_paths(values: dict, root: str = ROOT) -> list:
    """Всё, что конфиг установки называет путём в корне: копии, секреты, проекты, журналы."""
    found = set()
    for key, value in values.items():
        if key in OWN_ROOT_KEYS:
            continue
        for word in re.split(r"[\s\"'=:;]+", str(value)):
            if word.startswith("/"):
                real = os.path.realpath(word)
                if real == root or real.startswith(root + "/"):
                    found.add(real)
    return sorted(found)


def overlaps(path: str, other: str) -> bool:
    return path == other or path.startswith(other + "/") or other.startswith(path + "/")


class PersistentSweep(ts.Sweep):
    def __init__(self, root, mode, root_fd, *, rules, protected, **kwargs):
        terms = {f"{rule.name}_{mode}": rule.hours for rule in rules}
        cfg = {"сроки_ч": {**terms, "карантин": 24}, "отходы_проб": [], "похоже_на_данные": DATA_SUFFIXES}
        super().__init__(root, mode, root_fd, cfg=cfg, **kwargs)
        self.rules, self.protected = rules, protected
        self.judged = []

    def quarantine_classes(self) -> dict:
        # Остаток убитого хода: чистить карантин tmp-sweep умеет по классу «стенды».
        names = {rule.name for rule in self.rules}
        return {h: ("стенды", old_path) for h, (klass, old_path) in super().quarantine_classes().items()
                if klass in names}

    def judge_all(self, report, dry_run):
        chosen = []
        top = sorted(os.listdir(self.root_fd))
        known = {ts.QUARANTINE, *(rule.sub.split("/")[0] for rule in self.rules)}
        for rule in self.rules:
            for name in self.nested_names(rule.sub, "") if rule.sub else top:
                if rule.mask.fullmatch(name):
                    known.add(name)
                    self.judge(f"{rule.sub}/{name}".lstrip("/"), rule.name, report, dry_run, chosen)
        report.decisions.update({name: ts.UNKNOWN for name in top if name not in known})
        return chosen

    def refusal(self, name, path, facts):
        """Защиты сверх общих (хозяин, ФС, монтирование, держатель — ts.first_refusal)."""
        if stat.S_ISLNK(self.lstat(name, dir_fd=self.root_fd).st_mode):
            return "ссылка, а не каталог"
        if any(overlaps(path, place) for place in self.protected):
            return "место названо в конфиге установки"
        # Общие держатели видят только то, что ВНУТРИ записи: контейнер, которому подключён каталог
        # над ней, держит её так же.
        if any(path.startswith(place + "/") for place in self.holders.paths):
            return "каталог над записью занят"
        if facts.data_like:
            return "внутри база, копия или ключ"
        return None

    def path_held(self, path):
        return super().path_held(path) or any(path.startswith(place + "/") for place in self.holders.paths)

    def judge(self, name, klass, report, dry_run, chosen):
        path = f"{self.root}/{name}"
        facts = self.facts(self.root_fd, name, path)
        if facts.vanished:
            return
        decision = ts.decide(facts, self.cfg, self.mode, self.now, klass)
        if decision.action in ("удалить", "карантин"):
            reason = self.refusal(name, path, facts)
            decision = ts.Decision(klass, reason or "объявлено, старше срока", "отказ" if reason else "удалить")
        report.decisions[name] = decision
        self.judged.append((name, facts, decision))
        if decision.action == "отказ":
            report.refused += 1
            if not dry_run:
                ts.journal_write(self.journal, self.row(path, facts, decision, f"отказ: {decision.rule}"))
        elif decision.action == "удалить" and not dry_run:
            chosen.append((name, facts, decision))
            self.prefixes += (name,)


def sweep(root, mode, *, rules, protected, get_holders, journal, now, dry_run,
          geteuid=os.geteuid, lstat=os.lstat, mountinfo=("/proc/self/mountinfo",)):
    report = ts.Report()
    if geteuid() == 0:
        ts.say("var-tmp: отказ — уборщик под root")
        report.skipped = "уборщик под root"
        return report
    holders = get_holders()
    if isinstance(holders, ts.NoRight):
        ts.say(f"var-tmp: не видно, кто держит каталоги ({holders.reason}) — шаг пропущен")
        report.skipped = holders.reason
        return report
    root_fd = os.open(root, ts.DIR_FLAGS)
    try:
        run = PersistentSweep(root, mode, root_fd, rules=rules, protected=protected,
                              expected_uid=os.getuid(), get_holders=get_holders, lstat=lstat,
                              mounts=ts.read_mounts(mountinfo), journal=journal, now=now)
        run.holders = holders
        if mode == "ночь" and not dry_run:
            run.clean_quarantine(report)
        chosen = run.judge_all(report, dry_run)
        if chosen:
            run.finish(run.move_to_quarantine(chosen), get_holders(), report)
        tell(run.judged, report, dry_run)
        return report
    finally:
        os.close(root_fd)


def tell(judged, report, dry_run) -> None:
    verbs = {"удалить": "убрал бы" if dry_run else "к удалению"}
    for name, facts, decision in judged:
        ts.say(f"{verbs.get(decision.action, decision.action)}\t{facts.size_unique_mb:.1f} МБ\t{name}\t{decision.rule}")
    doomed = [facts.size_unique_mb for _, facts, decision in judged if decision.action == "удалить"]
    unknown = sum(1 for decision in report.decisions.values() if decision is ts.UNKNOWN)
    done = (f"убрал бы {len(doomed)}, {sum(doomed):.1f} МБ" if dry_run else
            f"убрано {report.deleted}, {sum(mb for _, mb in report.removed.values()):.1f} МБ")
    ts.say(f"var-tmp: {done}; отказов {report.refused}; не объявлено харнесом {unknown} — не трогаю")


# --- держатели боевого хода ------------------------------------------------------

def container_binds() -> list | None:
    """Каталоги машины, подключённые в контейнеры; None — docker есть, но не ответил. Остановленный
    тоже держит: без своего каталога он больше не запустится."""
    try:
        ids = subprocess.run(["docker", "ps", "-a", "-q"], capture_output=True, text=True, timeout=DOCKER_LIMIT_S)
        if ids.returncode:
            return None
        if not ids.stdout.split():
            return []
        found = subprocess.run(["docker", "inspect", "--format", "{{range .Mounts}}{{println .Source}}{{end}}",
                                *ids.stdout.split()], capture_output=True, text=True, timeout=DOCKER_LIMIT_S)
    except FileNotFoundError:
        return []
    except subprocess.TimeoutExpired:
        return None
    return None if found.returncode else [line for line in found.stdout.splitlines() if line.startswith("/")]


def live_holders():
    """Читатель под sudo видит inode всех процессов, но пути отбирает только в /tmp; пути этого
    корня (доводы команд, сокеты, монтирования) добавляет свой обход /proc."""
    found = ts.read_holders()
    if isinstance(found, ts.NoRight):
        return found
    binds = container_binds()
    if binds is None:
        return ts.NoRight("docker не ответил, подключённые каталоги неизвестны")
    own = ts.collect_holders()
    return ts.Holders(found.inodes | {tuple(i) for i in own["inodes"]},
                      [*found.paths, *own["paths"], *own["mounts"], *binds],
                      [*found.sockets, *own["sockets"]])


KNOWN = {"--ночь", "--давление", "--dry-run", "--разрешено", "--реестр"}


def main(argv) -> int:
    flags = {a for a in argv if a.startswith("--")}
    modes = [m for m in ("--ночь", "--давление") if m in flags]
    if flags - KNOWN or len(modes) != 1 or "--реестр" not in argv[:-1]:
        ts.say("var-tmp: нужны --ночь или --давление, --реестр <файл> и --dry-run или --разрешено")
        return 2
    dry_run = "--dry-run" in flags
    if not dry_run and "--разрешено" not in flags:
        ts.say("var-tmp: боевой ход без --разрешено, ничего не убрано")
        return 2
    registry = argv[argv.index("--реестр") + 1]
    logs = ts.log_dir()
    journal = f"{logs}/{JOURNAL}"
    try:
        rules = load_rules(registry, None if dry_run else journal)
    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        ts.say(f"var-tmp: реестр {registry} не разобран ({type(exc).__name__}: {exc}) — ничего не убрано")
        return 2
    if not rules:
        ts.say(f"var-tmp: в {registry} нет годных создателей с уборщиком «{CLEANER}» — шаг пропущен")
        return 0
    reason = ts.check_root(ROOT, stand=False)
    if reason:
        ts.say(f"var-tmp: отказ — {ROOT}: {reason}")
        return 2
    lock_fd = ts.take_lock(logs)    # держится до конца процесса
    if lock_fd is None:
        ts.say("var-tmp: идёт другая уборка временного — выхожу")
        return 0
    values = {**config.конфиг(config.путь_harness_conf()), **config.конфиг()}
    sweep(ROOT, modes[0].removeprefix("--"), rules=rules, protected=protected_paths(values),
          get_holders=live_holders, journal=journal, now=time.time(), dry_run=dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
