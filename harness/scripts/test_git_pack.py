#!/usr/bin/env python3
"""Проба упаковки git (scripts/git-pack.py): ни один объект не пропадает, даже если проход оборвать.

Стенд свой: хранилище во временном каталоге, второе рабочее дерево, объекты четырёх судеб —
достижимые, ничьи, только из индекса дерева, только из reflog, — свой каталог журналов и своя
нагрузка. Живое хранилище не трогается. Обрывы ставит подставной git в PATH: он зовёт настоящий
и в назначенный миг убивает проход, портит упаковку или зависает.

    python3 scripts/test_git_pack.py [--случай <имя>]
Последняя строка: «УПАКОВКА GIT: случаев N, неудач F».
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
from stand import git_with  # noqa: E402

SCRIPT = HERE / "git-pack.py"
REAL_GIT = shutil.which("git")
ALLOWED = {"pack-objects", "verify-pack"}
git = git_with(config=("user.name=t", "user.email=t@t", "gc.auto=0", "core.hooksPath=/dev/null"))
FAILED: list[str] = []

# STEP — имя команды git, DEED — что сделать: до неё (stall, mark) или после (kill, spoil);
# lose — отдать настоящему git перечень без последнего объекта.
SHIM = """#!/usr/bin/env bash
for word in "$@"; do case "$word" in pack-objects|verify-pack|prune-packed|gc|prune|repack) step=$word; break;; esac; done
echo "${step:-$*}" >> "$SHIM_LOG"
if [ "$step" = "$STEP" ]; then case "$DEED" in
    stall) sleep 60;;
    mark) mkdir -p "$HARNESS_LOG_DIR/merge-queue"; echo '{}' > "$HARNESS_LOG_DIR/merge-queue/пачка-идёт.json"; sleep 60; echo дождался >> "$SHIM_LOG";;
