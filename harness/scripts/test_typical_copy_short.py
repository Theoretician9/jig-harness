#!/usr/bin/env python3
"""Проба замка 6г «до достаточного» (check-typical-copy.py, publish.sh, release-train.py).

Владелец 15.12: «Как упростить проверку на типовой копии только до достаточного». Выборка gates.sh
стенда повторяла то, что этот же коммит прошёл в воротах поезда: 2304 с из 2583 с стены 15.12.
Короткий режим (ключ TYPICAL_COPY_DEPTH, умолчание «короткий») оставляет в воротах стенда только
проверки предмета копии (harness/config/copy-subject-checks.yaml): их наша машина не видит. Зов
gates.sh обновлятора с `--только X` стенд сужает до X ∩ выборка; пусто — зов не гоняется, итог
пуст. Установка, `update.py --поставить`, раскладка и откат идут как есть. «полный» — как раньше.

Слово владельца 15.12 21:5x: «Зачем ограничивать по времени и обрывать?». Срок
TYPICAL_COPY_TIMEOUT_SEC — сигнал, а не обрыв: шаг, что идёт долго и говорит, доходит до вердикта,
судья пишет строку на каждый шаг и строку превышения; поезд шлёт тревогу. Обрыв — только зависание:
нет вывода и роста TYPICAL_COPY_HANG_MIN, с причиной «завис на шаге X».

Отказ 6г (разбор 21:24: вывода не было нигде) — причина и хвост вывода судьи (предел по байтам)
идут в строку отказа и в находки журнала поезда; причина отказа поезда несёт первую находку.

Канал копии после обновления (копия sample-35 16.12: укладка не закоммитилась, дверь секретов отказала
tg_send.sh, канал молчал ~10 ч): после постановки судья повторяет без сети старт диспетчера копии
(загрузчик конфига копии, TG_CHAT_ID, непустой TG_TOKEN_FILE) и дверь секретов копии на зов tg_send.sh.
Обновлятор, что оставил tg_send.sh правленным вне коммита, или нечитаемый токен — красная 6г
«канал копии после обновления: …».

Сходимость (правка С5 находок копий): проверка из списка «сходимость» того же реестра, красная и до
постановки, и после, — отказ 6г. Прежде замок судил только «новую против до», и выпуск, красный сам
с собой, уходил копиям (sample-11 19.12: 12 красных ворот на v0.21.36).

Какая поломка оставит пробу зелёной: та, что видна только настоящему update.py и gates.sh (здесь
поддельные), — их судит прогон стенда 6г.
Двери живости: TYPICAL_COPY_JUDGE — судья, PUBLISH_SH — publish.sh, RELEASE_TRAIN_PY — release-train.py
(мутированные КОПИИ).

    python3 scripts/test_typical_copy_short.py
Последняя строка: `6Г ДО ДОСТАТОЧНОГО: путей N, неудач F`.
"""
import contextlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402
from split_proof import LOADER  # noqa: E402
JUDGE = Path(os.environ.get("TYPICAL_COPY_JUDGE") or HERE / "check-typical-copy.py")
PUBLISH = Path(os.environ.get("PUBLISH_SH") or HERE / "publish.sh")
TRAIN = Path(os.environ.get("RELEASE_TRAIN_PY") or HERE / "release-train.py")
UPDATER = HERE / "update.py"
CHANNEL_FILES = ("lib/config.sh", "lib/secret_read.py", "tg_send.sh")
CHANNEL_LINE = "типовая копия: канал копии после обновления: "
SAMPLE_CONF = next(path for path in (HERE.parent / "harness" / "config" / "harness.conf",
                                     HERE.parent / "config" / "harness.conf") if path.is_file())
paths = failures = 0

# Ворота копии: печатают доводы и одну красную «поддельная», итог читается.
FAKE_GATES = ('#!/bin/bash\necho "доводы: $*" | tee -a "$HARNESS_DOOR_STAND_HOME/доводы-ворот.txt"\n'
              'echo "  ПЛОХО · поддельная — код 1"\n[ -z "${FAKE_SELF_RED:-}" ] || echo "  ПЛОХО · $FAKE_SELF_RED — код 1"\necho "=== итог: 0 зелёных, 1 красных ==="\n')
