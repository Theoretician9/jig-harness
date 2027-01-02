#!/usr/bin/env python3
"""disk-owners.py — опись диска по адресам: что занимает место, чьё оно и что из этого лишнее.

Ничего не удаляет. Обход дорогой (du по всему диску однажды повесил слабый сервер), поэтому он идёт
под nice/ionice, не дольше предела за заход, не под нагрузкой и с того места, где прервался. Весть
владельцу берёт готовую опись и сама не меряет. Данные — раздел «хозяева_диска» tmp-sweep.yaml.

    --обход      снять или продолжить опись; ключи: --предел-с N, --нагрузка-до X (на ядро),
                 --порог-мб N, --корень P (стенд: дерево вместо настоящего диска)
    --показать   готовая опись строками «хозяин<TAB>МБ», ниже советы
    --собранное-go <каталог>   собранные программы Go, которых никто не держит и не называет служба: «путь<TAB>МБ»;
                 занятые — в stderr с причиной; ничего не удаляет

Совет «удалить» — утверждение, что место ничьё. Всё, чего не удалось проверить (docker молчит, настройка
веб-сервера не читается), снимает советы, а не считается отсутствием хозяина.
"""
from __future__ import annotations

import fnmatch
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import backup_age  # noqa: E402
import config  # noqa: E402
import copy_seal  # noqa: E402
import delete_list  # noqa: E402
import disk_owners  # noqa: E402
import door_subjects  # noqa: E402
import neighbor  # noqa: E402

PRIORITY = ("nice", "-n", "19", "ionice", "-c", "3")
TIMED_OUT = (124, 137)
BATCH = 100
# Больше записей в каталоге — делить его дороже, чем признать недомеренным.
SPLIT_LIMIT = 5000
QUERY_LIMIT_S = 60
DOCKER_LIMIT_S = 60
GO_LEAST = 1048576
PRE_DEPLOY = "перед-выкатом-*"
PRE_UPDATE = "обновление-*"
ANONYMOUS = re.compile(r"[0-9a-f]{64}")
# Команда на один вопрос владельцу: длиннее её не прочесть.
VOLUMES_AT_ONCE = 15
# Недописанное копией не считается: заменить собой старую оно не может.
UNFINISHED = ("*.part", "*.tmp", f"*{copy_seal.UNFINISHED}")
DUMPS = ("*.dump", "*.sql", "*.dump.gz", "*.sql.gz", "*.sql.zst")
# Слова режутся только масками: IFS пуст, а сама маска — довод, не текст команды.
EXPAND = 'IFS=; for mask; do for file in $mask; do if [ -f "$file" ]; then printf "%s\\0" "$file"; fi; done; done'
# Цель ссылки — вместе с ней: место занимает она.
SPOTS = 'IFS=; for mask; do for spot in $mask; do if [ -e "$spot" ]; then printf "%s\\0" "$spot"; realpath -z -- "$spot"; fi; done; done'
PATH_TOKEN = re.compile(rb"/[^\s;:,='\"{}()]+")
Unproven, docker_lines = disk_owners.Unproven, disk_owners.docker_lines


class Limits(NamedTuple):
    walk: float
    place: float
    load: float
    least_kb: float


class Entry(NamedTuple):
    path: str
    kind: str


