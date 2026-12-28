#!/usr/bin/env python3
"""Проба: старую копию данных называет sentinel, даже если демона копии сняли вместе с меткой.

Находка копии: строку крона внешней копии закомментировали, метку убрали из
HEARTBEAT_PERIODS и забыли вернуть. Копия старела 12 дней, все сторожа молчали.

Стенд — SentinelStand доноса: свои паспорт, LOG_DIR, карта и НАСТОЯЩИЙ писатель тревог.
Каталог копий, метки и дверь канала — свои; живые копии и расписание не читаются.

    python3 scripts/test_backup_age.py
Двери мутаций: HARNESS_SENTINEL, BACKUP_AGE_UNDER_TEST, HEARTBEAT_UNDER_TEST.
Последняя строка: `возраст копии: случаев N, падений F`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
import copy_seal  # noqa: E402
import test_sentinel_drain as drain  # noqa: E402
from selftest_cases import Cases  # noqa: E402

JUDGE = Path(os.environ.get("BACKUP_AGE_UNDER_TEST") or HERE / "lib" / "backup_age.py")
HEARTBEAT = Path(os.environ.get("HEARTBEAT_UNDER_TEST") or HERE.parent / "harness" / "demons" / "heartbeat-watch.sh")
KEY = "sentinel:backup-age"
CHANNEL = """#!/bin/bash
printf '%s\\n' "${*//$'\\n'/ }" >> "$STAND/channel.log"
[ ! -e "$STAND/channel-broken" ] || exit 1
"""

cases = Cases()
check = cases.check


class CopyStand(drain.SentinelStand):
    def __init__(self, base: Path):
        super().__init__(base)
        shutil.copy(JUDGE, self.project / "scripts" / "lib" / "backup_age.py")
        # Карта — вне дерева копии alert-task.py: иначе писатель не верит ALERT_STAND_ROOT и под
        # процессом claude отказывает снятию (код 6).
        self.map = self.map.rename(base / "dev-map.yaml")
        self.copies = base / "copies"
        self.mark = self.heartbeat / "backup"
        self.keys = {"BACKUP_DIR": str(self.copies)}
        door = self.project / "scripts" / "tg_send.sh"
        door.write_text(CHANNEL, encoding="utf-8")
        door.chmod(0o755)

    def env(self, **extra) -> dict:
        return super().env(**{"STAND": str(self.base), **self.keys, **extra})

    def copy(self, days: float, sealed: bool = True, body: str = "данные\n") -> Path:
        """Ночная копия, снятая `days` суток назад: печать ставит тот же copy_seal, что и backup.sh."""
        taken = datetime.now() - timedelta(days=days)
        place = self.copies / f"{taken:%Y-%m-%d_%H%M}"
        copy_seal.start(place)
        (place / "state.tar.gz").write_text(body, encoding="utf-8")
        if sealed:
            copy_seal.seal(place)
        return place

    def told(self) -> list:
        path = self.base / "channel.log"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def round(self) -> int:
        """Один обход sentinel; ответ — сколько вестей ушло за него."""
        before = len(self.told())
        got = self.sentinel()
        if not got["reached_end"]:
            check("sentinel дошёл до конца", True, got["out"][-300:])
        return len(self.told()) - before

    def day_later(self) -> None:
        stamp = self.log / "sentinel.backup-age.told"
        if stamp.exists():
            os.utime(stamp, (time.time() - 25 * 3600,) * 2)

    def card(self) -> str:
        return (self.run("--is-green", KEY)[1].split() or ["пусто"])[0]


def section_fresh(tmp: Path) -> None:
    print("── свежая копия, выключатель, копии никогда не было: тишина ──")
    st = CopyStand(tmp / "fresh")
    st.copy(5)
    st.copy(1)
    check("свежая копия — тишина", 0, st.round())
    st = CopyStand(tmp / "off")
    st.copy(12)
    st.keys["BACKUP_AGE_WATCH"] = "0"
    check("сторож выключен ключом — тишина", 0, st.round())
    st = CopyStand(tmp / "never")
    check("каталога копий нет и не было — тишина", 0, st.round())
    st.copies.mkdir()
    check("каталог копий пуст, копий никогда не было — тишина", 0, st.round())
    st.copy(0, sealed=False)
    check("первая копия ещё пишется — тишина", 0, st.round())


def section_removed(tmp: Path) -> None:
    print("── демон снят вместе с меткой: прочие сторожа молчат, sentinel говорит ──")
    st = CopyStand(tmp / "removed")
    st.copy(12)
    (st.heartbeat / "alpha").touch()
    conf = st.base / "harness.conf"
    conf.write_text(conf.read_text(encoding="utf-8") + 'HEARTBEAT_PERIODS="alpha:10"\n', encoding="utf-8")
    env = st.env(HEARTBEAT_DRY_SEND="1", TG_CHANNEL_VARIANT="A")
    done = subprocess.run(["bash", str(HEARTBEAT)], env=env, capture_output=True, text=True, timeout=120)
    check("посылка: сторож меток о снятом демоне молчит — «все службы живы»", (0, True, False),
          (done.returncode, "все службы живы (1/1)" in done.stdout, "backup" in done.stdout))
    check("метки нет, задания нет, копии 12 дней — одна весть", 1, st.round())
    said = "".join(st.told())
    check("весть называет возраст и предел, вид — авария", (True, True, True),
          ("288 ч" in said, "пределе 48 ч" in said, "--вид авария" in said))
    check("второй обход в те же сутки — вести нет", 0, st.round())
    st.day_later()
    check("сутки прошли, копия всё ещё стара — напоминание", 1, st.round())


def section_delivery(tmp: Path) -> None:
    print("── доставка не прошла: «сказано» не ставится ──")
    st = CopyStand(tmp / "delivery")
    st.copy(12)
    broken = st.base / "channel-broken"
    broken.touch()
    st.round()
    check("отказ двери — пометы «сказано» нет", False, (st.log / "sentinel.backup-age.told").exists())
    broken.unlink()
    check("канал ожил — весть ушла следующим обходом", 1, st.round())
    st.run("--key", KEY, "--title", "копия стара", "--text", "копия стара")
    check("посылка: карточка тревоги открыта", "КРАСНОЕ", st.card())
    st.copy(0)
    check("копия снова свежая — вести нет, карточка снята", (0, "ЗЕЛЁНОЕ"), (st.round(), st.card()))
    shutil.rmtree(st.copies)
    check("новая беда в те же сутки — сказана сразу", 1, st.round())


def section_not_fresh(tmp: Path) -> None:
    print("── то, что легко принять за свежую копию ──")
    st = CopyStand(tmp / "unfinished")
    st.copy(12)
    st.copy(1, sealed=False)
    check("свежая, но брошенная копия не в счёт", 1, st.round())
    st = CopyStand(tmp / "cut")
    st.copy(12)
    (st.copy(1) / "state.tar.gz").write_text("", encoding="utf-8")
    check("свежая копия обрезана после печати — не в счёт", 1, st.round())
    st = CopyStand(tmp / "attempts")
    st.copy(12, sealed=False)
    check("копию начинали 12 дней назад, удачной не было — весть", 1, st.round())
    st = CopyStand(tmp / "gone")
    st.mark.touch()
    check("метка копии есть, а каталога копий нет — весть", 1, st.round())
    st = CopyStand(tmp / "seen")
    shutil.rmtree(st.copy(1))
    st.copy(1)
    check("посылка: копия была свежей", 0, st.round())
    shutil.rmtree(st.copies)
    check("каталог копий пропал вместе с меткой — весть: копия уже была", 1, st.round())
    st = CopyStand(tmp / "future")
    st.copy(-2)
    check("единственная копия из будущего, метки нет — весть", (1, True),
          (st.round(), "в будущем" in "".join(st.told())))
    st = CopyStand(tmp / "future-and-fresh")
    st.copy(-2)
    st.copy(1)
    check("рядом с копией из будущего есть свежая — тишина", 0, st.round())
    st = CopyStand(tmp / "unreadable")
    st.copies.write_text("не каталог\n", encoding="utf-8")
    check("каталог копий не читается — весть, а не «свежо»", (1, True), (st.round(), "не читается" in "".join(st.told())))
    st = CopyStand(tmp / "mark")
    st.mark.symlink_to(st.mark)
    check("метка копии не читается — весть, а не «копий не было»", (1, True),
          (st.round(), "не читается" in "".join(st.told())))
    st = CopyStand(tmp / "old-seal")
    (st.copy(1) / copy_seal.SEAL).unlink()
    check("свежая копия, снятая до появления печатей, — удачная", 0, st.round())
    st = CopyStand(tmp / "broken-judge")
    st.copy(1)
    (st.project / "scripts" / "lib" / "backup_age.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    check("осмотр упал — весть, а не «свежо»", (1, True), (st.round(), "код 3" in "".join(st.told())))


def section_external(tmp: Path) -> None:
    print("── внешняя копия, названная ключом ──")
    st = CopyStand(tmp / "external")
    outside = st.base / "outside"
    outside.mkdir()
    dump = outside / "db.dump"
    dump.write_text("дамп\n", encoding="utf-8")
    good = st.base / "last-good"
    good.touch()
    st.keys.update(BACKUP_AGE_PATHS=f"{outside} {good}", BACKUP_AGE_MAX_HOURS="10")
    check("каталог и метка удачи свежие — тишина", 0, st.round())
    os.utime(good, (time.time() - 11 * 3600,) * 2)
    check("метка удачи старше предела из ключа — весть", (1, True), (st.round(), "пределе 10 ч" in "".join(st.told())))
    for number, (name, spoil) in enumerate({
        "файлы каталога стары, свежий — пустой": lambda s: (
            os.utime(s.dump, (time.time() - 3 * 86400,) * 2), (s.dump.parent / "new.dump").touch()),
        "в каталоге только недописанный *.part": lambda s: s.dump.rename(s.dump.with_name("new.part")),
        "названного пути нет": lambda s: s.dump.parent.rename(s.base / "moved"),
        "путь не читается": lambda s: s.keys.update(BACKUP_AGE_PATHS=str(s.loop)),
        "время в будущем": lambda s: os.utime(s.dump, (time.time() + 86400,) * 2),
    }.items()):
        st = CopyStand(tmp / f"external-{number}")
        st.dump = st.base / "outside" / "db.dump"
        st.dump.parent.mkdir()
        st.dump.write_text("дамп\n", encoding="utf-8")
        st.loop = st.base / "loop"
        st.loop.symlink_to(st.loop)
        st.keys["BACKUP_AGE_PATHS"] = str(st.dump.parent)
        spoil(st)
        check(f"{name} — весть", 1, st.round())


with tempfile.TemporaryDirectory(prefix="backup-age-") as base:
    for section in (section_fresh, section_removed, section_delivery, section_not_fresh, section_external):
        section(Path(base))
print(f"возраст копии: случаев {cases.paths}, падений {cases.failures}")
sys.exit(0 if cases.ok else 1)