FAKE_LAYOUT = '#!/bin/bash\necho "раскладка: $*" >> "$HARNESS_DOOR_STAND_HOME/раскладки.txt"\n'
# Обновлятор копии: ворота до (полный зов), раскладка, ворота после (набор S), откат раскладкой.
FAKE_UPDATER = """import os, subprocess, time
from pathlib import Path
root = Path(__file__).resolve().parent.parent
gates = str(root / "scripts" / "gates.sh")
layout = os.environ["HARNESS_STARTER"] + "/harness/razlozhit-harnes.sh"
subprocess.run(["bash", gates])
subprocess.run(["bash", layout])
subprocess.run(["bash", gates, "--только", "сторож команд|изоляция tmux"])
subprocess.run(["bash", gates, "--только", "сторож приёма"])
subprocess.run(["bash", layout, "--откат", "/архив"])
if os.environ.get("FAKE_DIRTY"):  # как у sample-35: укладка легла, а в коммит не вошла
    with open(root / "scripts" / "tg_send.sh", "a", encoding="utf-8") as sent:
        sent.write("# новая строка выпуска\\n")
for _ in range(int(os.environ.get("FAKE_SLOW", "0"))):
    print("[обновление] идёт", flush=True)
    time.sleep(0.2)
print("[обновление] поставлено: 9.9.9", flush=True)
"""


# Раскладчик сборки: зелёный, пока рядом нет файла «красный»; зовёт scripts/layout-door.py.
LAYOUT_SELFTEST = """#!/bin/bash
[ "$1" = --selftest ] || exit 9
: python3 "$HERE/scripts/layout-door.py"
[ -e "$(dirname "$0")/красный" ] || { echo "SELFTEST: зелёный"; exit 0; }
echo "  ок    первый случай"; echo "  ПЛОХО а) чужой deploy.sh перекрыт: не пакетный"; exit 1
"""


def report(ok: bool, text: str, detail="") -> None:
    global paths, failures
    paths += 1
    failures += not ok
    print(("ок    · " if ok else "КРАСН · ") + text + ("" if ok else f": {str(detail)[-600:]}"), flush=True)


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclass модуля ищет его в sys.modules
    spec.loader.exec_module(module)
    return module


