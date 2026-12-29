#!/usr/bin/env python3
"""Probes of the watcher-alert protocol: who turns an alert green and what a call costs.

Live cases of 22.12.2026:
  settle   — a watcher names what is red NOW, the writer turns the rest of its keys
             green, deferred intents included (gates-quarantine:*, release-train:red-*
             and merge-queue:abandoned:* stayed red after the trouble was gone);
  cards    — a card whose alert is green never left `plan`: 21 such cards hung;
  cost     — one call parsed the map once per queued row (a parse is 17 s of CPU);
  compact  — 33 thousand «потолок»/«отложено» rows were never merged (7.8 MB journal);
  lonely   — «повтор» without a birth is open for the weight judge too, not only for
             the writer;
  orphan   — an open card whose birth row never reached the journal: no watcher could
             turn it green, --is-green answered «НЕТ» forever.

Every case plays on its own stand (Stand of test_alert_task.py): own LOG_DIR, map,
passport. The live map is compared by sha1 before and after.

    python3 scripts/test_alert_settle.py [--section settle|cards|cost|compact|lonely|orphan]
Door for mutation runs: HARNESS_ALERT_TASK (path of alert-task.py under test).
Last line: `alert settle: случаев N, падений F`.
"""
from __future__ import annotations

import datetime
import fcntl
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_alert_task as base  # noqa: E402

Stand, check, first = base.Stand, base.check, base.first


def green(st, key: str) -> bool:
    rc, out, _ = st.run("--is-green", key)
    return rc == 0 and first(out) == f"ЗЕЛЁНОЕ {key}"


def status_of(st, key: str) -> list:
    return [card["status"] for card in st.by_source(key)]


def section_settle(tmp: Path) -> None:
    print("── сторож называет красное сейчас, остальные его ключи зеленеют ──")
    st = Stand(tmp / "settle", per_watcher="9")
    for key in ("duty:red-a", "duty:red-b", "duty:other", "alien:red-c"):
        st.raise_alert(key)
    rc, out, _ = st.run("--settle", "duty:red-", "--red", "duty:red-a")
    check("SE1 код 0, печать называет число погашенных", (0, True), (rc, "погашено 1" in out))
    check("SE2 названная красной осталась открытой", False, green(st, "duty:red-a"))
    check("SE3 не названная — ЗЕЛЁНАЯ", True, green(st, "duty:red-b"))
    check("SE4 ключ вне приставки не тронут", False, green(st, "duty:other"))
    check("SE5 чужой сторож не тронут", False, green(st, "alien:red-c"))
    rc, _, _ = st.run("--settle", "duty:red-")
    check("SE6 красных нет — гаснет всё под приставкой", (0, True), (rc, green(st, "duty:red-a")))
    before = len(st.events())
    st.run("--settle", "duty:red-")
    check("SE7 повтор журнала не растит", before, len(st.events()))

    holder = st.hold_lock(60)
    try:
        rc, _, _ = st.raise_alert("duty:red-late")
        check("SE стенд: зов под занятым локом отложен", 4, rc)
    finally:
        holder.kill()
        holder.wait()
    st.run("--settle", "duty:red-")
    st.run("--drain")
    check("SE8 отложенная и погашенная карточкой не рождается", [], st.by_source("duty:red-late"))
    rc, _, _ = st.run("--settle", "без-двоеточия")
    check("SE9 приставка без сторожа — кривой вызов", 2, rc)
    rc, _, _ = st.run("--settle", "duty:red-", CLAUDE_CODE_SESSION_ID="s")
    check("SE10 из сессии — отказ, как у --resolve", 6, rc)


