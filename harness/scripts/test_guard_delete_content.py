#!/usr/bin/env python3
"""test_guard_delete_content.py — сторож команд: «Да» на удаление относится к тому содержимому, о котором спросили.

Сторож и дверь protected-delete.py судят перемену после вопроса одним кодом (scripts/lib/delete_consent.py). Здесь — сторона сторожа: файл, переписанный после вопроса, по прежнему «Да» не
стирается ни одним глаголом, отказ называет причину и законную дорогу.

Сторожу подаётся ТЕКСТ команды: ни одна команда удаления не исполняется. Файлы, конфиги и журналы согласий —
свой временный каталог; боевые журналы и секреты не читаются.

    python3 scripts/test_guard_delete_content.py [--случай <имя>]...
Случаи: файл две-просьбы каталог жёсткие ссылка глаголы имя чужое ошибка срок.
Код возврата: 0 — «падений 0», 1 — красная.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_protected_delete_word as base  # noqa: E402

GUARD = HERE / "hooks" / "guard_bash.py"
WHY = "HARNESS_DATA_DELETE_WHY='слово владельца'"
CHANGED, ROAD = "изменён после вопроса", "protected-delete.py --спросить"
ROOT_ROAD, DOOR_ROAD = "sudo python3 scripts/protected-delete.py <", ": python3 scripts/protected-delete.py <"
PASS, DENY = 0, 2
check = base.check
# Срок суда — как у живого хука (.claude/settings.json): при своих 10 с сторож на занятой машине не
# успевает, и проба краснела бы от нагрузки.
GUARD_RUNNER = base.CARRIER_RUNNER.split("sys.argv = spec")[0] + """
import importlib.util
found = importlib.util.spec_from_file_location("guard_bash", spec["guard"])
guard = importlib.util.module_from_spec(found)
found.loader.exec_module(guard)
guard.СРОК_СУДА_СЕК = 24
sys.exit(guard.main())
"""


class Stand(base.Door):
    """Стенд с корнем PROTECTED_PATHS: в его имени нет data и secrets, судит правило по пути."""

    def __init__(self, yard: Path, name: str) -> None:
        super().__init__(yard, name)
        self.root = self.dir / "chuzhoj"
        self.root.mkdir()
        with (self.dir / "harness.conf").open("a", encoding="utf-8") as fh:
            fh.write(f'PROTECTED_PATHS="{self.root}"\n')

    def put(self, name: str, text: str = "прежнее") -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def guard(self, command: str, runner: str = GUARD_RUNNER) -> tuple[int, str]:
        spec = dict(self.carrier, guard=str(GUARD))
        call = json.dumps({"tool_name": "Bash", "cwd": str(self.dir), "tool_input": {"command": command}})
        done = subprocess.run([sys.executable, "-c", runner, json.dumps(spec, ensure_ascii=False)],
                              input=call, capture_output=True, text=True, env=self.env, cwd=self.dir, timeout=120)
        return done.returncode, done.stderr

    def rm(self, target: Path) -> tuple[int, str]:
        return self.guard(f"{WHY} rm -rf {target}")


def later() -> None:
    """Метки журнала — до секунды: перемена видна, когда следующая секунда уже началась."""
    time.sleep(1.1)


def rewrite_keeping_date(path: Path, text: str = "дописано после «Да»") -> None:
    before = path.stat()
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def refused(name: str, got: tuple[int, str], *signs: str) -> None:
    code, said = got
    check(name, (DENY, []), (code, [sign for sign in signs if sign not in said]))


def case_file(yard: Path) -> None:
    s = Stand(yard, "file")
    same, other = s.put("same.db"), s.put("other.db")
    s.yes(same)
    s.yes(other)
    later()
    check("файл не менялся: проходит", PASS, s.rm(same)[0])
    rewrite_keeping_date(other)
    refused("файл переписан, дата возвращена: отказ с причиной и дорогой", s.rm(other), CHANGED, ROAD)
    s.yes(other)
    check("новый вопрос и новое «Да»: проходит", PASS, s.rm(other)[0])
    gone = s.put("gone.db")
    s.yes(gone)
    gone.unlink()
    check("цели уже нет: стирать нечего, проходит", PASS, s.rm(gone)[0])


def case_two_questions(yard: Path) -> None:
    s = Stand(yard, "two")
    target = s.put("two.db")
    s.yes(target)
    later()
    rewrite_keeping_date(target)
    s.ask(target, ago_s=0)
    refused("«Да» на старом из двух вопросов, перемена между ними: отказ", s.rm(target), CHANGED)
    s = Stand(yard, "pressed-late")
    target = s.put("late.db")
    s.yes(target)
    buttons = s.log / "consent-buttons.jsonl"
    asked_ts = json.loads(buttons.read_text(encoding="utf-8"))["ts"]
    later()
    rewrite_keeping_date(target)
    later()
    buttons.write_text(buttons.read_text(encoding="utf-8").replace(asked_ts, base.now_iso()), encoding="utf-8")
    refused("переписан между вопросом и нажатием: отказ", s.rm(target), CHANGED)
    s = Stand(yard, "orphan")
    target = s.put("orphan.db")
    s.yes(target)
    requests = s.log / "consent-requests.jsonl"
    requests.write_text(requests.read_text(encoding="utf-8").replace('"nonce": "n', '"nonce": "x'), encoding="utf-8")
    refused("просьбы под этим «Да» в журнале нет: отказ", s.rm(target), "в журнале нет", ROAD)


def case_folder(yard: Path) -> None:
    s = Stand(yard, "folder")
    trees = {name: s.put(f"{name}/sub/a.txt").parents[1] for name in ("same", "inner", "added", "removed")}
    s.put("removed/sub/b.txt")
    for tree in trees.values():
        s.yes(tree)
    later()
    rewrite_keeping_date(trees["inner"] / "sub" / "a.txt")
    s.put("added/sub/new.txt")
    (trees["removed"] / "sub" / "b.txt").unlink()
    check("каталог не менялся: проходит", PASS, s.rm(trees["same"])[0])
    refused("в глубине каталога файл переписан: отказ", s.rm(trees["inner"]), CHANGED)
    refused("в каталог добавлен файл: отказ", s.rm(trees["added"]), CHANGED)
    refused("из каталога убран файл: отказ", s.rm(trees["removed"]), CHANGED)


def case_hard_links(yard: Path) -> None:
    s = Stand(yard, "hard")
    same, twin = s.put("same.db"), s.put("twin.db")
    os.link(same, s.dir / "same-snaruzhi")
    os.link(twin, s.dir / "twin-snaruzhi")
    s.yes(same)
    s.yes(twin)
    later()
    check("файл с двумя жёсткими ссылками не менялся: проходит", PASS, s.rm(same)[0])
    rewrite_keeping_date(s.dir / "twin-snaruzhi")
    refused("переписан через другую жёсткую ссылку: отказ", s.rm(twin), CHANGED)


def case_symlink(yard: Path) -> None:
    s = Stand(yard, "symlink")
    target, stranger = s.put("target.db"), s.put("stranger.db")
    folder, other = s.put("folder/x.db").parent, s.put("other/x.db").parent
    s.yes(target)
    s.yes(folder / "x.db")
    target.rename(s.dir / "uneseno.db")
    target.symlink_to(stranger)
    folder.rename(s.dir / "unesena")
    folder.symlink_to(other)
    refused("файл подменён ссылкой на соседа: отказ", s.rm(target), "Кнопки «Да» нет")
    refused("каталог в пути подменён ссылкой: отказ", s.rm(folder / "x.db"), "Кнопки «Да» нет")


VERBS = {
    "rm": "rm -f {t}", "unlink": "unlink {t}", "shred": "shred -u {t}", "truncate": "truncate -s0 {t}",
    "find -delete": "find {t} -delete", "find -exec rm": "find {t} -exec rm -f {{}} +",
    "mv прочь": "mv {t} /tmp/kuda", "mv поверх": "mv /tmp/otkuda {t}", "cp поверх": "cp /dev/null {t}",
    "ln поверх": "ln -sf /dev/null {t}", "install поверх": "install /dev/null {t}", "tee": "tee {t}",
    "sed -i": "sed -i s/a/b/ {t}", "dd": "dd if=/dev/null of={t}", "перенаправление": "cat /dev/null > {t}",
}


def case_verbs(yard: Path) -> None:
    """Свой файл на глагол: «Да» одно — действие одно."""
    s = Stand(yard, "verbs")
    pairs = {verb: (s.put(f"same-{i}.db"), s.put(f"changed-{i}.db")) for i, verb in enumerate(VERBS)}
    for pair in pairs.values():
        for target in pair:
            s.yes(target)
    later()
    for _same, changed in pairs.values():
        rewrite_keeping_date(changed)
    for verb, (same, changed) in pairs.items():
        check(f"{verb}: файл не менялся — проходит", PASS, s.guard(f"{WHY} {VERBS[verb].format(t=same)}")[0])
        refused(f"{verb}: файл переписан — отказ", s.guard(f"{WHY} {VERBS[verb].format(t=changed)}"), CHANGED)
    trees = {name: s.put(f"{name}/a.txt").parent for name in ("rsync", "docker")}
    for tree in trees.values():
        s.yes(tree)
    later()
    for tree in trees.values():
        rewrite_keeping_date(tree / "a.txt")
    refused("rsync --delete: каталог изменён — отказ", s.guard(f"{WHY} rsync -a --delete /tmp/pusto/ {trees['rsync']}/"), CHANGED)
    refused("docker run -v и rm внутри: каталог изменён — отказ",
            s.guard(f"{WHY} docker run --rm -v {trees['docker']}:/h alpine rm -rf /h/a.txt"), CHANGED)


def case_named(yard: Path) -> None:
    """Правило по имени каталога (secrets) — вторая дорога к той же кнопке."""
    s = Stand(yard, "named")
    same, changed = s.file("same.key"), s.file("changed.key")
    s.yes(same)
    s.yes(changed)
    later()
    rewrite_keeping_date(changed)
    check("секрет не менялся: проходит", PASS, s.rm(same)[0])
    refused("секрет переписан: отказ", s.rm(changed), CHANGED, ROAD)
    refused("он же через find -delete: отказ", s.guard(f"{WHY} find {changed} -delete"), CHANGED)


def case_other_place(yard: Path) -> None:
    """Команда по «Да» на один путь стирает другой: о том, что там лежит, владельца не спрашивали."""
    elsewhere = yard / "elsewhere"
    for name, command in {
        "cd и относительный путь": "cd {elsewhere} && {why} rm -f data/a.db",
        "cd и find -delete": "cd {elsewhere} && {why} find data/a.db -delete",
        "env -C и относительный путь": "{why} env -C {elsewhere} rm -f data/a.db",
        "имя с пробелом, «Да» на его начало": '{why} rm -f "{target} vazhnoe"',
    }.items():
        s = Stand(yard, "place")
        target = s.dir / "data" / "a.db"
        for path in (target, target.with_name("a.db vazhnoe"), elsewhere / "data" / "a.db"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("прежнее", encoding="utf-8")
        s.yes(target)
        refused(f"{name}: отказ", s.guard(command.format(why=WHY, elsewhere=elsewhere, target=target)),
                "полным путём", DOOR_ROAD)
    check("тот же файл полным путём в bash -c: проходит", PASS, s.guard(f"bash -c '{WHY} rm -f {target}'")[0])

    s = Stand(yard, "follow")
    tree, other, plain = s.put("tree/a").parent, s.put("other/x").parent, s.put("plain/sub/a").parents[1]
    bridge = s.dir / "most"
    bridge.mkdir()
    (bridge / "dalshe").symlink_to(other)
    (tree / "ssylka").symlink_to(bridge)
    (plain / "svoya").symlink_to(plain / "sub")
    s.yes(tree)
    s.yes(plain)
    refused("find -L уходит по ссылкам в соседний каталог: отказ", s.guard(f"{WHY} find -L {tree} -delete"),
            "Кнопки «Да» нет")
    refused("find -follow: отказ", s.guard(f"{WHY} find {tree} -follow -type f -exec rm -f {{}} +"), "Кнопки «Да» нет")
    refused("find -L своего каталога со ссылкой в защищённый: отказ", s.guard(f"find -L {bridge} -delete"),
            "нацелен на защищённый")
    check("find -L, ссылка внутрь того же каталога: проходит", PASS, s.guard(f"{WHY} find -L {plain} -delete")[0])
    check("find без -L по ссылкам не ходит: проходит", PASS, s.guard(f"{WHY} find {tree} -delete")[0])


def case_trouble(yard: Path) -> None:
    s = Stand(yard, "journal")
    target = s.put("target.db")
    s.yes(target)
    with (s.log / "consent-requests.jsonl").open("a", encoding="utf-8") as fh:
        fh.write("{битая строка\n")
    refused("журнал просьб битый: отказ с причиной", s.rm(target), "битый", "Кнопку просит")
    if os.geteuid() == 0:
        print("  ПРОПУСК: под root закрытый каталог читается")
        return
    s = Stand(yard, "closed")
    inner, parent = s.put("tree/imya-klyucha-777/x.db"), s.put("parent/target.db")
    s.yes(inner.parents[1])
    s.yes(parent)
    try:
        # Права не трогают содержимого, но меняют ctime: отказ обязан назвать чтение, а не перемену.
        inner.parent.chmod(0)
        parent.parent.chmod(0)
        got = s.rm(inner.parents[1])
        refused("каталог в глубине не читается: отказ с причиной и дорогой", got, "цель не прочитана", ROOT_ROAD)
        check("в отказе нет имени файла (И-3)", False, "imya-klyucha-777" in got[1])
        refused("цель за закрытым каталогом: не «её нет», а отказ", s.rm(parent), "цель не прочитана", ROOT_ROAD)
    finally:
        inner.parent.chmod(0o700)
        parent.parent.chmod(0o700)


def case_deadline(yard: Path) -> None:
    """Сверка большого дерева дольше срока сторожа — отказ, даже когда путь команды защищённого не называет."""
    s = Stand(yard, "deadline")
    target, alias = s.put("target.db"), s.dir / "ssylka"
    alias.symlink_to(s.root)
    s.yes(target)
    slow = "import owner_word, delete_consent, time\ndelete_consent.changed_since_asked = lambda *_: time.sleep(60)\n"
    refused("сверка не уложилась в срок: отказ с дорогой",
            s.guard(f"{WHY} rm -f {alias}/target.db", GUARD_RUNNER.replace("import owner_word\n", slow)),
            "не успел сверить", DOOR_ROAD)
    late = "import owner_word, time\nowner_word.судить_кнопкой = lambda *_: time.sleep(60)\nimport importlib.util\n"
    refused("срок вышел на суде кнопки, цель названа через ссылку: отказ",
            s.guard(f"{WHY} rm -f {alias}/target.db", GUARD_RUNNER.replace("import importlib.util\n", late)),
            "не успел рассудить")


CASES = {"файл": case_file, "две-просьбы": case_two_questions, "каталог": case_folder, "жёсткие": case_hard_links,
         "ссылка": case_symlink, "глаголы": case_verbs, "имя": case_named, "чужое": case_other_place, "ошибка": case_trouble,
         "срок": case_deadline}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--случай", action="append", choices=list(CASES), dest="chosen")
    chosen = parser.parse_args().chosen or list(CASES)
    # Не /dev/shm: перенаправление в /dev/… сторож не судит вовсе.
    yard = Path(tempfile.mkdtemp(prefix="proba-guard-content-")).resolve()
    atexit.register(shutil.rmtree, yard, True)
    for name in chosen:
        print(f"— {name}")
        CASES[name](yard)
    print(f"падений {base.cases.failures} из {base.cases.paths} путей")
    return 0 if base.cases.ok and base.cases.paths else 1


if __name__ == "__main__":
    sys.exit(main())
