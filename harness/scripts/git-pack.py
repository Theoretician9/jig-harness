#!/usr/bin/env python3
"""Упаковка неупакованных объектов git без потери хотя бы одного из них.

    python3 scripts/git-pack.py                       # замер: сколько неупакованного и можно ли сейчас
    python3 scripts/git-pack.py --упаковать           # проход под условиями
    python3 scripts/git-pack.py --упаковать --минут 180   # то же со своим пределом времени

Повод — размер неупакованного (GIT_PACK_MIN_MB), а не время суток. Проход уступает пачке очереди
слияния и поезду: видит их ход — снимает свой git и выходит; следующий проход продолжит.

Почему перечень объектов свой, а не `git repack`: repack собирает только достижимое, а на
недостижимых объектах держатся работы оборванных помощников. Сюда входит каждый мелкий файл
каталога объектов, есть на него ссылка или нет.

Порядок одной порции: упаковка собирается в стороне (GIT_OBJECT_DIRECTORY), там же проверяется
`git verify-pack` и сверяется с перечнем; только потом переезжает в objects/pack, индекс последним.
Убираются мелкие файлы ровно этой порции. `git prune-packed` не годится: он верит любой упаковке
хранилища, и испортившаяся прежняя стоила бы единственной целой копии. Обрыв в любом месте
оставляет либо мелкий файл, либо проверенную упаковку, либо оба; оставшееся упакует следующий проход.

Коды: 0 — проход состоялся (в том числе «рано» и «уступил»), 1 — сбой, 3 — не основное дерево.
"""
from __future__ import annotations

import argparse
import fcntl
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import branch_flow  # noqa: E402
import config  # noqa: E402
import events  # noqa: E402
import git_env  # noqa: E402
import server_turn  # noqa: E402
from roots import project_root  # noqa: E402

ROOT = project_root(HERE.parent)

SRC = "scripts/git-pack.py"
NOT_MAIN_TREE = 3
MB = 1024 * 1024
FAN_DIR, LOOSE_NAME = re.compile(r"[0-9a-f]{2}"), re.compile(r"[0-9a-f]{38}|[0-9a-f]{62}")
STAGING = "harness-pack-staging"
# Заход поезда раз в 5 минут берёт свой замок и тогда, когда ехать нечего: ходом считается замок,
# который держат дольше этого срока.
TRAIN_TICK_SEC = 30
POLL_SEC = 0.5
WAIT_MAX_HOURS = 24
# Упаковку пишем на диск до того, как уберём мелкие файлы, что бы ни стояло в настройках хранилища.
GIT = ("git", "-c", "core.fsync=pack,pack-metadata", "-c", "core.fsyncMethod=fsync", "-c", "pack.packSizeLimit=0",
       "-c", "pack.threads=1")


class Stop(Exception):
    """Проход уступает: причина — словами."""


class Broken(Exception):
    """Упаковка или git подвели: мелкие файлы остаются на месте."""


@dataclass
class Loose:
    oid: str
    size: int
    mtime: float