def section_cards(tmp: Path) -> None:
    print("── карточка погашенной тревоги уходит из plan в «принято»: её проверка зелёная ──")
    st = Stand(tmp / "cards", per_watcher="9")
    keys = ("w:gone", "w:still", "w:taken", "w:parked", "w:own-check")
    for key in keys:
        st.raise_alert(key)
    st.set_status(st.by_source("w:taken")[0]["id"], "wip")
    st.set_status(st.by_source("w:parked")[0]["id"], "беклог")
    st.map.write_text(st.map.read_text(encoding="utf-8").replace(
        "python3 scripts/alert-task.py --is-green w:own-check", "python3 scripts/test_own.py"), encoding="utf-8")
    for key in ("w:gone", "w:taken", "w:parked", "w:own-check"):
        st.run("--resolve", key)
    count = len(st.tasks())
    rc, _, err = st.run("--drain")
    check("CA1 донос: код 0 без трассировки", (0, False), (rc, "Traceback" in err))
    today = datetime.date.today().isoformat()
    check("CA2 зелёная в plan → принято с датой", [("принято", today)],
          [(c["status"], str(c.get("принято_когда"))) for c in st.by_source("w:gone")])
    check("CA3 красная остаётся plan", ["plan"], status_of(st, "w:still"))
    check("CA4 взятую в работу не трогаем", ["wip"], status_of(st, "w:taken"))
    check("CA5 беклог — решение владельца, не трогаем", ["беклог"], status_of(st, "w:parked"))
    check("CA5 свою проверку карточки судит приёмка, не мы", ["plan"], status_of(st, "w:own-check"))
    check("CA6 карточек столько же", count, len(st.tasks()))
    before = base.sha1(st.map)
    st.run("--drain")
    check("CA7 второй донос карту не пишет", before, base.sha1(st.map))
    holder = st.hold_lock(60)
    try:
        st.run("--resolve", "w:still")
        rc, _, err = st.run("--drain")
        check("CA8 лок карты занят — код 0, карточка ждёт следующего доноса", (0, False, ["plan"]),
              (rc, "Traceback" in err, status_of(st, "w:still")))
    finally:
        holder.kill()
        holder.wait()
    st.run("--drain")
    check("CA9 следующий донос её переводит", ["принято"], status_of(st, "w:still"))
    # Донос уступил соседу, и намерение о вернувшейся беде осталось в очереди новее зелёного.
    st.raise_alert("w:back")
    st.run("--resolve", "w:back")
    holder = st.hold_lock(60)
    try:
        rc, _, _ = st.raise_alert("w:back")
        check("CA стенд: вернувшаяся беда отложена", 4, rc)
    finally:
        holder.kill()
        holder.wait()
    neighbour = open(st.log / "locks" / "тревоги-донос.lock", "a", encoding="utf-8")
    fcntl.flock(neighbour, fcntl.LOCK_EX)
    try:
        st.run("--drain")
        check("CA11 намерение новее зелёного — карточка остаётся plan", ["plan"], status_of(st, "w:back"))
        st.run("--resolve", "w:back")
        st.run("--drain")
        check("CA12 зелёное новее намерения — карточка принята", ["принято"], status_of(st, "w:back"))
    finally:
        neighbour.close()
    st.raise_alert("w:gone")
    check("CA10 беда вернулась — новая карточка в plan", ["plan", "принято"], sorted(status_of(st, "w:gone")))


# Runs the writer in one process and counts parses of whole-map texts by any yaml door.
COUNTER = r"""
import json, runpy, sys, yaml
seen = []
def counted(real):
    def load(stream, *args, **kw):
        if isinstance(stream, str) and "\nlines:" in stream:
            seen.append(len(stream))
        return real(stream, *args, **kw)
    return load
yaml.load, yaml.safe_load = counted(yaml.load), counted(yaml.safe_load)
sys.argv = sys.argv[1:]
code = 0
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit as done:
    code = done.code
print("РАЗБОРОВ " + json.dumps(len(seen)))
sys.exit(code)
"""


def parses(st, *args: str) -> int:
    done = subprocess.run([sys.executable, "-c", COUNTER, str(base.WRITER), *args], env=st.env(),
                          capture_output=True, text=True, timeout=120, cwd=str(st.base))
    found = [line.split()[1] for line in done.stdout.splitlines() if line.startswith("РАЗБОРОВ ")]
    return int(found[0]) if found else -1


def section_cost(tmp: Path) -> None:
    print("── цена зова: карта разбирается раз на свой текст, а не раз на строку очереди ──")
    st = Stand(tmp / "cost", per_watcher="1")
    st.raise_alert("busy:first")
    holder = st.hold_lock(60)
    try:
        for n in range(5):
            st.raise_alert(f"busy:wait-{n}")
    finally:
        holder.kill()
        holder.wait()
    check("CO стенд: в очереди пять строк", 5, len(st.queue_rows()))
    # `safe_load` calls `load` inside, so one parse through it counts twice.
    count = parses(st, "--key", "busy:last", "--title", "Ещё беда", "--text", "у потолка")
    check(f"CO1 пять строк очереди и сам зов — не больше двух разборов (было {count})", True,
          0 < count <= 2)
    check("CO2 очередь разобрана", 0, len(st.queue_rows()))


def old_row(key: str, event: str, minute: int, card_id: str = "", hours: float = 50) -> dict:
    moment = datetime.datetime.now().astimezone() - datetime.timedelta(hours=hours) \
        + datetime.timedelta(minutes=minute)
    return {"ts": moment.isoformat(), "ключ": key, "событие": event, "id": card_id,
            "сторож": key.split(":")[0], "почему": ""}


def section_compact(tmp: Path) -> None:
    print("── сжатие журнала: «потолок» и «отложено» старше суток сливаются ──")
    st = Stand(tmp / "compact")
    rows = [old_row("noisy:a", "заведена", 0, "hr.alert-noisy-a")]
    for minute in range(1, 201):
        rows.append(old_row("noisy:b", "отложено" if minute % 2 else "потолок", minute))
    rows += [old_row("noisy:a", "зелёное", 201), old_row("noisy:a", "повтор", 202, "hr.alert-noisy-a")]
    rows += [old_row("noisy:b", "потолок", n, hours=1) for n in range(3)]
    st.journal.parent.mkdir(parents=True, exist_ok=True)
    st.journal.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    rc, _, _ = st.run("--drain", ALERT_JOURNAL_COMPACT_BYTES="1000")
    kept = st.kinds("noisy:b")
    check("CM1 двести старых строк стали двумя, свежие целы", (0, ["отложено", "потолок"] + ["потолок"] * 3),
          (rc, kept))
    numbers = sum(int(e.get("число") or 1) for e in st.events("noisy:b"))
    check("CM2 счёт событий не потерян", 203, numbers)
    check("CM3 события, меняющие состояние, на месте и по порядку", ["заведена", "зелёное", "повтор"],
          st.kinds("noisy:a"))
    stamp = st.journal.stat().st_mtime_ns
    st.run("--drain", ALERT_JOURNAL_COMPACT_BYTES="100")
    check("CM4 сжимать нечего — файл не переписывается", stamp, st.journal.stat().st_mtime_ns)


