#!/usr/bin/env python3
"""Probes of the watcher-alert writer for copies' findings C7-A.

Three findings of the harness copies:
  repeatonly — sample-28: a card whose journal holds only «повтор» never turned green;
  draingreen — sample-11: «зелёное» landing between the drain's check and
               the map lock got a «повтор» on top and the alert stayed red;
  orphans    — sample-34: after an update rollback the alerts of watchers no longer in
               the layout manifest stay red forever.

Every case plays on its own stand (Stand of test_alert_task.py): own LOG_DIR,
map, passport. The live map is compared by sha1 before and after.

    python3 scripts/test_alert_task_c7a.py                       # all parts
    python3 scripts/test_alert_task_c7a.py --section orphans      # repeatonly|draingreen|orphans
Door for mutation runs: HARNESS_ALERT_TASK (path of alert-task.py under test).
Last line: `alert-task c7a: случаев N, падений F`.
"""
from __future__ import annotations

import fcntl
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_alert_task as base  # noqa: E402

Stand, check, first = base.Stand, base.check, base.first


def greens(st, key: str) -> list:
    return [e for e in st.events(key) if e.get("событие") == "зелёное"]


def section_repeat_only(tmp: Path) -> None:
    print("── повтор без рождения в журнале: тревога открыта, гашение её закрывает (sample-28) ──")
    st = Stand(tmp / "repeat-only")
    # The card exists in the map but its birth row is not in the journal (journal
    # lost or card born elsewhere): the writer logs only «повтор» for it.
    st.add_card(base.manual_card("hr.alert-lonely-red", "plan", "тревога:lonely:red"))
    rc, _, _ = st.raise_alert("lonely:red", "Беда без рождения")
    check("RO стенд: зов к карточке без рождения — «повтор», код 0", (0, ["повтор"]),
          (rc, st.kinds("lonely:red")))
    rc, out, _ = st.run("--is-green", "lonely:red")
    check("RO1 до гашения: --is-green → КРАСНОЕ, код 1", (1, True),
          (rc, first(out).startswith("КРАСНОЕ")))
    rc, out, _ = st.run("--open")
    check("RO2 --open называет ключ повтора без рождения", True,
          out.startswith("lonely:red\thr.alert-lonely-red\t"))
    st.run("--resolve", "lonely:red")
    check("RO3 гашение пишет «зелёное»", ["повтор", "зелёное"], st.kinds("lonely:red"))
    rc, out, _ = st.run("--is-green", "lonely:red")
    check("RO4 после гашения: --is-green → ЗЕЛЁНОЕ, код 0", (0, "ЗЕЛЁНОЕ lonely:red"),
          (rc, first(out)))


def lock_held(path: Path) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def section_drain_green(tmp: Path) -> None:
    print("── донос: зелёное, легшее после проверки до лока, судится под локом (CF) ──")
    st = Stand(tmp / "drain-green")
    st.raise_alert("race:red", "Беда гонки")
    holder = st.hold_lock(90)
    drainer = None
    try:
        rc, _, _ = st.raise_alert("race:red", "Беда гонки снова", timeout=30)
        check("DG стенд: второй зов при занятом локе отложен (код 4)", 4, rc)
        drainer = st.popen("--drain", ALERT_LOCK_WAIT_SEC="40")
        deadline = time.time() + 30
        while time.time() < deadline and not lock_held(st.log / "locks" / "тревоги-донос.lock"):
            time.sleep(0.05)
        time.sleep(2)    # донос прочёл журнал и ждёт лок карты
        rc, _, _ = st.run("--resolve", "race:red")
        check("DG стенд: гашение во время доноса — код 0", 0, rc)
    finally:
        holder.kill()
        holder.wait()
    if drainer is not None:
        try:
            drainer.communicate(timeout=90)
        except subprocess.TimeoutExpired:
            drainer.kill()
    kinds = st.kinds("race:red")
    check("DG1 после «зелёного» донос не пишет «повтор»", False,
          "зелёное" in kinds and "повтор" in kinds[kinds.index("зелёное"):])
    rc, out, _ = st.run("--is-green", "race:red")
    check("DG2 тревога после доноса ЗЕЛЁНАЯ, код 0", (0, "ЗЕЛЁНОЕ race:red"), (rc, first(out)))
    check("DG3 очередь пуста", 0, len(st.queue_rows()))


