#!/usr/bin/env python3
"""Пробы сторожа меток: самотест не выходит из стенда, лишние тревоги гаснут.

Зачем. Карточка heartbeat-watch:dead:beta родилась из самотеста: имя beta
есть только в его таблице периодов. Один вызов самотеста (недоставка сводки,
без HEARTBEAT_DRY_SEND) доходит до sync_tasks, а PROJECT_DIR окружения
(gates.sh ставит его для самотестов демонов) старше паспорта стенда — и
писатель тревог из живого дерева заводит карточку в боевом журнале. Сторож
такую карточку не погасит никогда: гасит он только имена своей таблицы.
Разбор: .tasks/hr.stale-alerts-03-11/отчёт.md.

  S1 — самотест на стенде: писатель тревог и дверь канала дерева кода не
       зовутся, «боевой» LOG_DIR стенда пуст;
  S2 — прогон сторожа: открытая тревога heartbeat-watch:dead:<имя> с именем
       вне HEARTBEAT_PERIODS гасится (--resolve), мёртвый из таблицы — нет,
       чужой сторож — нет;
  S3 — порог «мёртв» = период × множитель метки (HEARTBEAT_MULT_FILE):
       backup ×1 мёртв через 25 ч, nightly-gates ×2 жив через 25 ч и мёртв
       через 49 ч, нечитаемый файл множителей — громкий отказ;
  S5 — сводка уходит вложением только при отказе правил двери (код 4),
       при сбое связи (код 1) — нет;
  S9 — мёртвой зовётся только служба, которую расписание копии должно было
       запустить и не запустило: упавшая и ходящая без отметки успеха названы
       иначе, выключенный таймер службы проверок не судится;
  S7 — «⚠» в сводке при живых метках (диспетчер, сторож команд) — вид авария.

Стенд — временный каталог: копия демона в раскладке проекта
(harness/demons + scripts/lib), писатель-заглушка scripts/alert-task.py и
дверь-заглушка scripts/tg_send.sh, пишущие каждый вызов в файл стенда.
«Боевой» корень установки — тоже в стенде (HARNESS_HOME); заглушка пишет журнал
только внутри стенда. Боевой /etc/harness и /var/log/harness проба не читает
и не пишет. Путь к демону — дверь HEARTBEAT_WATCH_SH (мутация копии судит
копию).

    python3 scripts/test_heartbeat_watch_alerts.py [--случай case_…[,case_…]]
Код возврата: 0 — все пути прошли; 1 — есть упавший.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Две раскладки: проект (scripts/ рядом с harness/) и пакет (harness/scripts/).
ROOT = HERE.parent
DEMON = Path(os.environ.get("HEARTBEAT_WATCH_SH") or next(
    (p for p in (ROOT / "harness" / "demons" / "heartbeat-watch.sh",
                 ROOT / "demons" / "heartbeat-watch.sh") if p.is_file()),
    ROOT / "harness" / "demons" / "heartbeat-watch.sh"))
JOURNAL = "тревоги-сторожей.jsonl"
TIMEOUT = 600

paths = failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global paths, failures
    paths += 1
    if ok:
        print(f"ок  · {name}")
    else:
        failures += 1
        print(f"ПЛОХО · {name}: {detail[:900]}")


# Заглушка писателя: ведёт журнал тревог по-настоящему (рождение, зелёное,
# --open), но только если LOG_DIR лежит внутри стенда, и каждый зов пишет в
# CALLS вместе с тем, какой паспорт она бы прочла.
STUB_WRITER = '''#!/usr/bin/env python3
import json, os, re, sys
STAND = {stand!r}
CALLS = {calls!r}
conf = os.environ.get("HARNESS_INSTALL_CONF") or \\
    (os.environ.get("HARNESS_HOME") or "/etc/harness") + "/install.conf"
log_dir = ""
try:
    for line in open(conf, encoding="utf-8"):
        m = re.match(r'\\s*LOG_DIR="?([^"#]*)"?', line)
        if m:
            log_dir = m.group(1).strip()
except OSError:
    pass
with open(CALLS, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "conf": conf, "log_dir": log_dir}},
                        ensure_ascii=False) + "\\n")
if not log_dir.startswith(STAND + "/"):
    sys.exit(0)
journal = os.path.join(log_dir, {journal!r})
args = sys.argv[1:]
if args[:1] == ["--open"]:
    state = {{}}
    try:
        for line in open(journal, encoding="utf-8"):
            row = json.loads(line)
            state[row["ключ"]] = row["событие"]
    except OSError:
        pass
    for key, event in sorted(state.items()):
        if event != "зелёное":
            print(f"{{key}}\\thr.stand\\tповторов 0\\tс 2026-10-29")
    sys.exit(0)
if args[:1] in (["--key"], ["--resolve"]):
    key = args[1]
    event = "заведена" if args[0] == "--key" else "зелёное"
    os.makedirs(log_dir, exist_ok=True)
    with open(journal, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"ts": "2026-11-03T00:00:00+05:00", "ключ": key, "событие": event,
                             "id": "hr.stand", "сторож": key.split(":")[0], "почему": ""}},
                            ensure_ascii=False) + "\\n")
'''

# Дверь канала стенда: зов пишется в файл, доставка отклоняется — так
# недоставка в самотесте остаётся недоставкой.
STUB_DOOR = '''#!/usr/bin/env bash
printf '%s\\n' "$*" >> {calls!r}
exit {code}
'''


def build_tree(stand: Path, door_code: int) -> Path:
    """Дерево кода стенда в раскладке проекта: демон ищет config.sh как ../../scripts/lib."""
    tree = stand / "tree"
    (tree / "harness" / "demons").mkdir(parents=True)
    shutil.copy2(DEMON, tree / "harness" / "demons" / "heartbeat-watch.sh")
    # Библиотеки берутся рядом с пробой: так верно в обеих раскладках и при
    # подмене демона дверью HEARTBEAT_WATCH_SH.
    scripts = HERE
    shutil.copytree(scripts / "lib", tree / "scripts" / "lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(scripts / "language-level.py", tree / "scripts" / "language-level.py")
    # Судья выключателя: без него самотест получит rc 127 вместо ответа стенда.
    shutil.copy2(scripts / "run-background.sh", tree / "scripts" / "run-background.sh")
    writer = tree / "scripts" / "alert-task.py"
    writer.write_text(STUB_WRITER.format(stand=str(stand), calls=str(stand / "writer-calls.jsonl"),
                                         journal=JOURNAL), encoding="utf-8")
    door = tree / "scripts" / "tg_send.sh"
    door.write_text(STUB_DOOR.format(calls=str(stand / "door-calls.log"), code=door_code),
                    encoding="utf-8")
    for f in (writer, door):
        f.chmod(0o755)
    return tree


def passport(path: Path, tree: Path, log_dir: Path, hb_dir: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'PROJECT_NAME="stand"\nPROJECT_DIR="{tree}"\nAGENT_USER="stand"\n'
        f'SECRETS_DIR="{path.parent}"\nTG_TOKEN_FILE="{path.parent}/no-token"\nTG_CHAT_ID=""\n'
        f'AUTONOMY="semi"\nHEARTBEAT_DIR="{hb_dir}"\nLOG_DIR="{log_dir}"\n'
        f'TG_CHANNEL_VARIANT="A"\n', encoding="utf-8")


def calls_of(path: Path) -> list:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def run(cmd: list, env: dict) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=TIMEOUT,
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return 124, "таймаут"
    return p.returncode, p.stdout + p.stderr


def base_env(stand: Path) -> dict:
    """Окружение без боевых дверей: только то, что стенд задаёт сам."""
    home = stand / "home"
    home.mkdir(exist_ok=True)
    return {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LC_ALL": "C.UTF-8",
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"), "PYTHONDONTWRITEBYTECODE": "1"}


def case_selftest_stays_in_stand(tmp: Path) -> None:
    print("— S1: самотест не зовёт писателя тревог и дверь канала дерева кода —")
    stand = tmp / "s1"
    stand.mkdir()
    tree = build_tree(stand, door_code=1)
    prod = stand / "prod"
    passport(prod / "install.conf", tree, prod / "log", prod / "hb")
    (prod / "harness.conf").write_text('HEARTBEAT_PERIODS="real:10"\n', encoding="utf-8")
    (prod / "log").mkdir()
    # Как gates.sh: PROJECT_DIR дерева в окружении; корень установки — «боевой» стенда.
    env = base_env(stand) | {"PROJECT_DIR": str(tree), "HARNESS_HOME": str(prod)}
    rc, out = run(["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh"), "--selftest"], env)
    check("S1·самотест на стенде проходит (стенд жив)", rc == 0 and "САМОТЕСТ ПРОЙДЕН" in out,
          f"rc={rc}; вывод: {out[-900:]}")

    writer = calls_of(stand / "writer-calls.jsonl")
    check("S1·писатель тревог дерева кода не позван самотестом", not writer,
          f"позван {len(writer)} раз: " + "; ".join(" ".join(c["argv"][:2]) + f" (паспорт {c['conf']})"
                                                     for c in writer))
    leaked = sorted(str(p.relative_to(prod)) for p in (prod / "log").rglob("*"))
    check("S1·«боевой» LOG_DIR стенда не тронут самотестом", not leaked, f"появились: {leaked}")
    door = stand / "door-calls.log"
    door_calls = door.read_text(encoding="utf-8").splitlines() if door.is_file() else []
    check("S1·дверь канала дерева кода не позвана самотестом (сводка-подделка не ушла бы владельцу)",
          not door_calls, f"позвана {len(door_calls)} раз: {[c[:80] for c in door_calls]}")


def case_resolve_names_outside_table(tmp: Path) -> None:
    print("— S2: прогон гасит открытые dead:* с именами вне таблицы —")
    stand = tmp / "s2"
    stand.mkdir()
    tree = build_tree(stand, door_code=0)
    log_dir, hb = stand / "log", stand / "hb"
    log_dir.mkdir()
    hb.mkdir()
    passport(stand / "install.conf", tree, log_dir, hb)
    (stand / "harness.conf").write_text('HEARTBEAT_PERIODS="alpha:10 beta:10"\n', encoding="utf-8")
    old = 1_700_000_000
    for name in (".install-stamp", "alpha", "beta"):
        (hb / name).touch()
    for name in (".install-stamp", "beta"):
        os.utime(hb / name, (old, old))
    opened = ["heartbeat-watch:dead:ghost", "heartbeat-watch:dead:beta", "other-watch:dead:ghost"]
    (log_dir / JOURNAL).write_text("".join(
        json.dumps({"ts": "2026-10-29T06:58:51+05:00", "ключ": k, "событие": "заведена",
                    "id": "hr.alert-" + k.replace(":", "-"), "сторож": k.split(":")[0], "почему": ""},
                   ensure_ascii=False) + "\n" for k in opened), encoding="utf-8")
    env = base_env(stand) | {"HARNESS_INSTALL_CONF": str(stand / "install.conf"),
                             "HARNESS_CONF": str(stand / "harness.conf")}
    rc, out = run(["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh")], env)
    calls = [c["argv"] for c in calls_of(stand / "writer-calls.jsonl")]
    resolved = {a[1] for a in calls if a[:1] == ["--resolve"]}
    raised = {a[1] for a in calls if a[:1] == ["--key"]}
    said = f"rc={rc}; зовы писателя: {calls}; вывод: {out[-400:]}"

    check("S2·стенд жив: живая alpha гасит свою тревогу", "heartbeat-watch:dead:alpha" in resolved, said)
    check("S2·мёртвая beta из таблицы заведена и не погашена",
          "heartbeat-watch:dead:beta" in raised and "heartbeat-watch:dead:beta" not in resolved, said)
    check("S2·открытая heartbeat-watch:dead:ghost (имени нет в HEARTBEAT_PERIODS) погашена",
          "heartbeat-watch:dead:ghost" in resolved, said)
    check("S2·тревога чужого сторожа other-watch:dead:ghost не тронута",
          "other-watch:dead:ghost" not in resolved, said)


def dead_line(out: str, name: str) -> bool:
    return any(line.startswith(f"• {name} — МЁРТВ") for line in out.splitlines())


def case_threshold_multiplier(tmp: Path) -> None:
    print("— S3: порог «мёртв» = период × множитель метки из файла множителей —")
    stand = tmp / "s3"
    stand.mkdir()
    tree = build_tree(stand, door_code=1)
    log_dir, hb = stand / "log", stand / "hb"
    log_dir.mkdir()
    hb.mkdir()
    passport(stand / "install.conf", tree, log_dir, hb)
    (stand / "harness.conf").write_text(
        'HEARTBEAT_PERIODS="backup:1440 nightly-gates:1440"\n', encoding="utf-8")
    mult = stand / "system-jobs.yaml"
    mult.write_text("запас-порога:\n  backup: 1\n  nightly-gates: 2\n", encoding="utf-8")
    env = base_env(stand) | {"HARNESS_INSTALL_CONF": str(stand / "install.conf"),
                             "HARNESS_CONF": str(stand / "harness.conf"),
                             "HEARTBEAT_MULT_FILE": str(mult), "HEARTBEAT_DRY_SEND": "1"}
    demon = ["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh")]

    # Возраст — минутами: «25 hours ago» touch понимает иначе, чем ждёшь.
    def age(name: str, minutes: int) -> None:
        subprocess.run(["touch", "-d", f"{minutes} minutes ago", str(hb / name)], check=True)

    age(".install-stamp", 10_000)
    age("backup", 1500)
    age("nightly-gates", 1500)
    rc, out = run(demon, env)
    said = f"rc={rc}; вывод: {out[-700:]}"
    check("S3·стенд жив: прогон прошёл, сводка в выводе", rc == 0 and "Утренняя сводка" in out, said)
    check("S3·backup 25 ч при периоде 24 ч (×1) — МЁРТВ", dead_line(out, "backup"), said)
    check("S3·nightly-gates 25 ч при периоде 24 ч (×2) — жив", rc == 0 and not dead_line(out, "nightly-gates"), said)
    # Стенд не дотянулся до боевого: тревоги и дверь не зовутся (DRY_SEND),
    # боевые каталоги в выводе не названы. Что метки читаются из стенда,
    # доказывают сами вердикты выше: возраст задан только меткам стенда.
    leaked = calls_of(stand / "writer-calls.jsonl") or (stand / "door-calls.log").exists()
    check("S3·стенд не вышел наружу: ни писателя тревог, ни двери, ни боевых каталогов",
          not leaked and "/var/log/harness" not in out and "/var/lib/harness" not in out, said)

    age("nightly-gates", 2940)
    rc, out = run(demon, env)
    check("S3·nightly-gates 49 ч при периоде 24 ч (×2) — МЁРТВ", dead_line(out, "nightly-gates"),
          f"rc={rc}; вывод: {out[-700:]}")

    # Файл множителей есть, но не читается: молча вернуть всем ×2 значило бы
    # растянуть тревогу о страховке на лишние сутки.
    mult.chmod(0)
    try:
        rc, out = run(demon, env)
    finally:
        mult.chmod(0o600)
    check("S3·нечитаемый файл множителей — громкий отказ (код ≠ 0, сводки нет)",
          rc != 0 and "Утренняя сводка" not in out, f"rc={rc}; вывод: {out[-700:]}")


def case_failing_last_run(tmp: Path) -> None:
    print("— S4: свежая метка, но последний запуск вышел кодом вне законных — падающий —")
    stand = tmp / "s4"
    stand.mkdir()
    tree = build_tree(stand, door_code=1)
    log_dir, hb = stand / "log", stand / "hb"
    log_dir.mkdir()
    hb.mkdir()
    passport(stand / "install.conf", tree, log_dir, hb)
    names = "crashy steady healed paused verdict wrongcode restarted rerunfail"
    (stand / "harness.conf").write_text(f'HEARTBEAT_PERIODS="{" ".join(n + ":10" for n in names.split())}"\n',
                                        encoding="utf-8")
    for name in (".install-stamp", *names.split()):
        (hb / name).touch()
    # Законные коды — ДАННЫЕ библиотеки: общие (пауза) и поле записи (вердикт демона).
    library = stand / "process-library.json"
    library.write_text(json.dumps({"общие_законные_коды_выхода": [78], "процессы": [
        {"id": "verdict", "законные_коды_выхода": [1]},
        {"id": "wrongcode", "законные_коды_выхода": [1]}]}, ensure_ascii=False), encoding="utf-8")

    def end(ident: str, rc: int) -> str:
        return json.dumps({"event": "process.end", "data": {"id": ident, "pid": 1, "rc": rc}}) + "\n"

    def start(ident: str) -> str:
        return json.dumps({"event": "process.start", "data": {"id": ident, "pid": 2}}) + "\n"
    # healed: упал, потом вышел чисто — судится ПОСЛЕДНИЙ запуск.
    # restarted: убит (143), перезапуск ещё идёт — код убитого уже не о нём.
    # rerunfail: убит, перезапущен и перезапуск упал — падающий.
    (log_dir / "process-runs.jsonl").write_text(
        end("crashy", 1) + end("steady", 0) + end("healed", 1) + end("healed", 0)
        + end("paused", 78) + end("verdict", 1) + end("wrongcode", 2)
        + end("restarted", 143) + start("restarted")
        + end("rerunfail", 143) + start("rerunfail") + end("rerunfail", 1), encoding="utf-8")
    env = base_env(stand) | {"HARNESS_INSTALL_CONF": str(stand / "install.conf"),
                             "HARNESS_CONF": str(stand / "harness.conf"), "HEARTBEAT_DRY_SEND": "1",
                             "HARNESS_PROCESS_LIBRARY_JSON": str(library)}
    rc, out = run(["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh")], env)
    said = f"rc={rc}; вывод: {out[-900:]}"

    def falls(name: str) -> bool:
        return any(line.startswith(f"• {name} — ПАДАЕТ") for line in out.splitlines())
    check("S4·crashy (rc=1, кода в библиотеке нет) — падающий, назван в сводке", falls("crashy"), said)
    check("S4·wrongcode (rc=2, законен только 1) — падающий", falls("wrongcode"), said)
    check("S4·steady (rc=0) не падающий", not falls("steady"), said)
    check("S4·healed (упал, затем rc=0) не падающий", not falls("healed"), said)
    check("S4·paused (rc=78, общий законный код) не падающий", not falls("paused"), said)
    check("S4·verdict (rc=1, законен по полю записи) не падающий", not falls("verdict"), said)
    check("S4·restarted (убит 143, перезапуск идёт) не падающий", not falls("restarted"), said)
    check("S4·rerunfail (убит, перезапуск вышел кодом 1) — падающий", falls("rerunfail"), said)
    check("S4·сводка: живых 5, мёртвых нет, с ошибкой 3", "живых 5, МЁРТВЫХ нет, с ошибкой 3" in out, said)


def case_shipped_legal_codes(tmp: Path) -> None:
    """S6: общие законные коды — из ПОСТАВЛЯЕМОЙ библиотеки, не из выдумки стенда.
    Лимит подписки (77) и пауза (78) — не падение; код 1 без записи — падение."""
    print("— S6: поставляемая библиотека: 77 (лимит подписки) и 78 — не падение —")
    shipped = next((p for p in (ROOT / "harness" / "config" / "process-library.json",
                                ROOT / "config" / "process-library.json") if p.is_file()), None)
    check("S6·поставляемая библиотека найдена", shipped is not None, str(ROOT))
    if shipped is None:
        return
    stand = tmp / "s6"
    stand.mkdir()
    tree = build_tree(stand, door_code=1)
    log_dir, hb = stand / "log", stand / "hb"
    log_dir.mkdir()
    hb.mkdir()
    passport(stand / "install.conf", tree, log_dir, hb)
    names = ("limited", "paused", "crashy")
    (stand / "harness.conf").write_text(f'HEARTBEAT_PERIODS="{" ".join(n + ":10" for n in names)}"\n',
                                        encoding="utf-8")
    for name in (".install-stamp", *names):
        (hb / name).touch()
    (log_dir / "process-runs.jsonl").write_text("".join(
        json.dumps({"event": "process.end", "data": {"id": ident, "pid": 1, "rc": rc}}) + "\n"
        for ident, rc in (("limited", 77), ("paused", 78), ("crashy", 1))), encoding="utf-8")
    env = base_env(stand) | {"HARNESS_INSTALL_CONF": str(stand / "install.conf"),
                             "HARNESS_CONF": str(stand / "harness.conf"), "HEARTBEAT_DRY_SEND": "1",
                             "HARNESS_PROCESS_LIBRARY_JSON": str(shipped)}
    rc, out = run(["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh")], env)
    said = f"rc={rc}; вывод: {out[-900:]}"

    def falls(name: str) -> bool:
        return any(line.startswith(f"• {name} — ПАДАЕТ") for line in out.splitlines())
    check("S6·crashy (rc=1) — падающий: условие стенда создано", falls("crashy"), said)
    check("S6·limited (rc=77, лимит подписки) не падающий", not falls("limited"), said)
    check("S6·paused (rc=78) не падающий", not falls("paused"), said)


def case_door_codes(tmp: Path) -> None:
    """S5: вложением сводка уходит только при отказе ПРАВИЛ (код 4), не при сбое связи (1).

    Код 1 двери — канал лёг или вызов кривой: вложение через тот же лёгший канал
    не уйдёт, а файл-сирота сводки ляжет в журнал. Код 4 — канал исправен, текст
    не годится: перечень мёртвых уходит документом.
    """
    print("— S5: вложение сводки — только при отказе правил (4), при сбое связи (1) — нет —")
    for code, want_file in ((1, False), (4, True)):
        stand = tmp / f"s5-{code}"
        stand.mkdir()
        tree = build_tree(stand, door_code=code)
        log_dir, hb = stand / "log", stand / "hb"
        log_dir.mkdir()
        hb.mkdir()
        passport(stand / "install.conf", tree, log_dir, hb)
        (stand / "harness.conf").write_text('HEARTBEAT_PERIODS="alpha:10"\n', encoding="utf-8")
        for name in (".install-stamp", "alpha"):
            (hb / name).touch()
        env = base_env(stand) | {"HARNESS_INSTALL_CONF": str(stand / "install.conf"),
                                 "HARNESS_CONF": str(stand / "harness.conf")}
        rc, out = run(["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh")], env)
        door = stand / "door-calls.log"
        calls = door.read_text(encoding="utf-8").splitlines() if door.is_file() else []
        said = f"rc={rc}; зовы двери: {[c[:80] for c in calls]}; вывод: {out[-400:]}"
        check(f"S5·код {code}: условие создано — дверь позвана текстом сводки",
              bool(calls) and not calls[0].startswith("--file"), said)
        sent_file = any(c.startswith("--file") for c in calls)
        check(f"S5·код {code}: вложение {'шлётся' if want_file else 'НЕ шлётся'}",
              sent_file == want_file, said)
        check(f"S5·код {code}: недоставка — прогон проваленный (rc≠0)", rc != 0, said)


def run_summary(stand: Path, unit_state: str, guard_log: str, prepare=lambda tree, log_dir: None) -> tuple[int, str, str]:
    """Утренняя сводка при живых метках: (код, вывод, сказанное двери). prepare правит стенд до прогона."""
    stand.mkdir()
    tree = build_tree(stand, door_code=0)
    log_dir, hb, tools = stand / "log", stand / "hb", stand / "bin"
    for folder in (log_dir, hb, tools):
        folder.mkdir()
    passport(stand / "install.conf", tree, log_dir, hb)
    with open(stand / "install.conf", "a", encoding="utf-8") as fh:
        fh.write('TG_CHANNEL_VARIANT="B"\n')
    (stand / "harness.conf").write_text('HEARTBEAT_PERIODS="alpha:10"\n', encoding="utf-8")
    for mark in (".install-stamp", "alpha"):
        (hb / mark).touch()
    systemctl = tools / "systemctl"
    systemctl.write_text(f"#!/bin/sh\necho {unit_state}\n", encoding="utf-8")
    systemctl.chmod(0o755)
    if guard_log:
        (log_dir / "guard_exceptions.log").write_text(guard_log, encoding="utf-8")
    prepare(tree, log_dir)
    env = base_env(stand) | {"HARNESS_INSTALL_CONF": str(stand / "install.conf"),
                             "HARNESS_CONF": str(stand / "harness.conf")}
    env["PATH"] = f"{tools}:{env['PATH']}"
    rc, out = run(["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh")], env)
    door = stand / "door-calls.log"
    return rc, out, door.read_text(encoding="utf-8") if door.is_file() else ""


def case_summary_kind(tmp: Path) -> None:
    """S7: вид сводки судит вся сводка: «⚠» при живых демонах — авария, а не отчёт под капот."""
    print("— S7: беда в сводке при живых метках уходит аварией, спокойная — отчётом —")
    slow, door, fall = (json.dumps({"ts": 1.5, "reason": reason, "detail": '"reason": "сторож не успел"'}, ensure_ascii=False)
                        for reason in ("сторож не успел", "дверь: удаление данных", "исключение внутри сторожа"))
    empty, garbled = (json.dumps({"ts": 1.5, "reason": "битый JSON на stdin", "detail": f"беда; на входе байт: {size}"},
                                 ensure_ascii=False) for size in (0, 70))
    unread = json.dumps({"ts": 1.5, "reason": "исключение в сторож чтения секретов", "detail": "беда"}, ensure_ascii=False)
    for name, unit_state, guard_log, want, phrase in (
            ("спокойная", "active", "", "отчёт", "НЕ active"),
            ("диспетчер не active", "failed", "", "авария", "НЕ active"),
            ("сторож команд падал", "active", "сбой 1\nсбой 2\n", "отчёт", "сторож команд"),
            ("сторож пропустил без суда", "active", f"{garbled}\n{unread}\n{fall}\n{empty}\n", "авария", "без проверки: 2"),
            ("сторож не успел", "active", f"{slow}\n{slow}\n{door}\n", "отчёт", "сторож команд"),
            ("сторож падал и не успел", "active", f"{slow}\n{fall}\n{door}\n", "отчёт", "сторож команд")):
        stand = tmp / ("s7-" + name.replace(" ", "-"))
        rc, out, said = run_summary(stand, unit_state, guard_log)
        detail = f"rc={rc}; дверь: {said[:500]}; вывод: {out[-300:]}"
        check(f"S7·{name}: условие создано — «{phrase}» {'нет' if want == 'отчёт' else 'есть'} в вести",
              "Утренняя сводка" in said and (phrase in said) == (want == "авария"), detail)
        if "не успел" in name:
            check(f"S7·{name}: смене — числом в журнале, владельцу — ни слова",
                  f"сторож команд: не успел за срок {guard_log.count(slow)} раз" in out and "не успел" not in said, detail)
        falls = {"сторож команд падал": 2, "сторож пропустил без суда": 4, "сторож падал и не успел": 1}.get(name, 0)
        calls = stand / "writer-calls.jsonl"
        cards = [row for row in (calls.read_text(encoding="utf-8").splitlines() if calls.is_file() else [])
                 if "heartbeat-watch:guard-fell" in row and "--resolve" not in row]
        check(f"S7·{name}: карточка смене — {'одна, с числом падений' if falls else 'нет'}",
              [f"падал {falls} раз" in row for row in cards] == ([True] if falls else []), f"{cards}; {detail}")
        check(f"S7·{name}: имени журнала владельцу нет", "guard_exceptions" not in said, detail)
        check(f"S7·{name}: --вид {want}", said.count("--вид ") == 1 and f"--вид {want}" in said, detail)


def case_guard_card_unheard(tmp: Path) -> None:
    """S8: карточка о падениях сторожа не легла или висит с прошлой сводки — говорит владельцу сама сводка."""
    print("— S8: о падениях сторожа команд узнаёт владелец, если карточка смене не сработала —")
    key, fall = "heartbeat-watch:guard-fell", "сбой 1\nсбой 2\n"

    def refuse(tree: Path, _log_dir: Path) -> None:
        (tree / "scripts" / "alert-task.py").write_text(
            "import sys\nsys.exit(5 if sys.argv[1] == '--key' else 0)\n", encoding="utf-8")

    def journal(event: str):
        return lambda _tree, log_dir: (log_dir / JOURNAL).write_text(
            json.dumps({"ключ": key, "событие": event}, ensure_ascii=False) + "\n", encoding="utf-8")

    for name, guard_log, prepare, want in (
            ("карточка не легла", fall, refuse, "карточка смене не завелась"),
            ("карточка висит, сторож падает", fall, journal("заведена"), "карточка смены о прошлых падениях ещё открыта"),
            ("карточка погашена, падение новое", fall, journal("зелёное"), ""),
            ("карточка висит, падений нет", "", journal("заведена"), "")):
        rc, out, said = run_summary(tmp / ("s8-" + name.replace(" ", "-")), "active", guard_log, prepare)
        detail = f"rc={rc}; дверь: {said[:500]}; вывод: {out[-300:]}"
        check(f"S8·{name}: владельцу — {'аварией, с числом' if want else 'ни слова'}",
              (f"сторож команд падал 2 раз, а {want}" in said and "--вид авария" in said) if want
              else "Утренняя сводка" in said and "сторож команд" not in said and "--вид отчёт" in said, detail)


def case_launch_evidence(tmp: Path) -> None:
    print("— S9: старая метка — не смерть, если обёртка службу запускала —")
    stand = tmp / "s9"
    stand.mkdir()
    tree = build_tree(stand, door_code=1)
    log_dir, hb = stand / "log", stand / "hb"
    (log_dir / "last-run").mkdir(parents=True)
    hb.mkdir()
    passport(stand / "install.conf", tree, log_dir, hb)
    (stand / "harness.conf").write_text(
        'HEARTBEAT_PERIODS="speed_mode:2 weekly:10140 monthly:44640 locked:10 stale-run:10 silent:10 lost:10 '
        'night-off:60 night-gone:60 night-on:60"\n', encoding="utf-8")
    cron = ["speed-mode", "weekly", "monthly", "locked", "stale-run", "silent", "lost"]
    night = ["night-off", "night-gone", "night-on"]
    (stand / "process-library.yaml").write_text(
        "процессы:\n" + "".join(f"  {name}: {{запуск: крон}}\n" for name in cron)
        + "".join(f"  {name}: {{запуск: служба-проверок}}\n" for name in night), encoding="utf-8")
    (stand / "process-library.json").write_text(
        '{"общие_законные_коды_выхода": [77], "процессы": []}', encoding="utf-8")
    (stand / "system-jobs.yaml").write_text(
        "запас-порога: {weekly: 1}\nзадания:\n"
        "  - {имя: speed-mode, команда: harness/demons/speed_mode.py --замер}\n", encoding="utf-8")
    now = int(time.time())
    # night-gone: метки нет вовсе.
    for name in (".install-stamp", "speed_mode", *cron[1:], "night-off", "night-on"):
        (hb / name).touch()
        os.utime(hb / name, (now - 100 * 86400,) * 2)

    def end(ident: str, rc: int, minutes: int) -> str:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - minutes * 60))
        return json.dumps({"ts": stamp, "event": "process.end", "data": {"id": ident, "pid": 1, "rc": rc}}) + "\n"
    (log_dir / "process-runs.jsonl").write_text(
        end("speed-mode", 2, 1) + end("locked", 0, 3) + end("stale-run", 0, 60), encoding="utf-8")
    (log_dir / "process-runs.jsonl.1").write_text(end("monthly", 1, 1440), encoding="utf-8")
    # Недельный запуск из журнала уже ушёл: о нём знает только файл обёртки.
    (log_dir / "last-run" / "weekly").write_text(f"{now - 5 * 86400} 1\n", encoding="utf-8")
    shims = stand / "shims"
    shims.mkdir()
    (shims / "systemctl").write_text(
        '#!/bin/sh\ncase "$*" in\n  *night-off.timer) echo disabled; exit 1 ;;\n'
        '  *night-gone.timer) echo not-found; exit 4 ;;\n  is-enabled*) echo enabled ;;\nesac\n', encoding="utf-8")
    (shims / "crontab").write_text("#!/bin/sh\ncat <<'X'\n" + "".join(
        f"{'#' if name == 'lost' else ''}* * * * *  /p/scripts/run-background.sh {name} -- /p/{name}.sh\n"
        for name in cron) + "X\n", encoding="utf-8")
    for shim in shims.iterdir():
        shim.chmod(0o755)
    env = base_env(stand) | {"HARNESS_INSTALL_CONF": str(stand / "install.conf"),
                             "HARNESS_CONF": str(stand / "harness.conf"),
                             "HARNESS_PROCESS_LIBRARY": str(stand / "process-library.yaml"),
                             "HARNESS_PROCESS_LIBRARY_JSON": str(stand / "process-library.json"),
                             "HEARTBEAT_MULT_FILE": str(stand / "system-jobs.yaml"), "HEARTBEAT_DRY_SEND": "1",
                             "HEARTBEAT_SYSTEMCTL": str(shims / "systemctl"),
                             "HEARTBEAT_CRONTAB": str(shims / "crontab")}
    rc, out = run(["bash", str(tree / "harness" / "demons" / "heartbeat-watch.sh")], env)
    lines = [line for line in out.splitlines() if line.startswith("• ")]
    said = f"rc={rc}; вывод: {out[-1800:]}"

    def told(name: str, word: str, part: str = "") -> bool:
        return any(line.startswith(f"• {name} — {word}") and part in line for line in lines)
    check("S9·speed_mode: метка старая, запуск минуту назад с кодом 2 — ПАДАЕТ",
          told("speed_mode", "ПАДАЕТ", "код 2"), said)
    check("S9·недельная: запуск помнит только файл обёртки — ПАДАЕТ", told("weekly", "ПАДАЕТ", "код 1"), said)
    check("S9·месячная: запуск в прошлой части журнала — ПАДАЕТ", told("monthly", "ПАДАЕТ", "код 1"), said)
    check("S9·код 0 без отметки успеха — БЕЗ УСПЕХА, а не здоровая", told("locked", "БЕЗ УСПЕХА", "код 0"), said)
    check("S9·последний запуск старше порога — МЁРТВ", told("stale-run", "МЁРТВ"), said)
    check("S9·ни запуска, ни свежей метки, строка крона стоит — МЁРТВ",
          told("silent", "МЁРТВ") and not told("silent", "МЁРТВ", "в расписании нет"), said)
    check("S9·строка крона снята — МЁРТВ с причиной", told("lost", "МЁРТВ", "строки в расписании нет"), said)
    check("S9·таймер проверок включён, метка старая — МЁРТВ", told("night-on", "МЁРТВ"), said)
    check("S9·таймера нет или выключен — не судятся, названы строкой",
          not told("night-off", "") and not told("night-gone", "")
          and "не стоят в расписании этой копии: night-off night-gone" in out, said)
    check("S9·счёт: живых 0, мёртвых 4, с ошибкой 4", "живых 0, МЁРТВЫХ 4, с ошибкой 4:" in out, said)


def main() -> int:
    print(f"демон: {DEMON}")
    if not DEMON.is_file():
        print(f"ПЛОХО · демона нет: {DEMON}\nитого путей 0, неудач 1")
        return 1
    only = sys.argv[sys.argv.index("--случай") + 1].split(",") if "--случай" in sys.argv else []
    with tempfile.TemporaryDirectory(prefix="heartbeat-alerts-") as tmp:
        os.chmod(tmp, 0o700)
        tmp_path = Path(tmp).resolve()
        for case in (case_selftest_stays_in_stand, case_resolve_names_outside_table,
                     case_threshold_multiplier, case_failing_last_run, case_shipped_legal_codes,
                     case_door_codes, case_summary_kind, case_guard_card_unheard, case_launch_evidence):
            if only and case.__name__ not in only:
                continue
            try:
                case(tmp_path)
            except Exception as exc:  # noqa: BLE001 — упавший стенд — неудача пробы, а не зелёный
                check(f"{case.__name__}: стенд собран", False, f"{type(exc).__name__}: {exc}")
    print(f"итого путей {paths}, неудач {failures}")
    return 0 if failures == 0 and paths > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