@dataclass
class Pass:
    git_dir: Path
    log_dir: Path
    batch_bytes: int
    load_max: float
    deadline: float
    train_since: float | None = None

    @property
    def objects(self) -> Path:
        return self.git_dir / "objects"

    @property
    def waiting(self) -> Path:
        """Метка: повод есть с этого времени, а ни одной порции с тех пор не собрано."""
        return self.log_dir / "git-pack.waiting"

    def postponed(self, reason: str) -> None:
        """Отсрочка — не сбой, пока не затянулась: дольше WAIT_MAX_HOURS о ней узнаёт смена."""
        if not self.waiting.exists():
            self.waiting.touch()
        hours = (time.time() - self.waiting.stat().st_mtime) / 3600
        if hours > WAIT_MAX_HOURS:
            raise Broken(f"упаковка откладывается {hours:.0f} ч подряд: {reason}")

    def busy(self) -> str:
        """Чей ход идёт прямо сейчас; пусто — ничей."""
        if (self.log_dir / "merge-queue" / branch_flow.PACK_MARK).exists() or \
                server_turn.holders(self.log_dir, server_turn.PACK):
            return "идёт пачка очереди слияния"
        if server_turn.holders(self.log_dir, server_turn.TRAIN):
            return "идёт поезд"
        if not any(server_turn.holders(self.log_dir, name) for name in branch_flow.RELEASE_LOCKS):
            self.train_since = None
            return ""
        self.train_since = self.train_since or time.monotonic()
        return "идёт поезд" if time.monotonic() - self.train_since >= TRAIN_TICK_SEC else ""

    def check_turn(self) -> None:
        if reason := self.busy():
            raise Stop(reason)
        if time.monotonic() >= self.deadline:
            raise Stop("вышел предел времени")

    def check_start(self) -> None:
        """Порцию начинаем, только когда точно ничей ход: короткий заход поезда пережидаем."""
        self.check_turn()
        while self.train_since is not None:
            time.sleep(POLL_SEC)
            self.check_turn()
        load = load_per_core()
        if load > self.load_max:
            raise Stop(f"нагрузка {load:.1f} на ядро выше {self.load_max:g}")

    def git(self, *args: str, given: str = "", staging: Path | None = None) -> str:
        """Свой git: под присмотром хода и предела; уступая, снимается целиком."""
        env = {key: value for key, value in git_env.without_place().items()
               if key not in ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
        if staging:
            env.update(GIT_OBJECT_DIRECTORY=str(staging), GIT_ALTERNATE_OBJECT_DIRECTORIES=str(self.objects))
        with tempfile.TemporaryFile("w+") as stdin, tempfile.TemporaryFile("w+") as out, \
                tempfile.TemporaryFile("w+") as err:
            stdin.write(given)
            stdin.seek(0)
            child = subprocess.Popen([*GIT, f"--git-dir={self.git_dir}", *args], stdin=stdin, stdout=out,
                                     stderr=err, env=env, start_new_session=True)
            try:
                while True:
                    try:
                        child.wait(POLL_SEC)
                        break
                    except subprocess.TimeoutExpired:
                        self.check_turn()
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
            out.seek(0)
            err.seek(0)
            if child.returncode:
                raise Broken(f"git {args[0]}: код {child.returncode}: {err.read().strip()[:500]}")
            return out.read()


def load_per_core() -> float:
    source = os.environ.get("GIT_PACK_LOADAVG") or "/proc/loadavg"
    return float(Path(source).read_text(encoding="ascii").split()[0]) / (os.cpu_count() or 1)


def loose_objects(objects: Path) -> list[Loose]:
    """Все мелкие файлы объектов, от старых к новым: соседние по времени версии одного файла
    попадают в одну порцию и сжимаются друг о друга."""
    found = []
    for fan in os.scandir(objects):
        if not FAN_DIR.fullmatch(fan.name):
            continue
        for entry in os.scandir(fan.path):
            if LOOSE_NAME.fullmatch(entry.name):
                stat = entry.stat()
                found.append(Loose(fan.name + entry.name, stat.st_size, stat.st_mtime))
    return sorted(found, key=lambda item: item.mtime)


def batches(loose: list[Loose], limit: int) -> list[list[Loose]]:
    out, size = [], 0
    for item in loose:
        if not out or size + item.size > limit:
            out.append([])
            size = 0
        out[-1].append(item)
        size += item.size
    return out


def sync_dir(folder: Path) -> None:
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def build_pack(run: Pass, batch: list[Loose], staging: Path) -> list[Path]:
    """Собрать и проверить упаковку в стороне; вернуть её файлы, индекс последним."""
    (staging / "pack").mkdir()
    wanted = {item.oid for item in batch}
    name = run.git("pack-objects", "-q", "--window-memory=256m", str(staging / "pack" / "pack"),
                   given="".join(f"{oid}\n" for oid in sorted(wanted)), staging=staging).split()
    if len(name) != 1:
        raise Broken(f"pack-objects собрал упаковок: {len(name)}, ждали одну")
    index = staging / "pack" / f"pack-{name[0]}.idx"
    listed = run.git("verify-pack", "-v", str(index), staging=staging)
    packed = {line.split(" ", 1)[0] for line in listed.splitlines()}
    if missing := wanted - packed:
        raise Broken(f"в упаковке нет объектов: {len(missing)}, первый {min(missing)}")
    return [path for path in index.parent.glob(f"{index.stem}.*") if path != index] + [index]


def pack_batch(run: Pass, batch: list[Loose]) -> None:
    home = run.git_dir / STAGING
    with tempfile.TemporaryDirectory(dir=home) as staging:
        files = build_pack(run, batch, Path(staging))
        for path in files:
            os.rename(path, run.objects / "pack" / path.name)
        sync_dir(run.objects / "pack")
    for item in batch:
        (run.objects / item.oid[:2] / item.oid[2:]).unlink(missing_ok=True)
    run.waiting.unlink(missing_ok=True)


def pack_all(run: Pass) -> str:
    """Все порции подряд; возврат — почему кончили."""
    home = run.git_dir / STAGING
    home.mkdir(exist_ok=True)
    for left in home.iterdir():       # недособранное оборванным проходом: мелкие файлы ещё на месте
        shutil.rmtree(left)
    try:
        for number, batch in enumerate(batches(loose_objects(run.objects), run.batch_bytes), 1):
            run.check_start()
            size = sum(item.size for item in batch)
            if shutil.disk_usage(run.objects).free < 2 * size:
                raise Broken(f"на диске меньше {2 * size // MB} МБ: порцию негде собрать")
            started = time.monotonic()
            pack_batch(run, batch)
            seconds = round(time.monotonic() - started, 1)
            print(f"порция {number}: объектов {len(batch)}, {size // MB} МБ, {seconds} с")
            events.emit(SRC, "git-pack.batch", "ok", journal="git-pack",
                        data={"порция": number, "объектов": len(batch), "мб": size // MB, "секунд": seconds})
    except Stop as stop:
        run.postponed(str(stop))
        return str(stop)
    return "упаковано всё"


def total_mb(loose: list[Loose]) -> int:
    return sum(item.size for item in loose) // MB


def work(args: argparse.Namespace) -> int:
    git_dir = args.repo / ".git"
    if not git_dir.is_dir():
        print(f"{args.repo} — не основное дерево: упаковывает только оно", file=sys.stderr)
        return NOT_MAIN_TREE
    if (git_dir / "objects/info/alternates").exists():
        raise Broken("хранилище занимает объекты у чужого: проверить чужие упаковки нельзя")
    values = config.конфиг(config.путь_harness_conf())

    def number(key: str) -> float:
        return float(values.get(key) or config.sample_value(key))

    log_dir = Path(events.log_dir())
    run = Pass(git_dir, log_dir, int(number("GIT_PACK_BATCH_MB") * MB), number("GIT_PACK_LOAD_MAX_PER_CPU"),
               time.monotonic() + 60 * (args.minutes or number("GIT_PACK_MAX_MIN")))
    lock = open(log_dir / "git-pack.lock", "a", encoding="utf-8")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("проход уже идёт")
        return 0
    loose = loose_objects(run.objects)
    before, threshold = total_mb(loose), number("GIT_PACK_MIN_MB")
    print(f"неупакованного: {len(loose)} объектов, {before} МБ, повод — от {threshold:g} МБ")
    if args.apply and before < threshold:
        run.waiting.unlink(missing_ok=True)
        return 0
    try:
        run.check_start()
    except Stop as stop:
        print(f"не сейчас: {stop}")
        if args.apply:
            run.postponed(str(stop))
        return 0
    if not args.apply:
        return 0
    why = pack_all(run)
    after = total_mb(loose_objects(run.objects))
    print(f"итог: {why}; неупакованного было {before} МБ, стало {after} МБ")
    events.emit(SRC, "git-pack.pass", "ok", journal="git-pack",
                data={"итог": why, "было_мб": before, "стало_мб": after})
    return 0


def be_background() -> None:
    """Процессор и диск — последними в очереди; дети наследуют."""
    os.nice(19)
    subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], check=True)


def guarded(args: argparse.Namespace) -> int:
    try:
        return work(args)
    except Broken as fault:
        print(f"СБОЙ: {fault}; мелкие файлы без проверенной упаковки не тронуты", file=sys.stderr)
        return 1


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=ROOT, help="основное дерево хранилища")
    parser.add_argument("--упаковать", dest="apply", action="store_true")
    parser.add_argument("--минут", dest="minutes", type=float, help="предел этого прохода вместо GIT_PACK_MAX_MIN")
    args = parser.parse_args(argv)
    be_background()
    # Снятие по сигналу — тот же выход, что и уступка: свой git гасится, недособранное убирается.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    if not args.apply:
        return guarded(args)
    return events.run(SRC, lambda: guarded(args), journal="git-pack", name="git-pack", heartbeat="git-pack")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