class Disk:
    """Чтение дерева под корнем root: чужое — через sudo -n, если он дан; без него — что видно."""

    def __init__(self, root: str) -> None:
        self.root = root.rstrip("/")
        self.sudo: tuple = ()
        if self._run("sudo", "-n", *PRIORITY, "true") is not None:
            self.sudo = ("sudo", "-n")
        self.device = os.stat(root).st_dev

    @staticmethod
    def _run(*argv: str) -> bytes | None:
        try:
            done = subprocess.run(argv, capture_output=True, timeout=QUERY_LIMIT_S, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout if done.returncode == 0 else None

    def query(self, *argv: str) -> bytes | None:
        """Вывод команды; None — отказ, и вызвавший обязан отличить его от «пусто»."""
        return self._run(*self.sudo, *PRIORITY, *argv)

    def texts(self, patterns: list[str]) -> bytes:
        """Содержимое файлов по маскам. Маску раскрывает оболочка под root: закрытый каталог иначе сошёл бы за пустой."""
        listed = self.query("sh", "-c", EXPAND, "sh", *(self.root + pattern for pattern in patterns))
        paths = [os.fsdecode(path) for path in (listed or b"").split(b"\0") if path]
        text = self.query("cat", "--", *paths) if paths else b""
        if listed is None or text is None:
            raise Unproven("настройки служб не прочитаны")
        return text

    def logical(self, path: str) -> str:
        return path[len(self.root):] or "/"

    def entries(self, folder: str) -> list[Entry] | None:
        """Записи каталога на этом же диске, без ссылок; None — каталог не прочитан."""
        found = self.query("find", folder, "-mindepth", "1", "-maxdepth", "1", "!", "-type", "l", "-printf", "%D %y %p\\0")
        if found is None:
            return None
        rows = (os.fsdecode(row).split(" ", 2) for row in found.split(b"\0") if row)
        return [Entry(path, kind) for device, kind, path in rows if int(device) == self.device]

    def measure(self, places: list[str], seconds: float) -> tuple[dict, bool]:
        """({путь: [КБ, время последней правки]}, успел ли du) — строки печатаются по мере готовности."""
        argv = [*self.sudo, *PRIORITY, "timeout", "-k", "5", f"{seconds:g}", "stdbuf", "-o0",
                "du", "-s", "-0", "-x", "-k", "--time", "--time-style=+%s", "--", *places]
        try:
            done = subprocess.run(argv, capture_output=True, timeout=seconds + 30, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return {}, False
        sizes = {}
        for row in done.stdout.split(b"\0"):
            parts = row.split(b"\t", 2)
            if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                sizes[os.fsdecode(parts[2])] = [int(parts[0]), int(parts[1])]
        # Чужая строка сошла бы за продвижение, и застрявшее место не делилось бы никогда.
        sizes = {path: size for path, size in sizes.items() if path in places}
        return sizes, done.returncode not in TIMED_OUT


def own_spots(disk: Disk, rules: dict) -> set:
    """Места, которые копия назвала своими, и цели их ссылок; под root: закрытый каталог иначе сошёл бы за пустой."""
    masks = [disk.root + place for place in rules["свои_места"]]
    found = disk.query("sh", "-c", SPOTS, "sh", *masks) if masks else b""
    if found is None:
        raise Unproven("места проекта не прочитаны")
    return {os.fsdecode(spot) for spot in found.split(b"\0") if spot}


def claimed(path: str, spots: set) -> bool:
    return any(disk_owners.inside(spot, path) or disk_owners.inside(path, spot) for spot in spots)


def loose_volumes() -> dict:
    """{имя: каталог} томов, которых не берёт ни один контейнер, даже остановленный."""
    if not shutil.which("docker"):
        return {}
    names = docker_lines("volume", "ls", "-q", "-f", "dangling=true")
    if not names:
        return {}
    rows = docker_lines("volume", "inspect", "--format", "{{.Name}}\t{{.Mountpoint}}", *names)
    return dict(row.split("\t", 1) for row in rows if "\t" in row)


# ── обход ─────────────────────────────────────────────────────────────────

def places_of(disk: Disk, rules: dict, settings: dict) -> list[str]:
    """Места описи: записи каждой ветви, кроме самих ветвей; непрочитанная ветвь — место целиком."""
    branches = {}
    for raw in rules["ветви"]:
        pattern = disk_owners.substitute(raw, settings)
        for path in glob.glob(disk.root + pattern) if pattern else ():
            if os.path.isdir(path) and not os.path.islink(path) and os.stat(path).st_dev == disk.device:
                branches[path.rstrip("/") or "/"] = None
    listed = {branch: disk.entries(branch) for branch in branches}
    read = {branch for branch, entries in listed.items() if entries is not None}
    return [entry.path for entries in listed.values() for entry in entries or () if entry.path not in read]


def new_walk(disk: Disk, rules: dict, settings: dict, now: float) -> dict:
    places = places_of(disk, rules, settings)
    try:
        volumes = loose_volumes()
    except Unproven:
        volumes = {}
    # Тома и каталоги сессий лежат внутри других мест: меряются отдельно и в суммы хозяев не входят.
    sessions = [path for path in glob.glob(disk.root + rules["сессии"]) if os.path.isdir(path) and not os.path.islink(path)]
    named = {owner: [path for place in disk_owners.words(settings.get(key)) for path in glob.glob(disk.root + place)
                     if path not in places] for owner, key in disk_owners.NAMED_BY_COPY.items()}
    for place, owner in rules["свои_места"].items():
        named.setdefault(owner, []).extend(
            path for path in glob.glob(disk.root + place)
            # Место, внутри которого лежат другие места описи, уже посчитано ими; корень вышел бы обходом всего диска.
            if not any(disk_owners.inside(known, path) for known in places))
    # Известное и нужное для совета — первым, хранилище docker — последним: оно одно съедает весь предел.
    owners = disk_owners.Owners(rules, settings, disk.root)
    places.sort(key=lambda path: {"docker": 2, disk_owners.UNKNOWN: 1}.get(owners.of(disk.logical(path)), 0))
    inner = [*volumes.values(), *sessions, *(path for paths in named.values() for path in paths)]
    return {"started": now, "places": places, "queue": [*inner, *places], "sizes": {}, "split": {}, "missed": [],
            "volumes": volumes, "sessions": sessions, "named": named,
            "drilled": []}


def step(disk: Disk, walk: dict, seconds: float, full: float) -> None:
    """Один du по началу очереди. Место, не уложившееся в полный предел, делится на вложенные."""
    batch, later = walk["queue"][:BATCH], walk["queue"][BATCH:]
    sizes, finished = disk.measure(batch, seconds)
    walk["sizes"].update(sizes)
    left = [path for path in batch if path not in sizes]
    if finished:
        walk["missed"] += left
        left = []
    elif not sizes and seconds >= full and left:
        stuck = left.pop(0)
        inner = disk.entries(stuck)
        if inner and len(inner) <= SPLIT_LIMIT:
            walk["split"][stuck] = [entry.path for entry in inner]
            left = walk["split"][stuck] + left
        else:
            walk["missed"].append(stuck)
    walk["queue"] = left + later


def drill(disk: Disk, walk: dict, rules: dict, owners: disk_owners.Owners, now: float) -> None:
    """Живой каталог в десятки гигабайт заменить его записями: старое внутри него иначе прикрыто свежим соседом."""
    for path in list(walk["places"]):
        size, changed = total(walk, path)
        if (size < rules["делить_от_гб"] * 1048576 or now - changed > rules["не_меняли_дней"] * disk_owners.DAY
                or owners.of(disk.logical(path)) not in disk_owners.OFFERED or os.path.dirname(path) in walk["drilled"]):
            continue
        inner = [entry.path for entry in disk.entries(path) or ()]
        if not 1 < len(inner) <= SPLIT_LIMIT:
            continue
        spot = walk["places"].index(path)
        walk["places"][spot:spot + 1] = inner
        walk["queue"] += [child for child in inner if child not in walk["sizes"] and child not in walk["split"]]
        walk["drilled"].append(path)


def total(walk: dict, path: str) -> list:
    """[КБ, последняя правка] места, в том числе измеренного по частям."""
    if path in walk["sizes"]:
        return walk["sizes"][path]
    parts = [total(walk, child) for child in walk["split"].get(path, ())]
    return [sum(part[0] for part in parts), max((part[1] for part in parts), default=0)]


def unmeasured(walk: dict) -> set:
    """Места, измеренные не целиком: недостающая часть может оказаться и свежей, и базой."""
    gaps, parent = {*walk["missed"], *walk["queue"]}, {}
    for folder, children in walk["split"].items():
        parent.update(dict.fromkeys(children, folder))
    for path in list(gaps):
        while path in parent:
            path = parent[path]
            gaps.add(path)
    return gaps


def server_busy(per_core: float) -> bool:
    return os.getloadavg()[0] / (os.cpu_count() or 1) > per_core


def advance(disk: Disk, walk: dict, limits: Limits, save, deepen) -> str:
    """Мерить, пока есть место в пределе и сервер спокоен; → почему остановились."""
    deadline = time.monotonic() + limits.walk
    while walk["queue"] or deepen():
        left = deadline - time.monotonic()
        if left < min(1.0, limits.place):
            return "предел времени"
        if server_busy(limits.load):
            return "сервер занят"
        step(disk, walk, min(left, limits.place), limits.place)
        save()
    return ""


# ── чьё место и можно ли советовать ─────────────────────────────────────────

class Evidence:
    """Кто пользуется местами: контейнеры, процессы, службы, веб-сервер, cron."""

    def __init__(self, disk: Disk, rules: dict) -> None:
        self.mounts = disk_owners.container_mounts()
        self.running, self.text, self.blind = set(), b"", ""
        try:
            self.running = disk_owners.process_places()
            self.text = disk.texts(rules["где_упоминают"]) + b"\n" + (disk._run("crontab", "-l") or b"")
        except Unproven as err:
            # Копии и тома судятся не по этому: их советы слепота не снимает.
            self.blind = str(err)
        self.own = own_spots(disk, rules)
        # Настройка часто называет ссылку, а место занимает то, на что она ведёт.
        self.named = {os.path.realpath(os.fsdecode(token)) for token in set(PATH_TOKEN.findall(self.text))}

    def user_of(self, path: str) -> str:
        """Кто держит место либо почему этого не узнать; пусто — никто."""
        held = disk_owners.user_of(path, self.mounts, self.running)
        if held:
            return held
        if claimed(path, self.own):
            return "место проекта"
        spelled = re.search(re.escape(os.fsencode(path)) + rb"(?![\w.-])", self.text)
        linked = any(disk_owners.inside(place, path) for place in self.named)
        return "названо в настройках служб" if spelled or linked else self.blind


def user_now(path: str) -> str:
    """Суд описи, повторённый дверью удаления: «Да» живёт сутки, и место за них могли занять."""
    try:
        return Evidence(Disk("/"), disk_owners.load_rules()).user_of(path)
    except Unproven as err:
        return str(err)


class Inside(NamedTuple):
    """Что нашёл один обход дерева. base — какая база; пусто — базы нет."""
    base: str
    dump: bool
    secret: bool
    trees: list
    bare: bool


class Judge:
    """Советовать ли удалить место: причина не советовать либо пусто."""

    def __init__(self, disk: Disk, rules: dict, evidence: Evidence, now: float) -> None:
        self.disk, self.rules, self.evidence, self.now = disk, rules, evidence, now
        self.door = neighbor.модуль("protected-delete")
        self.install = config.из_файла(config.путь_install_conf())
        self.knobs = config.из_файла(config.путь_harness_conf())
        self.roots = self.door.корни_установки(self.install, self.knobs)
        self.keep = [*(str(root) for root, _kind in self.roots), *door_subjects.keep_places(self.install, self.knobs)]

    def age_reason(self, changed: float, owner: str = "") -> str:
        days = int((self.now - changed) // disk_owners.DAY)
        least = self.rules["не_меняли_дней_у"].get(owner, self.rules["не_меняли_дней"])
        if days >= least:
            return ""
        return f"меняли {days} дн. назад" if days > 0 else "меняли сегодня"

    def look_inside(self, path: str) -> Inside:
        """Всё дерево, на любой глубине: база под пятью каталогами — такая же база. Не успел — не доказано."""
        bases, secrets = self.rules["признаки_базы"], self.rules["признаки_секретов"]
        signs = [word for sign in (".git", "objects", "refs", *bases, *secrets, *DUMPS) for word in ("-o", "-name", sign)][1:]
        found = self.disk.query("find", path, "-xdev", "!", "-type", "l", "(", *signs, ")", "-printf", "%y %p\\0")
        if found is None:
            raise Unproven("содержимое не прочитано")
        rows = [os.fsdecode(row).split(" ", 1) for row in found.split(b"\0") if row]
        files = [os.path.basename(place) for kind, place in rows if kind == "f"]
        folders = {name: {os.path.dirname(place) for kind, place in rows if kind == "d" and os.path.basename(place) == name}
                   for name in ("objects", "refs")}

        def seen(sign: str, names: list) -> bool:
            return any(fnmatch.fnmatchcase(name, sign) for name in names)

        every = [os.path.basename(place) for _kind, place in rows]
        return Inside(next((title for sign, title in bases.items() if seen(sign, every)), ""),
                      any(seen(sign, files) for sign in DUMPS), any(seen(sign, files) for sign in secrets),
                      [os.path.dirname(place) for _kind, place in rows if os.path.basename(place) == ".git"],
                      any(not re.search(r"/[.]git(/|$)", place) for place in folders["objects"] & folders["refs"]))

    def unsaved_work(self, trees: list) -> str:
        """Работа, которой нет больше нигде: правки без коммита, отложенное и коммиты, не ушедшие на удалённый."""
        for tree in trees:
            # Чужие настройки репозитория не исполняются: fsmonitor и крючки — это команды. Индекс не
            # переписывается: под root он сменил бы владельца.
            git = ("git", "--no-optional-locks", "-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null", "-C", tree)
            dirty = self.disk.query(*git, "status", "--porcelain")
            ahead = self.disk.query(*git, "log", "HEAD", "--branches", "--not", "--remotes", "--max-count=1", "--format=%h")
            shelved = self.disk.query(*git, "for-each-ref", "--format=%(refname)", "refs/stash")
            if dirty is None or ahead is None or shelved is None:
                raise Unproven("git внутри не прочитан")
            if shelved.strip():
                return "внутри отложенные правки git"
            if dirty.strip() or ahead.strip():
                return "внутри незакоммиченное" if dirty.strip() else "внутри коммиты, которых нет на удалённом"
        return ""

    def only_copy(self, path: str, copies: dict) -> str:
        """Одиночная копия в каталоге копий: советуется, только если рядом остаётся новее неё того же рода и не
        вдвое меньше. Целую от обрезанной у чужого рода не отличить, поэтому размер — единственная улика."""
        name = os.path.basename(path)
        if any(fnmatch.fnmatchcase(name, mask) for mask in (backup_age.OWN_COPY, PRE_DEPLOY, PRE_UPDATE)):
            return "копия харнеса: старые советуются одним списком"
        size, changed = copies[path]
        newer = any(kind_of(other) == kind_of(path) and changed < when and size <= 2 * kb and finished(other)
                    for other, (kb, when) in copies.items()
                    if not any(fnmatch.fnmatchcase(other, mask) for mask in UNFINISHED))
        return "" if newer else "последняя копия своего рода"

    def session_alive(self, path: str) -> str:
        """Рабочий каталог молчит и у живой сессии: пишет она в свой журнал."""
        name = glob.escape(os.path.basename(path))
        logs = [log for home in ("/home/*", "/root") for tail in (f"{name}.jsonl", f"{name}/subagents/*.jsonl")
                for log in glob.glob(f"{glob.escape(self.disk.root)}{home}/.claude/projects/*/{tail}")]
        newest = max(map(os.path.getmtime, logs), default=0)
        return "сессия идёт" if self.age_reason(newest, disk_owners.SESSIONS) else ""

    def door_reason(self, path: str, owner: str) -> str:
        if owner == disk_owners.COPIES:
            return (self.door.цель(path, self.roots, по_слову_владельца=True)[2]
                    or self.door.no_copy_left([path], self.roots, self.knobs))
        _target, kind, refusal = self.door.place_refusal(path, Path(path), self.keep)
        # В скобках дверь называет вложенный путь, а причина уходит владельцу в весть.
        return re.sub(r" \(.*?\)", "", refusal) or ("внутри секреты" if kind == "секреты" else "")

    def inside_reason(self, path: str, owner: str) -> str:
        inside = self.look_inside(path)
        if inside.base:
            return f"внутри база {inside.base}"
        if inside.secret:
            return "внутри секреты"
        if inside.dump and owner != disk_owners.COPIES:
            return "внутри копия базы"
        return "внутри хранилище git" if inside.bare else self.unsaved_work(inside.trees)

    def reason(self, path: str, owner: str, changed: float, copies: dict) -> str:
        """Дешёвое раньше дорогого: содержимое и дверь обходят всё дерево."""
        if not path.isprintable() or os.path.realpath(path) != path:
            return "имя пути не показать кнопкой"
        if os.lstat(path).st_uid != os.getuid() and not self.disk.sudo:
            return "удалить может только root"
        if owner != disk_owners.COPIES and {"backup", "backups"} & door_subjects.protected_names(path):
            return "по имени это копии"
        return (self.age_reason(changed, owner) or self.evidence.user_of(path)
                or (self.only_copy(path, copies) if owner == disk_owners.COPIES else "")
                or (self.session_alive(path) if owner == disk_owners.SESSIONS else "")
                or self.inside_reason(path, owner) or self.door_reason(path, owner))


def kind_of(path: str) -> str:
    """Род копии — имя без чисел: у снятых одним заданием различается только время."""
    return re.sub(r"\d+", "#", os.path.basename(path))


def finished(copy: str) -> bool:
    """Не брошена ли копия на середине; у одиночного файла и чужой копии метки нет, их судит размер."""
    return not os.path.isdir(copy) or ready(copy)


def contents(disk: Disk, path: str) -> str:
    """Что внутри, счётом: имя файла само бывает ключом доступа, имя каталога — именем клиента."""
    if not os.path.isdir(path) and os.path.isfile(path):
        return "один файл"
    inner = disk.entries(path)
    if inner is None:
        return "содержимое не прочитано"
    folders = sum(entry.kind == "d" for entry in inner)
    return f"внутри каталогов {folders}, файлов {len(inner) - folders}"


def path_offers(disk: Disk, owners: disk_owners.Owners, judge: Judge | str, walk: dict,
                least_kb: float) -> tuple[list, list]:
    """(советы, ничьё без совета) по местам от порога; вместо судьи — причина, по которой судить нечем."""
    offers, kept, gaps = [], [], unmeasured(walk)
    copies = {path: total(walk, path) for path in walk["places"] if owners.of(disk.logical(path)) == disk_owners.COPIES}
    for path in [*walk["places"], *walk["sessions"]]:
        size, changed = total(walk, path)
        owner = owners.of(disk.logical(path))
        if size < least_kb or owner not in (*disk_owners.OFFERED, disk_owners.COPIES):
            continue
        try:
            why = (judge if isinstance(judge, str) else "измерено не целиком" if path in gaps
                   else judge.reason(path, owner, changed, copies))
        except (Unproven, OSError) as err:
            why = str(err) if isinstance(err, Unproven) else "не прочитано"
        row = {"subject": path, "places": [path], "name": path, "kb": size, "changed": changed}
        if not why:
            named = "по имени данные, " if door_subjects.has_protected_name(path) else ""
            offers.append({**row, "owner": owner, "inside": named + contents(disk, path)})
        elif owner != disk_owners.COPIES:
            kept.append({**row, "why": why})
    return offers, kept


def volume_offers(disk: Disk, owners: disk_owners.Owners, judge: Judge, walk: dict, least_kb: float) -> list:
    """Тома без контейнера: крупный с именем или с базой — своей кнопкой, безымянные без баз — одной на всех.

    С секретом или дампом внутри не советуется: дамп бывает последней копией.
    """
    offers, nameless, still = [], [], loose_volumes()
    for name, path in walk["volumes"].items():
        size, changed = total(walk, path)
        anonymous = bool(ANONYMOUS.fullmatch(name))
        if (name not in still or not size or path in walk["missed"] or owners.is_product_name(name)
                or claimed(path, judge.evidence.own)
                or judge.age_reason(changed, "безымянный том" if anonymous else "")):
            continue
        try:
            inside = judge.look_inside(path)
        except Unproven:
            continue
        if inside.secret or inside.dump:
            continue
        if anonymous and not inside.base:
            nameless.append((name, size, changed))
        elif size >= least_kb:
            title = f"безымянный том docker {name[:12]}" if anonymous else f"том docker {name}"
            what = f"внутри база {inside.base}" if inside.base else f"баз внутри нет, {contents(disk, path)}"
            offers.append(volume_offer({name: path}, title, size, changed, f"{what}, писали {day_of(changed)}"))
    nameless = sorted(nameless, key=lambda row: -row[1])[:VOLUMES_AT_ONCE]
    size = sum(row[1] for row in nameless)
    if nameless and size >= least_kb:
        changed = max(row[2] for row in nameless)
        offers.append(volume_offer({row[0]: walk["volumes"][row[0]] for row in nameless}, f"безымянные тома docker, {len(nameless)} шт.", size,
                                   changed, f"баз внутри нет, писали не позже {day_of(changed)}"))
    return [offer for offer in offers if offer]


def day_of(moment: float) -> str:
    return time.strftime("%d.%m.%Y", time.localtime(moment))


def volume_offer(names: dict, title: str, size: int, changed: float, inside: str) -> dict:
    command = f"docker volume rm {' '.join(names)}"
    if not door_subjects.VOLUME_COMMAND.fullmatch(command):
        return {}
    return {"subject": door_subjects.volume_subject(command), "places": list(names.values()), "name": title, "kb": size, "changed": changed,
            "owner": "docker", "inside": inside}


def night_copies(copies: list) -> dict:
    """{род: [каталоги копий харнеса, новейшие первыми]}: только целые, иначе «новейшие останутся» было бы неправдой."""
    kinds = {}
    for kind, mask in (("ночные", backup_age.OWN_COPY), ("перед выкатом", PRE_DEPLOY), ("перед обновлением", PRE_UPDATE)):
        named = [path for path in copies if fnmatch.fnmatchcase(os.path.basename(path), mask)
                 and copy_seal.taken_at(os.path.basename(path)) and os.path.isdir(path)]
        kinds[kind] = sorted(named, key=lambda path: copy_seal.taken_at(os.path.basename(path)), reverse=True)
        kinds[kind] = [path for path in kinds[kind] if ready(path)]
    return kinds


def ready(copy: str) -> bool:
    try:
        return backup_age.is_ready(Path(copy))
    except OSError:
        return False


def replaced(copies: list, keep: int, same_files: bool = True) -> list:
    """Копии, у которых не меньше keep целых новее. Целая — только с печатью: обрезанную без неё не узнать.

    same_files — новее считается лишь та, где есть каждый файл старой: ночи без дампа не заменяют последнюю с ним.
    """
    old, newer = [], []
    for path in copies:
        try:
            has = {name for name, size in copy_seal.files_of(Path(path)).items() if size}
            torn = {str(file.relative_to(path)).removesuffix(copy_seal.UNFINISHED)
                    for file in Path(path).rglob(f"*{copy_seal.UNFINISHED}") if file.lstat().st_size}
        except OSError:
            continue
        if sum(not same_files or has | torn <= other for other in newer) >= keep:
            old.append(path)
        if copy_seal.is_whole(Path(path)):
            newer.append(has)
    return old


def spare_copies(kinds: dict, keep: dict) -> dict:
    """{род: лишние копии}; пустых родов нет."""
    # Состав копии обновления меняется с версией пакета: файл прежней версии новее не повторится никогда.
    spare = {kind: replaced(copies, keep[kind], kind != "перед обновлением") for kind, copies in kinds.items()}
    updates = spare["перед обновлением"]
    try:
        # Копию, которую ждёт незаконченное обновление, не советовать: по ней вернутся правки хозяина.
        awaited = copy_seal.needed(Path(updates[0]).parent / "раскладка") if updates else set()
        spare["перед обновлением"] = [path for path in updates if os.path.basename(path) not in awaited]
    except (OSError, ValueError, KeyError, TypeError):
        spare["перед обновлением"] = []
    return {kind: copies for kind, copies in spare.items() if copies}


def still_extra(paths: list) -> bool:
    """Лишние ли эти копии и сейчас: за сутки до «Да» новейшие могли испортиться или уйти. Исчезнувшие не судятся."""
    left = {path for path in paths if os.path.lexists(path)}
    beside = [entry.path for folder in {os.path.dirname(path) for path in left} for entry in os.scandir(folder)]
    keep, _cleaned = disk_owners.copies_kept(disk_owners.load_rules(), config.из_файла(config.путь_harness_conf()))
    spare = spare_copies(night_copies(beside), keep)
    try:
        own = own_spots(Disk("/"), disk_owners.load_rules())
    except Unproven:
        return False
    return left <= {path for copies in spare.values() for path in copies if not claimed(path, own)}


def copies_offer(judge: Judge, walk: dict, kinds: dict, least_kb: float) -> list:
    """Старые копии харнеса одной кнопкой на точный список; дверь списка не отдаёт последнюю целую свежую."""
    keep, cleaned = disk_owners.copies_kept(judge.rules, judge.knobs)
    spare = {kind: [path for path in copies if not claimed(path, judge.evidence.own)]
             for kind, copies in spare_copies(kinds, keep).items()}
    old = {kind: copies for kind, copies in spare.items() if copies}
    paths = delete_list.canonical([path for copies in old.values() for path in copies])
    size = sum(total(walk, path)[0] for path in paths)
    if len(paths) < 2 or size < least_kb or judge.door.list_refusal(paths, paths, judge.roots, judge.knobs):
        return []
    counts = ", ".join(f"{kind} {len(copies)}" for kind, copies in old.items())
    left = "новейшие останутся: " + ", ".join(f"{kind} {cleaned[kind]}" for kind in old)
    return [{"subject": delete_list.subject_of(paths), "paths": paths, "places": paths, "name": f"старые копии харнеса ({counts})",
             "kb": size, "changed": max(total(walk, path)[1] for path in paths), "owner": disk_owners.COPIES,
             "fact": left, "inside": f"копий {len(paths)}, {left}"}]


def copied_twice(disk: Disk, owners: disk_owners.Owners, kinds: dict, now: float) -> bool:
    """Похоже ли, что базу копируют и продукт, и харнес: свежие дампы есть в обоих местах."""
    if not kinds["ночные"] or not glob.glob(f"{glob.escape(kinds['ночные'][0])}/db-*.dump"):
        return False
    names = [word for mask in DUMPS for word in ("-o", "-name", mask)][1:]
    return any(disk.query("find", place, "-maxdepth", "3", "-type", "f", "-mtime", "-2", "(", *names, ")", "-print", "-quit")
               for place in map(disk.root.__add__, owners.product_copies))


def docker_sizes() -> dict:
    """{вид: (КБ, сколько из них docker может вернуть)} по сводке docker; не ответил — пусто."""
    if not shutil.which("docker"):
        return {}
    sweep = neighbor.модуль("docker-sweep")
    try:
        rows = [json.loads(row) for row in docker_lines("system", "df", "--format", "{{json .}}")]
        return {row["Type"]: (sweep.to_bytes(row["Size"]) // 1024, sweep.to_bytes(row["Reclaimable"]) // 1024) for row in rows}
    except (Unproven, ValueError, KeyError):
        return {}


def endless_logs(disk: Disk) -> list:
    """[(контейнер, КБ журнала)] без предела max-size; чужой журнал без sudo не виден."""
    if not shutil.which("docker"):
        return []
    form = '{{if not (index .HostConfig.LogConfig.Config "max-size")}}{{.Name}}\t{{.LogPath}}{{end}}'
    try:
        ids = docker_lines("ps", "-aq")
        rows = [row.split("\t") for row in (docker_lines("inspect", "--format", form, *ids) if ids else ()) if "\t" in row]
    except Unproven:
        return []
    sizes = [(name.lstrip("/"), disk.query("stat", "-c", "%s", path) or b"0") for name, path in rows if path]
    return [(name, int(size) // 1024) for name, size in sizes]


def hints(disk: Disk, walk: dict, totals: dict, least_kb: float) -> list:
    """Крупное, на что кнопки нет: размер и что с ним сделать; решает владелец словами или смена копии."""
    sizes, found = docker_sizes(), []
    images, spare = sizes.get("Images", (0, 0))
    found.append(("образы docker", images, f"оставить работающий и два прежних, вернётся до {spare / 1048576:.1f} ГБ".replace(".", ",")))
    named = {owner: sum(total(walk, path)[0] for path in paths) for owner, paths in walk["named"].items()}
    found.append((disk_owners.DRAFTS, named[disk_owners.DRAFTS] + totals.get(disk_owners.DRAFTS, 0),
                  "убрать собранное, рабочие файлы не трогать"))
    found.append(("тома docker", sizes.get("Local Volumes", (0, 0))[0], f"это базы; без контейнера {len(walk['volumes'])} шт."))
    found.append(("журналы сессий", totals.get("журналы сессий", 0), "не удалять: сжать те, что старше 14 дней"))
    found.append((disk_owners.CACHES, named[disk_owners.CACHES] + totals.get(disk_owners.CACHES, 0),
                  "восстановятся сами, чищу без тебя"))
    found += [(owner, size + totals.get(owner, 0), "место проекта: решает его смена, кнопки нет")
              for owner, size in named.items() if owner.startswith(disk_owners.PROJECT_OWNER)]
    found += [(f"журнал контейнера {name}", size, "поставить предел max-size") for name, size in endless_logs(disk)]
    return [{"name": name, "kb": size, "advice": advice}
            for name, size, advice in sorted(found, key=lambda row: -row[1]) if size >= least_kb]


def used_kb(root: str) -> int:
    done = subprocess.run(["df", "-k", "--output=used", root], capture_output=True, text=True, timeout=30)
    words = done.stdout.split()
    return int(words[-1]) if words and words[-1].isdigit() else 0


def cache_offer(settings: dict) -> str:
    """Что вернёт выключенная чистка кэша сборки; включена или docker не ответил — пусто."""
    if settings.get("DOCKER_CACHE_SWEEP_ENABLED") == "1" or not shutil.which("docker"):
        return ""
    argv = [sys.executable, str(Path(__file__).resolve().parent / "docker-sweep.py"), "--кэш", "--оценка",
            "--предел-с", f"{DOCKER_LIMIT_S:g}", "--срок-ч", settings.get("DOCKER_CACHE_KEEP_H") or "168",
            "--оставить-гб", settings.get("DOCKER_CACHE_KEEP_GB") or "5"]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=DOCKER_LIMIT_S + 30)
    except subprocess.TimeoutExpired:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def build_report(disk: Disk, rules: dict, settings: dict, walk: dict, least_kb: float, now: float) -> dict:
    owners = disk_owners.Owners(rules, settings, disk.root)
    totals: dict = {}
    for path in walk["places"]:
        owner = owners.of(disk.logical(path))
        totals[owner] = totals.get(owner, 0) + total(walk, path)[0]
    kinds = night_copies([path for path in walk["places"] if owners.of(disk.logical(path)) == disk_owners.COPIES])
    extra, unproven = [], ""
    try:
        judge = Judge(disk, rules, Evidence(disk, rules), now)
        extra = [*volume_offers(disk, owners, judge, walk, least_kb), *copies_offer(judge, walk, kinds, least_kb)]
    except Unproven as err:
        judge = unproven = str(err)
    offers, kept = path_offers(disk, owners, judge, walk, least_kb)
    # С начала обхода, а не с готовности описи: измеренное первым к её концу уже могло смениться.
    offers = [{**offer, "since": walk["started"]} for offer in offers + extra]
    return {"when": now, "totals": totals, "offers": sorted(offers, key=lambda row: -row["kb"]),
            "kept": sorted(kept, key=lambda row: -row["kb"]), "unproven": unproven,
            "unseen_kb": max(0, used_kb(disk.root or "/") - sum(totals.values())),
            "volumes_unseen": sum(path not in walk["sizes"] for path in walk["volumes"].values()),
            "missed": len(walk["missed"]) + len(walk["queue"]), "root": bool(disk.sudo), "cache": cache_offer(settings), "hints": hints(disk, walk, totals, least_kb),
            "copied_twice": copied_twice(disk, owners, kinds, now),
            "tmp_kb": 0 if settings.get("TMP_SWEEP_ENABLED") == "1" else total(walk, f"{disk.root}/tmp")[0]}


# ── вход ──────────────────────────────────────────────────────────────────

def argument(name: str, default: float) -> float:
    return float(sys.argv[sys.argv.index(name) + 1]) if name in sys.argv else default


def on_stand(root: str) -> bool:
    """Конфиги не машины, а дерево — настоящий диск: проба уборки повела бы du по всему серверу."""
    home = config.корень_машины()
    ours = {f"{home}/install.conf", f"{home}/harness.conf"}
    return root == "/" and {config.путь_install_conf(), config.путь_harness_conf()} != ours


def survey(root: str) -> str:
    """Снять или продолжить опись; → строка журнала уборки."""
    if on_stand(root):
        return "конфиги стенда — настоящий диск не обхожу"
    settings = {**config.конфиг(config.путь_harness_conf()), **config.конфиг(), **disk_owners.docker_places()}
    rules = disk_owners.load_rules()
    seconds = argument("--предел-с", rules["предел_с"])
    limits = Limits(seconds, min(rules["предел_места_с"], seconds / 3),
                    argument("--нагрузка-до", rules["нагрузка_на_ядро"]),
                    argument("--порог-мб", rules["порог_гб"] * 1024) * 1024)
    file, now = Path(config.log_dir()) / disk_owners.STATE, time.time()
    state = disk_owners.read_json(file, {})
    walk, ready = state.get("walk"), state.get("report")
    if not walk and ready and now - ready["when"] < rules["раз_в_ч"] * disk_owners.HOUR:
        return "опись свежая"
    if server_busy(limits.load):
        return "сервер занят — продолжу в следующий раз"
    disk = Disk(root)
    # На стенде корень диска — дерево: пути настроек читаются от него же.
    settings = {key: value.replace(f"{disk.root}/", "/") for key, value in settings.items()}
    if not walk:
        walk = state["walk"] = new_walk(disk, rules, settings, now)
    owners = disk_owners.Owners(rules, settings, disk.root)

    def deepen() -> bool:
        drill(disk, walk, rules, owners, now)
        return bool(walk["queue"])

    stopped = advance(disk, walk, limits, lambda: disk_owners.write_json(file, state), deepen)
    if stopped and now - walk["started"] < rules["ход_дней"] * disk_owners.DAY:
        return f"{stopped}: измерено {len(walk['sizes'])}, осталось {len(walk['queue'])} — продолжу с этого места"
    state = {"report": build_report(disk, rules, settings, walk, limits.least_kb, time.time())}
    disk_owners.write_json(file, state)
    report = state["report"]
    return f"опись готова: советов {len(report['offers'])}, не измерено мест {report['missed']}"


def show() -> int:
    report = disk_owners.report_of(Path(config.log_dir()))
    if not report:
        print("опись ещё не снята")
        return 0
    for owner, size in sorted(report["totals"].items(), key=lambda row: -row[1]):
        print(f"{owner}\t{size // 1024}")
    print(f"не видно\t{report['unseen_kb'] // 1024}")
    for row in report["offers"]:
        print(f"совет: {row['name']}\t{row['kb'] // 1024}\t{row['inside']}")
    for row in report["kept"]:
        print(f"не советую: {row['name']}\t{row['kb'] // 1024}\t{row['why']}")
    return 0


def go_binaries(folder: str) -> list:
    """[(путь, байт)] собранного Go: метка сборки в начале файла. Просто ELF мало — так выглядят и программы из .venv."""
    found = []
    for parent, _folders, names in os.walk(folder):
        for path in (os.path.join(parent, name) for name in names):
            if os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) < GO_LEAST:
                continue
            try:
                with open(path, "rb") as file:
                    head = file.read(4096)
            except OSError:
                continue
            if head.startswith(b"\x7fELF") and b"Go\0\0" in head:
                found.append((path, os.path.getsize(path)))
    return sorted(found)


def idle_go(folder: str) -> int:
    """Напечатать собранное Go, которым никто не пользуется; занятое и непроверенное — в stderr с причиной."""
    folder = os.path.realpath(folder)
    try:
        evidence = Evidence(Disk("/"), disk_owners.load_rules())
    except Unproven as err:
        print(f"не предлагаю ничего: {err}", file=sys.stderr)
        return 1
    # Служба называет и рабочий каталог, а программу в нём — относительным путём.
    homes = [place for place in evidence.named if disk_owners.inside(place, folder)]
    for path, size in go_binaries(folder):
        held = evidence.user_of(path) or ("каталог назван в настройках служб"
                                          if any(disk_owners.inside(path, home) for home in homes) else "")
        if held:
            print(f"не предлагаю {path}: {held}", file=sys.stderr)
        else:
            print(f"{path}\t{size // 1048576}")
    return 0


def main() -> int:
    if "--собранное-go" in sys.argv[:-1]:
        return idle_go(sys.argv[sys.argv.index("--собранное-go") + 1])
    if "--показать" in sys.argv:
        return show()
    if "--обход" in sys.argv:
        root = sys.argv[sys.argv.index("--корень") + 1] if "--корень" in sys.argv else "/"
        print(f"опись диска: {survey(root)}")
        return 0
    print("ключи: --обход [--предел-с N] [--нагрузка-до X] [--порог-мб N] [--корень P] | --показать | --собранное-go <каталог>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