def orphan_stand(root: Path) -> Stand:
    st = Stand(root)
    files = {"harness/demons/kept.sh": "# сторож на месте\n",
             "scripts/merge-queue.py": 'KEY = "queue-duty:stuck"  # имя сторожа в тексте\n'}
    rows = ["# layout-manifest 2", "# пакет 0000"]
    for rel, body in files.items():
        target = st.project / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        rows.append(f"{'0' * 40}\t{rel.split('/')[0]}\t{rel}")
    (st.project / ".layout-manifest").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return st


def section_orphans(tmp: Path) -> None:
    print("── сироты после отката: тревоги сторожей вне описи раскладки (sample-34) ──")
    st = orphan_stand(tmp / "orphans")
    for key in ("kept:red", "queue-duty:stuck", "rolled-back:red"):
        st.raise_alert(key, "Беда сторожа")
    rc, out, err = st.run("--sweep-orphans")
    check("OR1 --sweep-orphans: код 0 без трассировки", (0, False), (rc, "Traceback" in err))
    check("OR1 печать называет снятых сирот: «сирот снято 1»", True, "сирот снято 1" in out)
    rc, out, _ = st.run("--is-green", "rolled-back:red")
    check("OR2 тревога сторожа вне описи → ЗЕЛЁНОЕ", (0, "ЗЕЛЁНОЕ rolled-back:red"), (rc, first(out)))
    found = greens(st, "rolled-back:red")
    check("OR2 «почему» — «снято: сирота после отката»", True,
          bool(found) and found[-1].get("почему") == "снято: сирота после отката")
    check("OR3 история не удалена: рождение на месте", "заведена",
          (st.kinds("rolled-back:red") or [""])[0])
    for key in ("kept:red", "queue-duty:stuck"):
        rc, out, _ = st.run("--is-green", key)
        check(f"OR4 сторож в описи ({key}) остаётся КРАСНЫМ", (1, True),
              (rc, first(out).startswith("КРАСНОЕ")))
    rc, _, _ = st.run("--sweep-orphans")
    check("OR5 повторный прогон второго «зелёного» не пишет", (0, 1),
          (rc, len(greens(st, "rolled-back:red"))))

    bare = Stand(tmp / "orphans-nomanifest")
    bare.raise_alert("rolled-back:red", "Беда сторожа")
    rc, _, err = bare.run("--sweep-orphans")
    check("OR6 описи нет: ничего не снято, код 1 без трассировки", (1, False, 0),
          (rc, "Traceback" in err, len(greens(bare, "rolled-back:red"))))


PARTS = {"repeatonly": section_repeat_only, "draingreen": section_drain_green,
         "orphans": section_orphans}


def main(argv: list) -> int:
    chosen = list(PARTS)
    if "--section" in argv:
        chosen = argv[argv.index("--section") + 1].split(",")
    live_before = base.sha1(base.LIVE_MAP)
    with tempfile.TemporaryDirectory(prefix="alert-task-c7a-") as tmp:
        for name in chosen:
            try:
                PARTS[name](Path(tmp) / name)
            except Exception as error:  # a crash of a section is a failure, not a silence
                check(f"раздел {name} дошёл до конца", "дошёл", f"упал: {type(error).__name__}: {error}")
            check(f"раздел {name}: боевая карта не тронута", live_before, base.sha1(base.LIVE_MAP))
    print(f"alert-task c7a: случаев {base.cases.paths}, падений {base.cases.failures}")
    return 0 if base.cases.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