def tool(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def shim(stand, *args) -> str:
    done = subprocess.run([str(stand.base / "bin" / "bash"), *args], capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL, env={**os.environ, **stand.env})
    return done.stdout + done.stderr


def release_tree(work: Path) -> Path:
    tree = work / "выпуск"
    config = tree / "harness" / "config"
    config.mkdir(parents=True)
    (config / "copy-subject-checks.yaml").write_text(
        "проверки:\n  - имя: изоляция tmux\n    предмет: машина\n  - имя: указания\n    предмет: данные\n"
        "сходимость:\n  - имя: корень установки\n    находки: [layout-three-red-gates]\n", encoding="utf-8")
    (config / "update-rollback.yaml").write_text("главные:\n  - имя: сторож команд\n", encoding="utf-8")
    (work / "карантин.yaml").write_text("карантин:\n  - гейт: признаки\n", encoding="utf-8")
    tool(tree / "harness" / "razlozhit-harnes.sh", LAYOUT_SELFTEST)
    return tree


def replace_convergence(tree: Path, text: str) -> None:
    registry = tree / "harness" / "config" / "copy-subject-checks.yaml"
    registry.write_text(registry.read_text(encoding="utf-8").split("сходимость:")[0] + text, encoding="utf-8")


def check_depth(judge, work: Path) -> None:
    report(judge.depth_of({}) == "короткий", "К1 ключа TYPICAL_COPY_DEPTH нет → короткий режим", judge.depth_of({}))
    report(judge.depth_of({"TYPICAL_COPY_DEPTH": "полный"}) == "полный",
           "К1 TYPICAL_COPY_DEPTH=полный → полный режим", judge.depth_of({"TYPICAL_COPY_DEPTH": "полный"}))
    tree = release_tree(work)
    short, data = judge.checks_of(tree, work / "карантин.yaml", "короткий")
    report(short == ["изоляция tmux", "указания"] and data == {"указания"},
           "К2 короткий: выборка — только предмет копии, без главных отката и карантина", (short, data))
    full, _ = judge.checks_of(tree, work / "карантин.yaml", "полный")
    report(full == ["изоляция tmux", "указания", "сторож команд", "признаки"],
           "К2 полный: выборка как раньше — предмет, главные, карантин", full)


def check_narrow(judge, work: Path) -> None:
    stand = judge.Stand(work / "стенд-сужения", SAMPLE_CONF)
    gates = stand.project / "scripts" / "gates.sh"
    tool(gates, FAKE_GATES)
    (stand.base / "выборка").write_text("изоляция tmux|указания", encoding="utf-8")
    stand.narrow()
    said = shim(stand, str(gates), "--только", "сторож команд|изоляция tmux")
    report("доводы: --только изоляция tmux" in said and "сторож команд" not in said.split("доводы:")[-1],
           "К3 короткий: зов --только X идёт как X ∩ выборка", said)
    said = shim(stand, str(gates), "--только", "сторож приёма")
    report("доводы:" not in said and "=== итог: 0 зелёных, 0 красных ===" in said,
           "К3 короткий: X ∩ выборка пусто — ворота не зовутся, итог пуст и читается", said)
    said = shim(stand, str(gates))
    report("доводы: --только изоляция tmux|указания" in said, "К3 полный зов — выборка стенда", said)


def judge_stand(judge, work: Path, label: str):
    stand = judge.Stand(work / label, SAMPLE_CONF)
    stand.own_process = stand.publish = lambda *args: None
    stand.relaunches, stand.own_code_gaps = (lambda: True), (lambda: [])
    tool(stand.project / "scripts" / "update.py", FAKE_UPDATER)
    tool(stand.project / "scripts" / "gates.sh", FAKE_GATES)
    tool(stand.package / "harness" / "razlozhit-harnes.sh", FAKE_LAYOUT)
    lay_channel(stand)
    return stand


def lay_channel(stand) -> None:
    """Канал копии — настоящие загрузчик конфига, дверь секретов и tg_send.sh, закоммичены в проект."""
    for rel in CHANNEL_FILES:
        (stand.project / "scripts" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(HERE / rel, stand.project / "scripts" / rel)
    project = ["git", "-C", str(stand.project), "-c", "user.name=proba", "-c", "user.email=proba@stand"]
    subprocess.run([*project, "add", *(f"scripts/{rel}" for rel in CHANNEL_FILES)], check=True, capture_output=True)
    subprocess.run([*project, "commit", "-q", "-m", "канал копии"], check=True, capture_output=True)


def run_judge(judge, work: Path, label: str, depth: str, slow: int = 0, dirty: bool = False,
              self_red: str = "", previous: str = "со списком", listed: str | None = None,
              red_layout: bool = False):
    """previous — сборка прошлого выпуска «со списком» сходимости или «без списка»; listed — текст
    списка в новой сборке вместо обычного («» — ключа нет)."""
    stand = judge_stand(judge, work, label)
    stand.env["FAKE_SLOW"] = str(slow)
    stand.env["FAKE_SELF_RED"] = self_red
    if dirty:
        stand.env["FAKE_DIRTY"] = "1"
    tree = release_tree(work / f"дерево-{label}")
    if listed is not None:
        replace_convergence(tree, listed)
    older = tree
    if previous == "без списка":
        older = release_tree(work / f"прежнее-{label}")
        replace_convergence(older, "")
    # Свой LOG_DIR: зелёная прошлого прогона сняла бы самопроверку, а запись легла бы в живой журнал.
    judge.config.log_dir = lambda: str(work / f"журналы-{label}")
    if red_layout:
        (tree / "harness" / "красный").touch()
    judge.installed_stand = lambda previous, build, servers, base: (stand, work, "прошлого выпуска")
    judge.new_updater = lambda tree: load(UPDATER, "typical_short_update")
    judge.toy_product_lines = lambda *args: []
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = judge.judge_timed(older, tree, work / f"дерево-{label}" / "карантин.yaml", None,
                                 work / f"база-{label}", "нет", depth)
    args = (stand.base / "доводы-ворот.txt").read_text(encoding="utf-8") if (stand.base / "доводы-ворот.txt").is_file() else ""
    layouts = (stand.base / "раскладки.txt").read_text(encoding="utf-8") if (stand.base / "раскладки.txt").is_file() else ""
    return code, out.getvalue(), args, layouts


def check_judge_short(judge, work: Path) -> None:
    code, said, args, layouts = run_judge(judge, work, "короткий", "короткий")
    report(code == 0 and "встал, новых красных нет" in said, "К4 короткий: постановка дошла до вердикта", (code, said))
    report("сторож команд" not in args and "сторож приёма" not in args and "доводы: --только изоляция tmux|указания" in args,
           "К4 короткий: ворота стенда «до/после» не гоняют выборку поезда — только предмет копии", args)
    report("раскладка: \n" in layouts and "раскладка: --откат /архив" in layouts,
           "К4 короткий: установка, раскладка обновления и откат зовутся как есть", layouts)
    report("режим 6г: короткий" in said, "К4 итог называет режим", said)
    report(CHANNEL_LINE not in said, "К4 канал копии после чистой постановки жив — строки отказа нет", said)
    code, said, args, layouts = run_judge(judge, work, "полный", "полный")
    report("сторож приёма" in args and "сторож команд" in args, "К5 полный: зовы обновлятора идут как есть", args)


def check_convergence(judge, work: Path) -> None:
    code, said, args, _ = run_judge(judge, work, "сходимость-красная", "короткий", self_red="корень установки")
    report(code == 1 and "новая красная «корень установки»: красна на сборке сама с собой" in said,
           "К17 БОЛЬНОЙ СЛУЧАЙ CF 19.12: проверка сходимости красна и до, и после — 6г красная", (code, said))
    calls = [line for line in args.splitlines() if "корень установки" in line]
    report(calls == ["доводы: --только изоляция tmux|указания|корень установки"],
           "К17 сходимость идёт одним зовом с выборкой стенда, постановку не удлиняет", args)
    code, said, _, _ = run_judge(judge, work, "сходимость-зелёная", "короткий")
    report(code == 0 and "проверок сходимости 1" in said, "К17 сходимость зелёная — выпуск идёт, число названо", (code, said))
    for label, listed in (("нет-ключа", ""), ("пустой", "сходимость: []\n")):
        code, said, args, _ = run_judge(judge, work, f"список-{label}", "короткий", listed=listed)
        report(code == 2 and "стенд не собрался — " in said and "«сходимость»" in said and not args,
               f"К17 новая сборка без списка ({label}) — отказ кодом 2, стенд не гоняется", (code, said))
    code, said, _, _ = run_judge(judge, work, "прежнее-без-списка", "короткий", previous="без списка")
    report(code == 0 and "проверок сходимости 1" in said,
           "К17 прежняя сборка старше списка — обновление с неё судится как обычно", (code, said))


def skipped_on_copy(names: list, dev_registry: Path) -> list:
    """Имена, которые ворота копии пропустят: проверки разработки без HARNESS_DEV_GATES=1 не идут,
    и «не прогнано» о них не печатается."""
    data = yaml.safe_load(dev_registry.read_text(encoding="utf-8")) or {}
    return sorted(set(names) & {entry["имя"] for entry in data.get("проверки") or []})


def check_registry(work: Path) -> None:
    """Имя списка, которого нет в gates.sh, стенд прочёл бы «выбрано, не прогнано» уже в поезде."""
    data = yaml.safe_load((SAMPLE_CONF.parent / "copy-subject-checks.yaml").read_text(encoding="utf-8"))
    converge = [entry["имя"] for entry in data.get("сходимость") or []]
    picker = load(HERE / "select-checks.py", "typical_short_select")
    known = {check.name for check in picker.parse_checks((HERE / "gates.sh").read_text(encoding="utf-8"))}
    report(bool(converge) and set(converge) <= known, "К18 каждая проверка сходимости есть в gates.sh",
           sorted(set(converge) - known) or "список пуст")
    subject = {entry["имя"] for entry in data["проверки"]}
    report(len(converge) == len(set(converge)) and not subject & set(converge),
           "К18 имя не повторяется и не числится предметом копии", sorted(subject & set(converge)))
    report(all(entry.get("находки") for entry in data.get("сходимость") or []),
           "К18 у каждой проверки сходимости названа находка копии")
    dev_registry = SAMPLE_CONF.parent / "gates-harness-dev.yaml"
    skipped = skipped_on_copy(converge, dev_registry)
    report(not skipped, "К18 ни одна проверка сходимости не числится проверкой разработки", skipped)
    sick = work / "проверки-разработки.yaml"
    sick.write_text(dev_registry.read_text(encoding="utf-8") + f'  - имя: "{converge[0]}"\n    почему: проба\n',
                    encoding="utf-8")
    report(skipped_on_copy(converge, sick) == [converge[0]],
           "К18 БОЛЬНОЙ СЛУЧАЙ: имя списка внесено в проверки разработки — названо", skipped_on_copy(converge, sick))


def layout_modules(tree: Path) -> None:
    door = 'import layout_table\nPARTS = ("write",)\n' + LOADER.format(head="layout_door_", name="layout-door.py")
    for rel, text in (("scripts/layout-door.py", door), ("scripts/other.py", "x = 1\n"),
                      ("scripts/lib/layout_door_write.py", "y = 1\n"),
                      ("scripts/lib/layout_table.py", 'NAME = "layout-table.yaml"\n'),
                      ("config/layout-table.yaml", "пути: []\n")):
        (tree / "harness" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / "harness" / rel).write_text(text, encoding="utf-8")


def check_layout_inputs(judge, work: Path) -> None:
    (work / "входы").mkdir()
    tree = release_tree(work / "входы")
    layout_modules(tree)
    judge.config.log_dir = lambda: str(work / "журналы-входов")
    judge.judge_update = lambda *args: 0
    ran = []
    judge.layout_selftest = lambda *args: ran.append(1) or ""

    def judged() -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            judge.judge(tree, tree, work / "к", None, work / "б")
        return out.getvalue()

    root = tree / "harness"
    inputs = judge.layout_inputs(root)
    report(inputs == ["config/layout-table.yaml", "razlozhit-harnes.sh", "scripts/layout-door.py",
                      "scripts/lib/layout_door_write.py", "scripts/lib/layout_table.py"],
           "К16 входы — разбором: раскладчик, что он зовёт, модули, части разрезанной двери и таблица", inputs)
    (tree / "VERSION").write_text("0.9.9\n", encoding="utf-8")
    judged()
    (root / "scripts" / "other.py").write_text("x = 2\n", encoding="utf-8")
    said = judged()
    report(len(ran) == 1 and "входы прежние, зелёная выпуска 0.9.9" in said,
           "К16 правка мимо входов — самопроверка не гонится, назван выпуск зелёной", (ran, said))
    for number, rel in enumerate(inputs, 2):
        with (root / rel).open("a", encoding="utf-8") as handle:
            handle.write("# правка\n")
        judged()
        report(len(ran) == number, f"К16 правка входа {rel} — самопроверка гонится", ran)
    (root / "config" / "новый").mkdir()
    judged()
    report(len(ran) == 7, "К16 новый каталог пакета — самопроверка гонится", ran)
    judge.layout_selftest = lambda *args: ran.append(1) or "код 1"
    (root / "razlozhit-harnes.sh").write_text("красный\n", encoding="utf-8")
    judged()
    judged()
    report(len(ran) == 9, "К16 красная не запоминается: следующий ход гонит снова", ran)


def check_layout(judge, work: Path) -> None:
    code, said, _, _ = run_judge(judge, work, "раскладчик-зелёный", "короткий")
    report(code == 0 and "самопроверка раскладчика сборки зелёная" in said,
           "К15 самопроверка раскладчика сборки прогнана и названа", (code, said))
    code, said, _, _ = run_judge(judge, work, "раскладчик-красный", "короткий", red_layout=True)
    report(code == 1 and "новая красная «самотест раскладчика»" in said and "ПЛОХО а) чужой deploy.sh" in said,
           "К15 БОЛЬНОЙ СЛУЧАЙ 0.23.11: обновление зелёное, самопроверка раскладчика красная — 6г отказ "
           "со строкой «ПЛОХО»", (code, said))


def check_channel(judge, work: Path) -> None:
    code, said, _, _ = run_judge(judge, work, "канал-sample-35", "короткий", dirty=True)
    report(code == 1 and CHANNEL_LINE in said and "встал, новых красных нет" not in said,
           "К13 БОЛЬНОЙ СЛУЧАЙ sample-35: tg_send.sh после постановки вне коммита — 6г красная, причина названа",
           (code, said))
    stand = judge_stand(judge, work, "канал-токен")
    gaps = stand.channel_gaps()
    report(gaps == [], "К14 канал стенда с токеном и чистым tg_send.sh жив", gaps)
    token = next((stand.base / "секреты").iterdir())
    token.unlink()
    gaps = stand.channel_gaps()
    report(len(gaps) == 1 and "TG_TOKEN_FILE" in gaps[0] and token.name not in gaps[0],
           "К14 БОЛЬНОЙ СЛУЧАЙ: секрет канала не читается — названо, имя файла не печатается", gaps)


def check_hang(judge, work: Path) -> None:
    judge.hang_seconds = lambda: 1.0
    judge.POLL_SEC = 0.1
    talker = [sys.executable, "-c", "import time\nfor i in range(8):\n    print(i, flush=True); time.sleep(0.3)"]
    try:
        with judge.step("говорящий"):
            done = judge.run(talker, dict(os.environ))
        report(done.returncode == 0 and done.stdout.split() == [str(i) for i in range(8)],
               "К6 шаг дольше предела зависания, но с выводом — доходит до конца", done.stdout)
    except Exception as trouble:  # noqa: BLE001 — проба называет сломанное
        report(False, "К6 шаг дольше предела зависания, но с выводом — доходит до конца", trouble)
    started = time.monotonic()
    try:
        with judge.step("молчащий"):
            judge.run(["sleep", "30"], dict(os.environ))
        report(False, "К7 молчащий шаг обрывается с причиной", "не оборван")
    except judge.Hung as hung:
        report("завис на шаге «молчащий»" in str(hung) and time.monotonic() - started < 10,
               "К7 молчащий шаг обрывается с причиной «завис на шаге X»", hung)
    watched = work / "растёт"
    watched.mkdir()
    grower = [sys.executable, "-c", f"import time\nfor i in range(8):\n    open('{watched}/f', 'a').write('x'); time.sleep(0.3)"]
    try:
        with judge.step("растущий"):
            done = judge.run(grower, dict(os.environ), watch=watched)
        report(done.returncode == 0, "К8 шаг без вывода, но с ростом журналов — не обрывается", done.returncode)
    except judge.Hung as hung:
        report(False, "К8 шаг без вывода, но с ростом журналов — не обрывается", hung)


def check_overrun(judge, work: Path) -> None:
    judge.hang_seconds = lambda: 30.0
    judge.update_timeout = lambda: 1
    code, said, _, _ = run_judge(judge, work, "медленный", "короткий", slow=8)
    report(code == 0 and "встал, новых красных нет" in said,
           "К9 медленная постановка за сроком доходит до вердикта (не обрыв)", (code, said))
    report(re.search(r"типовая копия: шаг «постановка» — \d+ с", said) is not None,
           "К9 строка шага с секундами", said)
    report(re.search(r"типовая копия: превышение срока: всего \d+ с при сроке 1 с .*шаг «постановка»", said) is not None,
           "К9 строка превышения называет срок и самый долгий шаг", said)
    judge.update_timeout = lambda: 10 ** 6
    code, said, _, _ = run_judge(judge, work, "в-срок", "короткий")
    report("превышение срока" not in said, "К9 в сроке — строки превышения нет", said)


def publish_function(name: str) -> str:
    text = demon_parts.text_at(PUBLISH)
    body = re.search(rf"(?ms)^{name}\(\) \{{.*?^\}}$", text)
    tail = re.search(r"(?m)^TYPICAL_TAIL_BYTES=.*$", text)
    return (tail.group(0) + "\n" if tail else "") + (body.group(0) if body else "")


def check_refusal(work: Path) -> None:
    lib = publish_function("typical_refusal")
    report("typical_refusal()" in lib, "К10 функция typical_refusal есть в publish.sh", lib[:200])
    said = ("типовая копия: проверок 2\n" + "шум\n" * 3000
            + "типовая копия: стенд не собрался — завис на шаге «постановка»: нет вывода и роста 40 мин\n"
            + "типовая копия: шаг «постановка» — 3832 с\n")
    out_file = work / "вывод-судьи.txt"
    out_file.write_text(said, encoding="utf-8")
    done = subprocess.run(["bash", "-c", lib + '\ntypical_refusal 2 "$(cat "$1")"', "_", str(out_file)],
                          capture_output=True, text=True, timeout=30)
    lines = done.stdout.splitlines()
    report(bool(lines) and lines[0].startswith("код 2: типовая копия: стенд не собрался — завис на шаге «постановка»"),
           "К10 первая строка — код и причина отказа судьи", done.stdout[:300] + done.stderr)
    report(len(done.stdout.encode()) < 2600 and "шаг «постановка» — 3832 с" in done.stdout,
           "К10 хвост вывода — в пределе по байтам и с концом вывода", len(done.stdout.encode()))
    out_file.write_text("типовая копия: проверок 2\n" + CHANNEL_LINE + "дверь секретов отказала tg_send.sh\n"
                        "типовая копия: шаг «канал копии» — 1 с\n", encoding="utf-8")
    done = subprocess.run(["bash", "-c", lib + '\ntypical_refusal 1 "$(cat "$1")"', "_", str(out_file)],
                          capture_output=True, text=True, timeout=30)
    report(done.stdout.startswith("код 1: " + CHANNEL_LINE + "дверь секретов"),
           "К10 мёртвый канал копии — причина отказа 6г", done.stdout[:300] + done.stderr)
    done = subprocess.run(["bash", "-c", lib + '\ntypical_refusal 143 ""'], capture_output=True, text=True, timeout=30)
    report(done.stdout.startswith("код 143: судья 6г кончился без вывода"),
           "К10 судья оборван без вывода — причина названа кодом", done.stdout)
    # Замок целиком: судья выходит кодом 1 с меткой — метка в строке отказа и в находках хода поезда.
    judged = work / "судья-с-меткой.txt"
    judged.write_text("типовая копия: проверок 2\nтиповая копия: новая красная «метка-6г»: причина\n"
                      "типовая копия: шаг «постановка» — 12 с\n", encoding="utf-8")
    stubs = ('say() { printf "%s\\n" "$*"; }\nproverit_zapis_propuska() { return 1; }\n'
             'release_commit() { printf "выпуск\\n"; }\ngit() { return 0; }\ntar() { cat > /dev/null; }\n'
             'typical_taken() { return 1; }\n'
             'typical_verdict() { cat "$JUDGED"; return 1; }\ntrain_stage() { :; }\n')
    script = (lib + "\n" + publish_function("typical_step_lines") + "\n" + publish_function("lock_typical_copy")
              + "\n" + publish_function("typical_background_join") + "\n" + stubs
              + 'lock_typical_copy /нет-сборки; echo "rc=$?"\n'
              + 'TYPICAL_BG_OUT="$OUT"; lock_typical_copy /нет-сборки > "$OUT"; (exit 1) & TYPICAL_BG_PID=$!\n'
              + 'typical_background_join > /dev/null; echo "находки=$TRAIN_FINDINGS"\n')
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "JUDGED": str(judged), "OUT": str(work / "фон-6г.txt")})
    said = done.stdout
    refusal = next((line for line in said.splitlines() if line.startswith("ОТКАЗ:")), "")
    report("rc=1" in said and "причина 6г: код 1: типовая копия: новая красная «метка-6г»" in refusal,
           "К10 замок 6г: строка отказа несёт код и метку судьи", said + done.stderr)
    report("замок 6г · типовая копия: шаг «постановка» — 12 с" in said,
           "К10 замок 6г: строки шагов судьи — наружу", said)
    report("находки=замок 6г: код 1: типовая копия: новая красная «метка-6г»" in said,
           "К10 фон 6г: отказ — причина и хвост в находках хода поезда", said + done.stderr)