esac; fi
if [ "$step/$DEED" = "$STEP/lose" ]; then head -n -1 | "%s" "$@"; else "%s" "$@"; fi; code=$?
if [ "$step" = "$STEP" ]; then case "$DEED" in
    kill) kill -9 "$PPID";;
    spoil) for pack in "$GIT_OBJECT_DIRECTORY"/pack/*.pack; do chmod u+w "$pack"; printf 'XXXX' | dd of="$pack" bs=1 seek=40 conv=notrunc 2> /dev/null; done;;
esac; fi
exit $code
""" % (REAL_GIT, REAL_GIT)


def check(name: str, wanted, got) -> None:
    good = wanted == got
    print(f"  {'ок   ' if good else 'ПЛОХО'} {name}" + ("" if good else f": ждали {wanted!r}, вышло {got!r}"))
    if not good:
        FAILED.append(name)


def real_git(repo: Path, *args: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run([REAL_GIT, "-C", str(repo), *args], capture_output=True, **kwargs)


class Stand:
    def __init__(self, tmp: Path) -> None:
        self.repo, self.tree, self.log = tmp / "repo", tmp / "tree", tmp / "log"
        self.bin, self.conf, self.load = tmp / "bin", tmp / "harness.conf", tmp / "loadavg"
        for folder in (self.repo, self.log / ".events/runs", self.bin, tmp / "beat"):
            folder.mkdir(parents=True)
        (self.bin / "git").write_text(SHIM, encoding="utf-8")
        (self.bin / "git").chmod(0o755)
        self.conf.write_text('GIT_PACK_MIN_MB="0"\nGIT_PACK_BATCH_MB="0.01"\nGIT_PACK_MAX_MIN="5"\n'
                             'GIT_PACK_LOAD_MAX_PER_CPU="2.0"\n', encoding="utf-8")
        self.set_load("0.10")
        self.env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "HARNESS_LOG_DIR": str(self.log),
                    "LOG_DIR": str(self.log), "HEARTBEAT_DIR": str(tmp / "beat"), "HARNESS_CONF": str(self.conf),
                    "GIT_PACK_LOADAVG": str(self.load), "SHIM_LOG": str(tmp / "shim.log"), "STEP": "-", "DEED": "-"}
        self.fates = self.fill()

    def set_load(self, value: str) -> None:
        self.load.write_text(f"{value} 0.10 0.10 1/100 1\n", encoding="ascii")

    def fill(self) -> dict:
        repo, tree = self.repo, self.tree
        git(repo, "init", "-q", "-b", "master")
        self.commit("старое")
        for number in range(12):
            self.commit(f"правка {number}")
        twin = git(repo, "rev-parse", "HEAD:a.txt").strip()
        # Одна упаковка уже есть, и её объект лежит ещё и мелким файлом.
        real_git(repo, "pack-objects", "-q", ".git/objects/pack/pack", input=f"{twin}\n".encode(), check=True)
        self.commit("потеряна")
        lost = git(repo, "rev-parse", "HEAD").strip()
        git(repo, "reset", "-q", "--hard", "HEAD~1")
        git(repo, "worktree", "add", "-q", "-b", "side", str(tree))
        (tree / "staged.txt").write_text("только в индексе дерева\n" * 40, encoding="utf-8")
        git(tree, "add", "staged.txt")
        nobody = real_git(repo, "hash-object", "-w", "--stdin", input=b"nobody\n" * 50, check=True).stdout.decode().strip()
        (repo / ".git/objects/49").mkdir(exist_ok=True)
        (repo / ".git/objects/49/tmp_obj_probe").write_bytes(b"x")
        return {"двойник": twin, "reflog": lost, "ничей": nobody,
                "индекс дерева": git(tree, "rev-parse", ":staged.txt").strip()}

    def commit(self, word: str) -> None:
        lines = (f"{word} {n} {hashlib.sha1(f'{word}{n}'.encode()).hexdigest()}\n" for n in range(60))
        (self.repo / "a.txt").write_text("".join(lines), encoding="utf-8")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", word)

    def content(self) -> tuple:
        """(число объектов, хэш содержимого всех разом): совпали — не пропал и не изменился ни один."""
        names = real_git(self.repo, "cat-file", "--batch-all-objects", "--batch-check", check=True).stdout
        whole = real_git(self.repo, "cat-file", "--batch-all-objects", "--batch", check=True).stdout
        return names.count(b"\n"), hashlib.sha256(whole).hexdigest()

    def loose(self) -> int:
        return sum(1 for path in (self.repo / ".git/objects").glob("??/*") if len(path.name) == 38)

    def packs(self) -> int:
        return len(list((self.repo / ".git/objects/pack").glob("*.idx")))

    def state(self) -> tuple:
        """Всё, что обязан сохранить неудавшийся проход."""
        return self.content(), self.loose(), self.packs()

    def run(self, *args: str, step: str = "-", deed: str = "-", repo: Path | None = None):
        command = [sys.executable, str(SCRIPT), "--repo", str(repo or self.repo), *(args or ("--упаковать",))]
        return subprocess.run(command, env={**self.env, "STEP": step, "DEED": deed}, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=200)

    def steps(self) -> set:
        """Команды git прохода; чтение истории журналом событий (чья сейчас задача) — не его."""
        calls = Path(self.env["SHIM_LOG"]).read_text(encoding="utf-8").splitlines()
        return {call for call in calls if not call.startswith(f"-C {ROOT} log ")}


def case_nothing_lost(s: Stand) -> None:
    before = s.content()
    unreachable = git(s.repo, "fsck", "--unreachable", "--no-reflogs", "--connectivity-only")
    check("стенд: ничей и reflog недостижимы", (True, True),
          (s.fates["ничей"] in unreachable, s.fates["reflog"] in unreachable))
    done = s.run()
    check("код 0", (0, ""), (done.returncode, done.stderr))
    check("перечень и содержимое всех объектов прежние", before, s.content())
    check("мелких файлов не осталось", 0, s.loose())
    check("порций несколько", True, s.packs() > 2)
    for fate, oid in s.fates.items():
        check(f"цел объект: {fate}", 0, real_git(s.repo, "cat-file", "-e", oid).returncode)
    check("чужой недописанный файл не тронут", True, (s.repo / ".git/objects/49/tmp_obj_probe").exists())
    check("из git зовётся только разрешённое", ALLOWED, s.steps())
    check("хранилище здорово", 0, real_git(s.repo, "fsck", "--full").returncode)


def case_killed(s: Stand) -> None:
    before = s.content()
    for step, deed in (("pack-objects", "kill"), ("verify-pack", "kill")):
        done = s.run(step=step, deed=deed)
        check(f"{step}/{deed}: проход убит", -signal.SIGKILL, done.returncode)
        check(f"{step}/{deed}: все объекты целы", before, s.content())
    # Обрыв посреди уборки: упаковка на месте, часть мелких файлов ещё не убрана.
    objects = s.repo / ".git/objects"
    spare = {path: path.read_bytes() for path in objects.glob("??/*") if len(path.name) == 38}
    s.run()
    for path in sorted(spare)[::2]:
        path.write_bytes(spare[path])
    check("обрыв посреди уборки: все объекты целы", before, s.content())
    check("следующий проход доделал", (0, 0), (s.run().returncode, s.loose()))
    check("после него всё цело", before, s.content())
    check("недособранное убрано", [], list((s.repo / ".git/harness-pack-staging").iterdir()))


def case_bad_new_pack(s: Stand) -> None:
    before = s.state()
    done = s.run(step="pack-objects", deed="spoil")
    check("испорченная новая упаковка: код 1", 1, done.returncode)
    check("в хранилище не попала, мелкие файлы на месте", before, s.state())


def case_short_new_pack(s: Stand) -> None:
    before = s.state()
    check("недобранная упаковка: код 1", 1, s.run(step="pack-objects", deed="lose").returncode)
    check("и она в хранилище не попала", before, s.state())


def case_bad_old_pack(s: Stand) -> None:
    """Прежняя упаковка испортилась уже после удачного прохода, объект вернули мелким файлом: он —
    единственная целая копия, и убрать его можно только под свою проверенную упаковку."""
    twin = s.fates["двойник"]
    spare = s.repo / ".git/objects" / twin[:2] / twin[2:]
    whole = spare.read_bytes()
    old = next((s.repo / ".git/objects/pack").glob("*.pack"))
    s.run()
    for pack in (s.repo / ".git/objects/pack").glob("*.pack"):
        listed = real_git(s.repo, "verify-pack", "-v", str(pack.with_suffix(".idx"))).stdout.decode()
        if pack != old and twin in listed:       # вторая целая копия скрыла бы потерю
            for part in pack.parent.glob(f"{pack.stem}.*"):
                part.unlink()
    old.chmod(0o644)
    raw = bytearray(old.read_bytes())
    raw[len(raw) // 2] ^= 0xFF                   # размер и контрольная сумма в хвосте прежние
    old.write_bytes(raw)
    spare.parent.mkdir(exist_ok=True)
    spare.write_bytes(whole)
    s.run()
    read = real_git(s.repo, "cat-file", "blob", twin)
    check("испорченная прежняя упаковка: объект читается", (0, True), (read.returncode, bool(read.stdout)))


def case_waits_too_long(s: Stand) -> None:
    s.set_load("99999.0")
    check("первая отсрочка: код 0", 0, s.run().returncode)
    since = s.log / "git-pack.waiting"
    if since.exists():
        os.utime(since, (time.time() - 25 * 3600,) * 2)
    done = s.run()
    check("откладывается дольше суток: код 1 и причина", (1, True), (done.returncode, "нагрузка" in done.stderr))
    s.set_load("0.10")
    check("порция собрана: код 0 и отсчёт снят", (0, False), (s.run().returncode, since.exists()))


def untouched(s: Stand, name: str, word: str, *args: str, code: int = 0, **kwargs) -> None:
    before = s.loose(), s.packs()
    done = s.run(*args, **kwargs)
    check(f"{name}: код и причина", (code, True), (done.returncode, word in done.stdout + done.stderr))
    check(f"{name}: хранилище прежнее", before, (s.loose(), s.packs()))


def case_waits_for_turn(s: Stand) -> None:
    mark = s.log / "merge-queue" / "пачка-идёт.json"
    mark.parent.mkdir()
    mark.write_text("{}", encoding="utf-8")
    untouched(s, "идёт пачка", "пачка")
    mark.unlink()
    for name in ("server-turn-train.lock", "release-train-day.lock"):
        with open(s.log / name, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            untouched(s, name, "поезд")
    s.set_load("99999.0")
    untouched(s, "высокая нагрузка", "нагрузка")
    s.set_load("0.10")
    s.conf.write_text(s.conf.read_text(encoding="utf-8").replace('MIN_MB="0"', 'MIN_MB="500"'), encoding="utf-8")
    untouched(s, "мало неупакованного", "повод")


def case_short_train_tick(s: Stand) -> None:
    holder = subprocess.Popen(["flock", str(s.log / "release-train-day.lock"), "sleep", "3"])
    time.sleep(1)
    done = s.run()
    holder.wait()
    check("пустой заход поезда пережидается", (0, 0), (done.returncode, s.loose()))


def case_yields_midway(s: Stand) -> None:
    before = s.state()
    done = s.run(step="pack-objects", deed="mark")
    check("пачка посреди порции: код и причина", (0, True), (done.returncode, "пачка" in done.stdout))
    # Не по часам: под nice 19 на занятой машине один запуск идёт дольше любого порога.
    check("уступил, не дожидаясь своего git", False, "дождался" in s.steps())
    check("все объекты и мелкие файлы целы", before, s.state())
    (s.log / "merge-queue" / "пачка-идёт.json").unlink()
    done = s.run("--упаковать", "--минут", "0.2", step="pack-objects", deed="stall")
    check("предел времени снимает зависшее", (0, True), (done.returncode, "предел" in done.stdout))
    check("и после предела всё цело", before, s.state())


def case_refusals(s: Stand) -> None:
    untouched(s, "без ключа --упаковать", "неупакованного", "--минут", "1")
    untouched(s, "дерево помощника", "не основное", code=3, repo=s.tree)


def case_switched_off(_: Stand) -> None:
    library = yaml.safe_load((ROOT / "harness/config/process-library.yaml").read_text(encoding="utf-8"))
    sample = config.из_файла(str(ROOT / "harness/config/harness.conf"))
    check("крон ставится только по ключу, ключ в образце пуст", ("GIT_PACK_ENABLED", ""),
          (library["процессы"]["git-pack"]["если_задан"], sample.get("GIT_PACK_ENABLED")))


CASES = {name[5:].replace("_", "-"): body for name, body in list(globals().items()) if name.startswith("case_")}


def main(argv: list) -> int:
    chosen = [argv[argv.index("--случай") + 1]] if "--случай" in argv else list(CASES)
    for name in chosen:
        print(f"── {name}")
        with tempfile.TemporaryDirectory(prefix="git-pack-probe-") as tmp:
            try:
                CASES[name](Stand(Path(tmp)))
            except Exception as fault:  # noqa: BLE001 — упавший случай не должен скрыть остальные
                check(f"{name}: случай дошёл до конца", "", repr(fault))
    print(f"УПАКОВКА GIT: случаев {len(chosen)}, неудач {len(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