def section_lonely(tmp: Path) -> None:
    print("── один судья: «повтор» без рождения открыт и для веса, и для --open ──")
    lib = base.load_cards()
    lines = [base.journal_line("2026-12-22T06:00:00+05:00", "l:x", "повтор", "hr.alert-l-x")]
    check("LO1 key_state → открыта", "открыта", lib.key_state(lines, "l:x"))
    tmp.mkdir(parents=True, exist_ok=True)
    path = tmp / "journal.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    check("LO2 карточка получает вес", {"hr.alert-l-x": "l:x"},
          lib.alert_weights(str(path), base.map_with(("hr.alert-l-x", "plan", "тревога:l:x"))))


def section_orphan(tmp: Path) -> None:
    print("── карточка есть, строки рождения в журнале нет ──")
    st = Stand(tmp / "orphan", per_watcher="9")
    for key in ("o:lost", "o:closed", "o:green", "o:open"):
        st.raise_alert(key)
    st.run("--resolve", "o:green")
    st.set_status(st.by_source("o:green")[0]["id"], "wip")      # из plan донос увёл бы её в «принято»
    st.set_status(st.by_source("o:closed")[0]["id"], "принято")
    kept = [row for row in st.events() if row["ключ"] not in ("o:lost", "o:closed")]
    st.journal.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in kept), encoding="utf-8")
    check("OR стенд: карточка открыта, а тревоги нет", (["plan"], "НЕТ o:lost"),
          (status_of(st, "o:lost"), first(st.run("--is-green", "o:lost")[1])))
    rc, out, _ = st.run("--drain")
    check("OR1 донос возвращает тревогу по открытой карточке", (0, True, ["o:lost", "o:open"]),
          (rc, "восстановлено по карточкам: 1" in out, st.open_keys()))
    check("OR2 закрытая карточка тревоги не рождает, зелёная остаётся зелёной", ([], True),
          (st.kinds("o:closed"), green(st, "o:green")))
    before = len(st.events())
    st.run("--drain")
    check("OR3 повторный донос журнала не растит", before, len(st.events()))
    st.run("--resolve", "o:lost")
    st.run("--drain")
    check("OR4 сторож гасит её, как любую: ЗЕЛЁНОЕ, карточка принята", (True, ["принято"]),
          (green(st, "o:lost"), status_of(st, "o:lost")))


def section_builder(tmp: Path) -> None:
    print("── тревога о коде харнеса у копии — работа строителя, а не смены копии ──")
    def executors(role: str) -> list:
        st = Stand(tmp / (role or "none"), per_watcher="9")
        config = st.project / "harness" / "config" / "queue.yaml"
        config.parent.mkdir(parents=True)
        config.write_text('тревоги_строителя: ["code:crash:"]\n', encoding="utf-8")
        for key in ("code:crash:x", "disk:full"):
            st.raise_alert(key, EVOLUTION_ROLE=role)
        return [st.by_source(key)[0].get("исполнитель") for key in ("code:crash:x", "disk:full")]
    check("BU1 копия: код харнеса — строителю, своё — смене", ["строитель", None], executors("copy"))
    check("BU2 копия-хозяин: всё своё", [None, None], executors("host"))
    live = base.config_file("queue.yaml")
    listed = (base.yaml.safe_load(live.read_text(encoding="utf-8")) or {}).get("тревоги_строителя")
    check("BU3 живой список непуст, каждая приставка — «<сторож>:…»", True,
          bool(listed) and all(":" in prefix for prefix in listed))


PARTS = {"builder": section_builder, "settle": section_settle, "cards": section_cards, "cost": section_cost,
         "compact": section_compact, "lonely": section_lonely, "orphan": section_orphan}


def main(argv: list) -> int:
    chosen = list(PARTS)
    if "--section" in argv:
        chosen = argv[argv.index("--section") + 1].split(",")
    live_before = base.sha1(base.LIVE_MAP)
    with tempfile.TemporaryDirectory(prefix="alert-settle-") as tmp:
        for name in chosen:
            try:
                PARTS[name](Path(tmp) / name)
            except Exception as error:  # a crash of a section is a failure, not a silence
                check(f"раздел {name} дошёл до конца", "дошёл", f"упал: {type(error).__name__}: {error}")
    check("боевая карта не тронута", live_before, base.sha1(base.LIVE_MAP))
    print(f"alert settle: случаев {base.cases.paths}, падений {base.cases.failures}")
    return 0 if base.cases.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