def check_train(work: Path) -> None:
    train = load(TRAIN, "release_train_short")
    why = train.refusal_reason({"состояние": "чек-лист", "находки": ["замок 6г: код 2: типовая копия: завис"]})
    report(why == "publish.sh: чек-лист — замок 6г: код 2: типовая копия: завис",
           "К11 причина отказа поезда несёт первую находку", why)
    report(train.refusal_reason({"состояние": "чек-лист"}) == "publish.sh: чек-лист",
           "К11 без находок — причина как раньше", train.refusal_reason({"состояние": "чек-лист"}))
    sent, cards = [], []
    turn = object()
    # Весть ждёт конца хода строкой журнала поезда; подставная запись не пускает пробу в боевой журнал.
    train.record = lambda ctx, event, data: sent.append(data[train.OVERRUN_NEWS])
    train.card = lambda ctx, key, title, text: cards.append((key, text))
    output = ("замок 6г · типовая копия: шаг «постановка» — 3700 с\n"
              "замок 6г · типовая копия: превышение срока: всего 3832 с при сроке 3600 с "
              "(ключ TYPICAL_COPY_TIMEOUT_SEC); дольше всех — шаг «постановка» 3700 с\n")
    train.warn_typical_overrun(turn, output)
    report(len(sent) == 1 and "превышение срока: всего 3832 с" in sent[0] and "шаг «постановка» — 3700 с" in sent[0]
           and cards and cards[0][0].startswith("release-train:"),
           "К12 превышение срока 6г — тревога поезда в канал с разбивкой по шагам и карточка", (sent, cards))
    sent.clear()
    train.warn_typical_overrun(turn, "замок 6г · типовая копия: шаг «постановка» — 30 с\n")
    report(not sent, "К12 без превышения тревоги нет", sent)


def check_halves(judge, work: Path) -> None:
    """Две машины: стенд обновления и игрушка судятся порознь, общий вердикт кэш отдаёт другому процессу."""
    (work / "половины").mkdir()
    tree = release_tree(work / "половины")
    judge.config.log_dir = lambda: str(work / "журналы-половин")
    judge.installed_stand = lambda *args: (None, tree, "прошлого выпуска")
    red = f"типовая копия: новая красная «{judge.TOY_RED}»: выкат"
    toy, updates = [red], []
    judge.toy_product_lines = lambda *args: list(toy)
    judge.judge_update = lambda *args: updates.append(args[-1]) or 0

    def call(*argv: str, stdin: str = "") -> tuple:
        out, saved = io.StringIO(), (sys.argv, sys.stdin)
        sys.argv, sys.stdin = ["judge", "--старое", str(tree), "--новое", str(tree), *argv], io.StringIO(stdin)
        try:
            with contextlib.redirect_stdout(out):
                return judge.main(), out.getvalue()
        finally:
            sys.argv, sys.stdin = saved

    code, said = call("--игрушка", "только")
    report(code == 1 and red in said and not updates, "К19 только игрушка: красная — код 1, обновление не судится",
           (code, said, updates))
    toy[:] = ["типовая копия с продуктом-игрушкой: выкат жив"]
    report(call("--игрушка", "только")[0] == 0, "К19 только игрушка: зелёная — код 0")
    call("--игрушка", "нет")
    report(updates == ["нет"], "К19 без игрушки: обновление судится и знает, что игрушка не здесь", updates)
    report(call("--из-кэша")[0] == judge.NOT_CACHED, "К19 половина вердикта в кэш не ложится — код «нет в кэше»")
    call("--запомнить", "1", stdin="красная\n")
    report(call("--из-кэша")[0] == judge.NOT_CACHED, "К19 красный вердикт из кэша не отдаётся")
    call("--запомнить", "0", stdin="обе половины зелёные\n")
    code, said = call("--из-кэша")
    report(code == 0 and "обе половины зелёные" in said, "К19 общий зелёный вердикт отдан без стенда", (code, said))


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="proba-typical-short-"))
    try:
        judge = load(JUDGE, "typical_copy_judge_short")
        for check in (lambda: check_depth(judge, work), lambda: check_narrow(judge, work),
                      lambda: check_judge_short(judge, work), lambda: check_channel(judge, work),
                      lambda: check_convergence(judge, work), lambda: check_registry(work),
                      lambda: check_layout(judge, work),
                      lambda: check_layout_inputs(load(JUDGE, "typical_copy_judge_inputs"), work),
                      lambda: check_halves(load(JUDGE, "typical_copy_judge_halves"), work),
                      lambda: check_hang(judge, work),
                      lambda: check_overrun(judge, work), lambda: check_refusal(work),
                      lambda: check_train(work)):
            try:
                check()
            except Exception as trouble:  # noqa: BLE001 — проба называет сломанное, а не падает на первом
                report(False, "случай упал исключением", f"{type(trouble).__name__}: {trouble}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"6Г ДО ДОСТАТОЧНОГО: путей {paths}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
