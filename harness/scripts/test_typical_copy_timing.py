#!/usr/bin/env python3
"""Проба меры стенда типовой копии (check-typical-copy.py, мера времени обновления).

Стенд мерит обновлятор, а не себя: полный зов gates.sh идёт выборкой стенда, зов с доводами
(`--только S` от update.py) — как есть; крюк «между-воротами» срабатывает перед раскладкой, а не
после первого зова ворот (при основе из итога ворот до нет); основа того же sha подкладывается
ночной строкой итога; в итоге стенда — стена постановки, зовы ворот и признак «≤15 мин и 0
полных зовов». Контракт — в каталоге задачи (контракт-ф5.md §5).

Без постановки: подмена bash стенда зовётся прямо, gates.sh и раскладка — поддельные; основу
судит choose_base настоящего update.py этого дерева. judge идёт целиком на поддельной постановке
(обновлятор копии — скрипт с зовами ворот через bash стенда, в том числе хвост Ф4). Секунды, не минуты.

Стена меры — до сообщения «Харнес обновлён» (зов tg_send.sh стенд пишет в сообщения.tsv, не шлёт);
хвост после него назван и в стену не входит. Основа «есть» — после переноса маркеров ORDERS.md с коммитом.

Какая поломка оставит пробу зелёной: та, что видна только настоящему update.py и orders.py — как
update.py берёт основу и шлёт ли сообщение до хвоста, переносит ли orders.py маркеры (здесь он
поддельный); их судит пробный прогон стенда.
Дверь живости: TYPICAL_COPY_JUDGE — путь судьи (мутированная КОПИЯ).

    python3 scripts/test_typical_copy_timing.py
Последняя строка: `МЕРА СТЕНДА: путей N, неудач F`.
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
JUDGE = Path(os.environ.get("TYPICAL_COPY_JUDGE") or HERE / "check-typical-copy.py")
UPDATER = HERE / "update.py"
SAMPLE_CONF = next(path for path in (HERE.parent / "harness" / "config" / "harness.conf",
                                     HERE.parent / "config" / "harness.conf") if path.is_file())
FAKE_GATES = '#!/bin/bash\necho "доводы: $*"\necho "  ПЛОХО · поддельная — код 1"\necho "=== итог: 0 зелёных, 1 красных ==="\n'
FAKE_LAYOUT = ('#!/bin/bash\n[ -e "@BASE@/крюк.txt" ] && echo "крюк до раскладки: да" '
               '|| echo "крюк до раскладки: нет"\n')
# Гейт «указания» копии: маркеры `<!-- inbox:… -->` из ORDERS.md переезжают в спутник .orders-processed.
FAKE_ORDERS = """import re
from pathlib import Path
orders, kept = Path("память/ORDERS.md"), Path("память/.orders-processed")
text = orders.read_text(encoding="utf-8")
marks = re.findall(r" ?<!-- inbox:[^ ]+ -->", text)
orders.write_text(re.sub(r" ?<!-- inbox:[^ ]+ -->", "", text), encoding="utf-8")
kept.write_text("".join(mark.strip() + "\\n" for mark in marks), encoding="utf-8")
"""
paths = failures = 0

# Постановка judge без настоящего выпуска: обновлятор копии — поддельный, его ворота идут через bash стенда.
# Основа «ночная того же sha» — та, что подложил стенд; нет её — полный зов ворот до. Затем раскладка, S
# и хвост выбора по файлам (Ф4): оба — «--только», красная каждого зова носит имя его выборки.
FAKE_UPDATER = """import json, os, subprocess
from pathlib import Path
root = Path(__file__).resolve().parent.parent
table = Path(os.environ["HARNESS_DOOR_STAND_HOME"]) / "журналы" / "ворота-итог.jsonl"
head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
rows = [json.loads(line) for line in table.read_text(encoding="utf-8").splitlines()] if table.is_file() else []
night = any(row.get("режим") == "всё" and row.get("sha") == head for row in rows)
print("[обновление] основа — ночные ворота того же sha" if night else "[обновление] основа — нет", flush=True)
gates = str(root / "scripts" / "gates.sh")
if not night:
    subprocess.run(["bash", gates])
subprocess.run(["bash", os.environ["HARNESS_STARTER"] + "/harness/razlozhit-harnes.sh"])
subprocess.run(["bash", gates, "--только", "S"])
print("[обновление] поставлено: 9.9.9", flush=True)
if os.environ.get("FAKE_SEND"):
    subprocess.run(["bash", str(root / "scripts" / "tg_send.sh"), "Харнес обновлён: 9.9.9"])
subprocess.run(["bash", gates, "--только", "хвост"])
"""
# Ворота копии для judge: выборка стенда («А|Б») идёт SELECTION_SEC и пишет свою строку итога «выборка»
# (из неё стенд делает основу того же sha); S — S_SEC. Разные секунды отличают в стене выборку стенда
# от набора обновлятора. Как настоящий gates.sh (вход в пул тяжёлых прогонов), ворота сперва зовут
# себя заново через `bash` из PATH: этот вложенный зов — не зов постановки.
SELECTION_SEC, S_SEC, TAIL_SEC = 3, 1.2, 1.6
FAKE_JUDGE_GATES = """#!/bin/bash
[ -n "${FAKE_GATES_HELD:-}" ] || FAKE_GATES_HELD=1 exec bash "$0" "$@"
if [ "$2" = "А|Б" ]; then
    sleep @SEL@
    printf '{"режим": "выборка", "sha": "%s", "прогон": "t 1", "код": 1}\\n' \\
        "$(git -C "$(dirname "$0")/.." rev-parse HEAD)" >> "$HARNESS_DOOR_STAND_HOME/журналы/ворота-итог.jsonl"
elif [ "$2" = S ]; then
    sleep @S@
elif [ "$2" = хвост ] && [ -n "${FAKE_SEND:-}" ]; then
    sleep @TAIL@
fi
echo "  ПЛОХО · ${2:-полный} — код 1"
echo "=== итог: 0 зелёных, 1 красных ==="
"""


def report(ok: bool, text: str, detail="") -> None:
    global paths, failures
    paths += 1
    failures += not ok
    print(("ок    · " if ok else "КРАСН · ") + text + ("" if ok else f": {detail}"), flush=True)


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tool(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def shim(stand, *args) -> str:
    done = subprocess.run([str(stand.base / "bin" / "bash"), *args], capture_output=True, text=True,
                          timeout=60, stdin=subprocess.DEVNULL)
    return done.stdout + done.stderr


def hook_count(stand) -> int:
    mark = stand.base / "крюк.txt"
    return len(mark.read_text(encoding="utf-8").splitlines()) if mark.is_file() else 0


def check_shim(judge, work: Path) -> None:
    stand = judge.Stand(work / "стенд", SAMPLE_CONF)
    gates = work / "проект" / "scripts" / "gates.sh"
    tool(gates, FAKE_GATES)
    layout = stand.package / "harness" / "razlozhit-harnes.sh"
    tool(layout, FAKE_LAYOUT.replace("@BASE@", str(stand.base)))
    tool(work / "чужой" / "harness" / "razlozhit-harnes.sh", "#!/bin/bash\ntrue\n")
    tool(stand.base / "между-воротами", f'#!/bin/sh\necho крюк >> "{stand.base}/крюк.txt"\n')
    (stand.base / "выборка").write_text("проверка А|проверка Б", encoding="utf-8")
    shim(stand, str(layout))   # установка прежнего выпуска: раскладка до постановки
    stand.start_watch()
    if (stand.base / "крюк.txt").is_file():
        (stand.base / "крюк.txt").unlink()

    said = shim(stand, str(gates))
    calls = stand.gate_calls()
    report("доводы: --только проверка А|проверка Б" in said and (stand.base / "ворота-1.log").is_file(),
           "П1 полный зов gates.sh → выборка стенда, ход в ворота-1.log", said)
    report(len(calls) == 1 and calls[0]["фаза"] == "до" and calls[0]["доводы"] == "" and calls[0]["полный"],
           "П1 строка зовов: фаза «до», доводы пусто, полный", calls)
    report(hook_count(stand) == 0, "П4 крюк не по номеру зова: после зова ворот 1 не звался", hook_count(stand))

    said = shim(stand, str(gates), "--только", "a|b")
    calls = stand.gate_calls()
    report("доводы: --только a|b" in said and "проверка А" not in said
           and (stand.base / "ворота-2.log").is_file(),
           "П2 зов --только идёт как есть, не выборкой стенда; ход в ворота-2.log", said)
    report(len(calls) == 2 and calls[1]["доводы"] == "--только a|b" and not calls[1]["полный"],
           "П2 строка зовов: доводы «--только a|b», не полный", calls)

    said = shim(stand, str(gates), "--что-то")
    report("доводы: --что-то" in said and len(stand.gate_calls()) == 3,
           "П3 зов с иными доводами идёт как есть и записан", said)

    shim(stand, str(layout), "--откат", "/архив")
    report(hook_count(stand) == 0, "П5 раскладка с --откат крюк не зовёт", hook_count(stand))
    shim(stand, str(work / "чужой" / "harness" / "razlozhit-harnes.sh"))
    report(hook_count(stand) == 0, "П7 раскладка чужого пакета (самотест в воротах) крюк не зовёт",
           hook_count(stand))

    said = shim(stand, str(layout))
    report("крюк до раскладки: да" in said, "П6 крюк срабатывает ДО раскладки пакета", said)
    shim(stand, str(layout))
    report(hook_count(stand) == 1, "П6 крюк — ровно один раз за постановку при двух раскладках",
           hook_count(stand))

    shim(stand, str(gates))
    calls = stand.gate_calls()
    report(len(calls) == 4 and calls[-1]["фаза"] == "после" and calls[0]["фаза"] == "до"
           and all(call["сек"] >= 0 for call in calls),
           "П8 зов ворот после раскладки — фаза «после», секунды у каждого зова", calls)
    before, after = stand.gate_runs()
    report(len(before) == 3 and len(after) == 1 and "проверка А" in after[0],
           "П8 выводы ворот поделены по фазам: до — 3, после — 1", (len(before), len(after)))

    parse = load(UPDATER, "typical_timing_update").красные_из_вывода
    stand.base_reds = None
    got = stand.before_after(parse)
    report(got[0] is not None and got[0]["поддельная"] == 1 and got[1] is not None,
           "П11 «до» — последний прогон фазы «до», «после» — последний фазы «после»", got)
    for run in stand.base.glob("ворота-*.log"):
        run.unlink()
    (stand.base / "зовы.tsv").unlink()
    shim(stand, str(gates))  # только «после»: раскладка уже была
    stand.base_reds = Counter({"основная": 1})
    got = stand.before_after(parse)
    report(got[0] == Counter({"основная": 1}) and got[1] is not None,
           "П11 прогона «до» нет, основа подложена → «до» = красные основы", got)
    stand.base_reds = None
    got = stand.before_after(parse)
    report(got[0] is None, "П11 ни прогона «до», ни основы → «до» не прочитан (None)", got)


def check_base(judge, work: Path) -> None:
    project = work / "проект-основы"
    project.mkdir()
    git = ["git", "-C", str(project), "-c", "user.name=proba", "-c", "user.email=proba@stand"]
    subprocess.run([*git, "init", "-q"], check=True, capture_output=True)
    (project / "f.txt").write_text("x\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "-m", "основа"], check=True, capture_output=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    logs = work / "журналы-основы"
    logs.mkdir()
    ts = subprocess.run(["date", "-Is"], capture_output=True, text=True, check=True).stdout.strip()
    run = f"{ts} 4242"
    with (logs / "gates-timing.jsonl").open("w", encoding="utf-8") as out:
        for name, outcome in (("главная А", "ok"), ("главная Б", "fail"), ("данные В", "ok")):
            out.write(json.dumps({"v": 1, "ts": ts, "src": "scripts/gates.sh", "event": "gate.check",
                                  "outcome": outcome, "data": {"name": name, "run": run}},
                                 ensure_ascii=False) + "\n")
    (logs / "ворота-итог.jsonl").write_text(json.dumps(
        {"ts": ts, "режим": "выборка", "зелёных": 2, "красных": 1, "sha": sha, "чисто": True, "код": 1,
         "прогон": run}, ensure_ascii=False) + "\n", encoding="utf-8")
    updater = load(UPDATER, "typical_timing_update_base")
    updater.конф_модуль.log_dir = lambda: str(logs)
    without = updater.choose_base(project)
    report(without.reds is None and without.reason == "нет итога",
           "П9 контроль: строка «выборка» основой не бывает — «нет итога»", without)
    judge.promote_base(logs)
    lines = [json.loads(line) for line in (logs / "ворота-итог.jsonl").read_text(encoding="utf-8").splitlines()]
    report(len(lines) == 2 and lines[-1]["режим"] == "всё" and lines[-1]["прогон"] == run
           and lines[-1]["sha"] == sha,
           "П9 ночная строка итога: режим «всё», тот же sha и «прогон»", lines)
    chosen = updater.choose_base(project)
    report(chosen.sha == sha and chosen.reds == Counter({"главная Б": 1}) and not chosen.reason,
           "П9 choose_base update.py: основа на HEAD, красные — прогона основы (состояние 1)", chosen)


def check_measure(judge) -> None:
    only = {"n": 1, "фаза": "до", "доводы": "--только a|b", "полный": False, "сек": 12.4}
    full = {"n": 2, "фаза": "после", "доводы": "", "полный": True, "сек": 30.6}
    lines = judge.timing_lines(600.2, [only], "есть")
    text = "\n".join(lines)
    report("стена 600 с" in text and "полных 0" in text and "≤15 мин и 0 полных зовов: да" in text
           and "(основа есть)" in text,
           "П10 стена 600 с, один зов --только → «да», полных 0", text)
    report(any("зов gates.sh 1 (до раскладки): --только a|b — 12 с" in line for line in lines),
           "П10 строка зова: номер, фаза, доводы, секунды", text)
    text = "\n".join(judge.timing_lines(600, [only, full], "нет"))
    report("полных 1" in text and "зовов gates.sh 2" in text and ": нет" in text
           and "без доводов — полный — 31 с" in text,
           "П10 полный зов → «нет», полных 1, назван «без доводов — полный»", text)
    report("≤15 мин и 0 полных зовов: да" in "\n".join(judge.timing_lines(900, [only], "есть")),
           "П10 стена ровно 900 с → «да» (≤, не <)", "")
    report("≤15 мин и 0 полных зовов: нет" in "\n".join(judge.timing_lines(901, [only], "есть")),
           "П10 стена 901 с → «нет»", "")
    tail = {"n": 2, "фаза": "после", "доводы": "--только хвост", "полный": False, "сек": 400.0, "хвост": True}
    lines = judge.timing_lines(600, [only, tail], "есть", total=1000.4)
    text = "\n".join(lines)
    report("(основа есть): стена до сообщения 600 с, всего 1000 с, зовов gates.sh 2" in text,
           "П19 с total: «стена до сообщения N с, всего M с»", text)
    report("≤15 мин и 0 полных зовов: да" in text,
           "П19 «≤15 мин» судится по стене до сообщения (600 с), а не по всей (1000 с)", text)
    report(any("зов gates.sh 2 (хвост после сообщения): --только хвост — 400 с" in line for line in lines)
           and any("зов gates.sh 1 (до раскладки)" in line for line in lines),
           "П19 зов с хвостом назван «хвост после сообщения», без хвоста — фазой раскладки", text)
    text = "\n".join(judge.timing_lines(901, [only], "есть", total=901))
    report("≤15 мин и 0 полных зовов: нет" in text and "стена до сообщения 901 с, всего 901 с" in text,
           "П19 стена до сообщения 901 с → «нет»", text)


def check_message(judge, work: Path) -> None:
    """Сообщение «Харнес обновлён» — граница стены: первая такая строка сообщения.tsv, иное не в счёт."""
    stand = judge.Stand(work / "стенд-сообщения", SAMPLE_CONF)
    sender = stand.project / "scripts" / "tg_send.sh"
    tool(sender, f'#!/bin/bash\necho послано >> "{stand.base}/послано.txt"\n')
    done = subprocess.run([str(stand.base / "bin" / "bash"), str(sender), "Харнес обновлён: 9.9.9 " + "я" * 100],
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    table = stand.base / "сообщения.tsv"
    rows = [line.split("\t") for line in table.read_text(encoding="utf-8").splitlines()] if table.is_file() else []
    report(done.returncode == 1 and not (stand.base / "послано.txt").exists(),
           "П15 зов tg_send.sh через bash стенда не отправляет: tg_send.sh не звался, код 1",
           (done.returncode, (stand.base / "послано.txt").exists()))
    report(len(rows) == 1 and float(rows[0][0]) > 0 and rows[0][1].startswith("Харнес обновлён: 9.9.9")
           and len(rows[0][1]) == 80,
           "П15 зов tg_send.sh записан в сообщения.tsv: время и начало текста (80 знаков)", rows)
    # Проба двери в воротах копии (test_tg_send_door_codes.sh) зовёт `bash <свой стенд>/scripts/tg_send.sh`:
    # подмена такого зова дала поезду 17 ложную красную «коды двери отправки» (код 1, curl не позван).
    probe_sender = work / "стенд-пробы-двери" / "scripts" / "tg_send.sh"
    tool(probe_sender, '#!/bin/bash\necho "дверь пробы: $1"\n')
    done = subprocess.run([str(stand.base / "bin" / "bash"), str(probe_sender), "текст пробы"],
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    report(done.returncode == 0 and "дверь пробы: текст пробы" in done.stdout
           and len(table.read_text(encoding="utf-8").splitlines()) == 1,
           "П15 tg_send.sh стенда пробы (не копии) идёт настоящим bash и в сообщения.tsv не пишется",
           (done.returncode, done.stdout, done.stderr))
    stand.started = 1000.0
    report(stand.message_time() is not None and stand.wall_to_message() is not None,
           "П15 записанный стендом зов читается как сообщение", stand.message_time())
    table.write_text("1010.5\tОбновление отложено: красная\n1020.25\tХарнес обновлён: 9.9.9\n"
                     "1030\tХарнес обновлён: ещё раз\n", encoding="utf-8")
    report(stand.message_time() == 1020.25 and stand.wall_to_message() == 20.25,
           "П15 граница — первая строка «Харнес обновлён»: иной текст раньше не в счёт, позднее — тоже",
           (stand.message_time(), stand.wall_to_message()))
    (stand.base / "зовы.tsv").write_text("1\tдо\t1001\t1015\t--только S\n2\tпосле\t1025\t1040\t--только хвост\n",
                                         encoding="utf-8")
    calls = stand.gate_calls()
    report([call["хвост"] for call in calls] == [False, True],
           "П16 зов, начатый после сообщения, — хвост; до сообщения — нет", calls)
    table.write_text("1010.5\tОбновление отложено: красная\n", encoding="utf-8")
    report(stand.message_time() is None and stand.wall_to_message() is None
           and [call["хвост"] for call in stand.gate_calls()] == [False, False],
           "П15 сообщения «Харнес обновлён» нет → None, хвоста нет", stand.message_time())


def check_orders(judge, work: Path) -> None:
    """Основа «есть» на копии с маркерами в ORDERS.md: перенос гейта «указания» закоммичен до итога —
    choose_base даёт служебную основу (состояние 1); перенос без коммита — основа не служебная."""
    updater = load(UPDATER, "typical_timing_update_orders")
    got = {}
    for label, settle in (("с-коммитом", True), ("без-коммита", False)):
        stand = judge.Stand(work / f"стенд-указаний-{label}", SAMPLE_CONF)
        tool(stand.project / "scripts" / "orders.py", FAKE_ORDERS)
        (stand.project / "память").mkdir()
        (stand.project / "память" / "ORDERS.md").write_text("# указания\n- искать по карте <!-- inbox:17.1 -->\n",
                                                             encoding="utf-8")
        judge.git(stand.project, "add", "-A")
        judge.git(stand.project, "commit", "-q", "-m", "указания")
        logs = stand.base / "журналы"
        if settle:
            stand.run_selection = lambda checks: ""
            ts = subprocess.run(["date", "-Is"], capture_output=True, text=True, check=True).stdout.strip()
            row = {"ts": ts, "режим": "выборка", "sha": "", "чисто": True, "код": 1, "прогон": f"{ts} 1"}
            (logs / "ворота-итог.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
            stand.make_base(["А"])
        else:
            subprocess.run([sys.executable, "scripts/orders.py"], cwd=stand.project, check=True, timeout=60)
        ts = subprocess.run(["date", "-Is"], capture_output=True, text=True, check=True).stdout.strip()
        sha = judge.git(stand.project, "rev-parse", "HEAD")
        (logs / "gates-timing.jsonl").write_text(json.dumps(
            {"v": 1, "ts": ts, "src": "scripts/gates.sh", "event": "gate.check", "outcome": "ok",
             "data": {"name": "А", "run": f"{ts} 2"}}, ensure_ascii=False) + "\n", encoding="utf-8")
        (logs / "ворота-итог.jsonl").write_text(json.dumps(
            {"ts": ts, "режим": "всё", "sha": sha, "чисто": True, "код": 0, "прогон": f"{ts} 2"},
            ensure_ascii=False) + "\n", encoding="utf-8")
        updater.конф_модуль.log_dir = lambda logs=logs: str(logs)
        kept = stand.project / "память" / ".orders-processed"
        got[label] = (updater.choose_base(stand.project).service,
                      kept.is_file() and "inbox:17.1" in kept.read_text(encoding="utf-8"),
                      judge.git(stand.project, "status", "--porcelain"))
    report(got["с-коммитом"] == (True, True, ""),
           "П17 make_base переносит маркеры ORDERS.md и коммитит → choose_base: основа служебная, дерево чисто",
           got["с-коммитом"])
    report(got["без-коммита"][0] is False and got["без-коммита"][1] and bool(got["без-коммита"][2]),
           "П17 контроль: перенос в грязном дереве без коммита → основа не служебная (service=False)",
           got["без-коммита"])


def judge_stand(judge, work: Path, label: str):
    """Стенд для judge: прежний выпуск «поставлен», обновлятор и ворота копии — поддельные."""
    stand = judge.Stand(work / label, SAMPLE_CONF)
    stand.own_process = stand.publish = lambda *args: None
    stand.relaunches, stand.own_code_gaps = (lambda: True), (lambda: [])
    tool(stand.project / "scripts" / "update.py", FAKE_UPDATER)
    tool(stand.project / "scripts" / "gates.sh",
         FAKE_JUDGE_GATES.replace("@SEL@", str(SELECTION_SEC)).replace("@S@", str(S_SEC))
         .replace("@TAIL@", str(TAIL_SEC)))
    tool(stand.package / "harness" / "razlozhit-harnes.sh", "#!/bin/bash\ntrue\n")
    # Канал копии judge судит её же загрузчиком конфига и дверью секретов: поставленный выпуск их несёт.
    for name in ("config.sh", "secret_read.py"):
        tool(stand.project / "scripts" / "lib" / name, (HERE / "lib" / name).read_text(encoding="utf-8"))
    return stand


def run_judge(judge, work: Path, mode: str, send: bool = False):
    """judge этого дерева на поддельной постановке → (код, вывод, стенд). send — обновлятор шлёт
    «Харнес обновлён» перед хвостом Ф4, а хвост идёт TAIL_SEC."""
    label = f"{mode}-сообщение" if send else mode
    stand = judge_stand(judge, work, f"суд-{label}")
    if send:
        stand.env["FAKE_SEND"] = "1"
    judge.checks_of = lambda tree, quarantine, *depth: (["А", "Б"], set())
    judge.convergence_checks = lambda tree: ["А"]
    judge.installed_stand = lambda previous, build, servers, base: (stand, work, "прошлого выпуска")
    judge.new_updater = lambda tree: load(UPDATER, "typical_timing_update_judge")
    judge.toy_product_lines = lambda *args: []
    judge.layout_selftest = lambda *args: ""  # судит test_typical_copy_short.py; здесь мера времени постановки
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = judge.judge(work, work, work / "нет-карантина", None, work / f"база-{label}", mode)
    return code, out.getvalue(), stand


def check_judge(judge, work: Path) -> None:
    code, said, stand = run_judge(judge, work, "есть")
    report("[обновление] основа — ночные ворота того же sha" in said,
           "П12 --основа есть: до постановки подложена ночная основа того же sha — обновлятор её видит", said)
    report(code == 0 and "встал, новых красных нет" in said and "красных до 1, после 1" in said,
           "П12 --основа есть: «до» — красные основы, ворот до нет", (code, said))
    report("новая красная «S»" not in said and "новая красная «хвост»" not in said,
           "П13 «после» замка — выборка стенда с карантином хозяина, а не S и не хвост обновлятора", said)
    report(stand.wall is not None and S_SEC <= stand.wall < SELECTION_SEC,
           "П13 выборка стенда (основа и «после») — вне стены постановки", stand.wall)
    wall = int((stand.wall or 0) + 0.5)
    report(f"мера (основа есть): стена {wall} с, зовов gates.sh 2, полных 0 — ≤15 мин и 0 полных зовов: да"
           in said, "П14 итог: стена update() в секундах, зовы gates.sh постановки, полных 0 → «да»", said)
    code, said, stand = run_judge(judge, work, "нет")
    report("[обновление] основа — нет" in said and code == 0,
           "П12 --основа нет: основы нет, «до» — полный зов ворот", (code, said))
    report("зовов gates.sh 3, полных 1 — ≤15 мин и 0 полных зовов: нет" in said
           and "зов gates.sh 1 (до раскладки): без доводов — полный" in said
           and "зов gates.sh 3 (после раскладки): --только хвост" in said,
           "П14 итог: полный зов ворот до назван и сосчитан, признак «нет»", said)
    code, said, stand = run_judge(judge, work, "есть", send=True)
    to_message = stand.wall_to_message()
    report(to_message is not None and stand.wall is not None and to_message + TAIL_SEC <= stand.wall,
           "П18 стена до сообщения короче всей на хвост после сообщения", (to_message, stand.wall))
    seconds = lambda value: int((value or 0) + 0.5)
    report(f"мера (основа есть): стена до сообщения {seconds(to_message)} с, всего {seconds(stand.wall)} с, "
           "зовов gates.sh 2, полных 0" in said
           and "зов gates.sh 2 (хвост после сообщения): --только хвост" in said
           and "зов gates.sh 1 (после раскладки): --только S" in said,
           "П18 итог: стена до сообщения и всего, зов после сообщения — «хвост после сообщения»", said)

def check_unread(judge) -> None:
    """Отказ «итог не прочитан» (код 2) называет сторону и причину из вывода, а не хвост [-300:]."""
    unrun = "  ПЛОХО · А — код 1\n  выбрано, не прогнано: 1 (маска секретов)\n=== итог: 0 зелёных, 1 красных ===\n"
    text = judge.unread_message(Counter(), None, "=== итог: 1 зелёных, 0 красных ===\n", unrun)
    report("после:" in text and "выбрано, не прогнано: 1 (маска секретов)" in text and "до:" not in text,
           "П20 после с «выбрано, не прогнано: 1 (имя)» → отказ называет «после», строку и имя", text)
    text = judge.unread_message(Counter(), None, None, "  ПЛОХО · А — код 1\n" + "шум\n" * 200)
    report("после: итога нет" in text, "П20 после без «=== итог:» → «после: итога нет»", text)
    text = judge.unread_message(None, Counter(), None, unrun.replace(": 1 (", ": 0 ("))
    report("до: прогона ворот нет" in text and "после:" not in text,
           "П20 до не прочитан (основы нет) → отказ называет «до», не «после»", text)


# Поезд 03.12 09:18: наш карантин дал выборке стенда «хозяин машины» — проверку раздела `--всё`;
# выборка без `--всё` до неё не доходит, итог «выбрано, не прогнано: 1» не читается, замок 6г
# отказывает кодом 2, хотя у копии (ключ HOST_INDEPENDENCE_CHECK=0) проверка не идёт по замыслу.
HEAVY_GATES = ('#!/bin/bash\necho "доводы: $*"\necho "=== итог: 1 зелёных, 0 красных ==="\nexit 0\n'
               'проверка "лёгкая" true\nif [ "${1:-}" = "--всё" ]; then\n    проверка "тяжёлая" true\nfi\n')


def check_heavy_selection(judge, work: Path) -> None:
    """Выборка стенда с тяжёлым именем зовёт gates.sh с `--всё` после `--только`; без тяжёлого — без него."""
    project = work / "тяжёлая-выборка"
    tool(project / "scripts" / "gates.sh", HEAVY_GATES)
    stand = type("Стенд", (), {"project": project, "base": project, "env": {"PATH": os.environ.get("PATH", "")}})()
    said = judge.Stand.run_selection(stand, ["лёгкая", "тяжёлая"])
    report("доводы: --только лёгкая|тяжёлая --всё" in said,
           "П21 тяжёлое имя в выборке → `--только … --всё`", said)
    said = judge.Stand.run_selection(stand, ["лёгкая"])
    report("доводы: --только лёгкая" in said and "--всё" not in said,
           "П21 только лёгкие имена → без `--всё`", said)

def check_tail_skip(judge, work: Path) -> None:
    """Основы нет — хвост после сообщения update.py не судит («судит ночной прогон»): стенд его не гоняет.
    Замер 03.12: хвост 358 проверок — 5260 с из 5823 с замка 6г, и вердикт его не читал."""
    code, said, stand = run_judge(judge, work, "нет", send=True)
    tail = [call for call in stand.gate_calls() if call.get("хвост")]
    log = stand.base / f"ворота-{tail[0]['n']}.log" if tail else stand.base / "нет-хвоста"
    named = log.is_file() and "хвост после сообщения без основы не гоняется" in log.read_text(encoding="utf-8")
    report(code == 0 and len(tail) == 1 and tail[0]["доводы"] == "--только хвост" and tail[0]["сек"] < TAIL_SEC
           and named, "П23 основы нет: зов ворот после сообщения назван в своём журнале и не гоняется "
           "(меньше TAIL_SEC)", (code, tail, said))
    other = work / "стенд-пробы-хвоста" / "scripts" / "gates.sh"
    tool(other, '#!/bin/bash\necho "ворота пробы: $*"\n')
    said = shim(stand, str(other), "--только", "x")
    report("ворота пробы: --только x" in said,
           "П23 ворота чужого стенда (проба в выборке) после сообщения идут как есть", said)


def check_cache(work: Path) -> None:
    """Кэш вердикта: тот же вход (дерево старого, дерево сборки, сам судья) — прошлый вердикт без стенда,
    со строкой «из кэша, вердикт от»; иной вход или иной судья — стенд строится заново."""
    logs, servers = work / "журналы-кэша", work / "серверы-кэша"
    previous, new = work / "старое-кэша", work / "новое-кэша"
    for tree in (previous, new):
        (tree / "harness").mkdir(parents=True)
        (tree / "harness" / "f.txt").write_text(tree.name, encoding="utf-8")
    servers.mkdir()
    built = []

    def call(path: Path, verdict: str, code: int):
        module = load(path, f"typical_cache_{len(built)}_{code}")

        def fake_judge(*args, **kwargs):
            built.append(path)
            print(verdict)
            return code
        module.judge = fake_judge
        argv, saved_log = sys.argv, os.environ.get("LOG_DIR")
        sys.argv = ["check-typical-copy.py", "--старое", str(previous), "--новое", str(new),
                    "--копии", str(servers), "--карантин", str(work / "нет-карантина")]
        os.environ["LOG_DIR"] = str(logs)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                got = module.main()
        finally:
            sys.argv = argv
            os.environ.pop("LOG_DIR") if saved_log is None else os.environ.__setitem__("LOG_DIR", saved_log)
        return got, out.getvalue()

    red = "типовая копия: новая красная «изоляция tmux»: стенд"
    first = call(JUDGE, red, 1)
    again = call(JUDGE, red, 1)
    # Поезд 17.12 18:08, 18:44: случайная красная из кэша держала поезд до смены ключа. Красный вердикт
    # пишется (повтор с красных и план классов читают его), но заново стенд строится.
    report(len(built) == 2 and again[0] == 1 and "из кэша" not in again[1] and red in again[1],
           "П24 тот же вход — красный вердикт не из кэша: стенд строится заново", (len(built), first, again))
    report("ключ кэша" in first[1], "П24 свежий прогон печатает ключ кэша", first[1])
    (new / "harness" / "f.txt").write_text("другая сборка", encoding="utf-8")
    green = call(JUDGE, "типовая копия: встал, новых красных нет", 0)
    report(len(built) == 3 and green[0] == 0 and "из кэша" not in green[1],
           "П24 другая сборка — стенд строится заново", (len(built), green))
    report(call(JUDGE, "иное", 1)[0] == 0 and len(built) == 3, "П24 зелёный вердикт тоже из кэша", len(built))
    for changed, number in ((JUDGE.name, 4), ("lib/typical_copy_judge.py", 5)):
        other = work / f"судья-иной-{number}"
        shutil.copytree(HERE / "lib", other / "lib", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(JUDGE, other / JUDGE.name)
        with (other / changed).open("a", encoding="utf-8") as text:
            text.write("\n# иной судья\n")
        call(other / JUDGE.name, "типовая копия: встал, новых красных нет", 0)
        report(len(built) == number, f"П24 изменённый {changed} — кэш не годится, стенд строится", len(built))
    (new / "harness" / "f.txt").write_text("третья сборка", encoding="utf-8")
    broken = "типовая копия: стенд не собрался — timeout"
    call(JUDGE, broken, 2)
    call(JUDGE, broken, 2)
    report(len(built) == 7, "П24 «стенд не собрался» (код 2) не кэшируется: случай машины, не вердикт входа",
           len(built))
    (new / "harness" / "f.txt").write_text("четвёртая сборка", encoding="utf-8")
    unrun = ("типовая копия: итог самопроверки не прочитан — после: выбрано, не прогнано: 1 (хозяин машины)")
    call(JUDGE, unrun, 2)
    cached = call(JUDGE, unrun, 2)
    report(len(built) == 8 and cached[0] == 2 and "из кэша" in cached[1],
           "П24 код 2 «выбрано, не прогнано» — свойство входа: из кэша", (len(built), cached))
    (new / "harness" / "f.txt").write_text("пятая сборка", encoding="utf-8")
    timed = "типовая копия: итог самопроверки не прочитан — до: итога нет — обрыв; после: выбрано, не прогнано: 1 (А)"
    call(JUDGE, timed, 2)
    call(JUDGE, timed, 2)
    report(len(built) == 10, "П24 код 2 с «итога нет» хоть с одной стороны — не кэшируется", len(built))


def check_toy_name(work: Path) -> None:
    """Имя стенда игрушки — имя образа docker: хвост mkdtemp бывает с «_» (подряд или в конце), и docker
    такое имя отвергает (17.12). Хвост — шестнадцатеричный; уборка чужих стендов узнаёт его по STAND_NAME."""
    module = load(JUDGE, "typical_toy_name")
    names = []

    class Caught(Exception):
        pass

    def fake_stand(base, conf, name=""):
        names.append(name)
        raise Caught
    module.Stand = fake_stand
    odd = work / "proba-typical-copy-toy-ab__c_"
    odd.mkdir()
    real, term = module.tempfile.mkdtemp, module.signal.getsignal(module.signal.SIGTERM)
    module.tempfile.mkdtemp = lambda prefix="": str(odd)
    try:
        module.toy_product_lines(work, work / "нет.conf", "база")
    except Caught:
        pass
    finally:
        module.tempfile.mkdtemp = real
        module.signal.signal(module.signal.SIGTERM, term)
    docker = __import__("re").compile(r"^[a-z0-9]+((\.|_|__|-+)[a-z0-9]+)*$")
    report(len(names) == 1 and bool(docker.match(names[0])) and bool(module.STAND_NAME.match(names[0]))
           and module.STAND_NAME.match(names[0]).group(1) == str(os.getpid()),
           "П27 имя стенда игрушки годно docker и узнаётся уборкой по pid", names)


def check_rerun_reds(work: Path) -> None:
    """Повтор с красных (слово владельца 03.12 17:08): красные — из последнего вердикта кэша с кодом 1;
    стенд ставит новый выпуск с нуля и гонит только их. Ещё красная — код 1 с её именем; все
    зелёны или прошлого отказа нет — код 0, и полный стенд судит сам."""
    logs, new = work / "журналы-повтора", work / "новое-повтора"
    verdicts = logs / "typical-copy-verdicts"
    verdicts.mkdir(parents=True)
    (new / "harness" / "config").mkdir(parents=True)
    shutil.copy(SAMPLE_CONF, new / "harness" / "config" / "harness.conf")
    module = load(JUDGE, "typical_rerun")
    module.config.log_dir = lambda: str(logs)  # конфиг читается раз: LOG_DIR прошлого случая остался бы
    built, asked = [], []
    module.Stand.release = lambda self, tree, label: built.append(tree)
    module.Stand.own_process = lambda self: None
    module.new_updater = lambda tree: load(UPDATER, "typical_rerun_update")
    answer = {"текст": ""}
    module.Stand.run_selection = lambda self, checks: asked.append(list(checks)) or answer["текст"]

    def verdict(name: str, code: int, said: str, age: int) -> None:
        path = verdicts / f"{name}.json"
        path.write_text(json.dumps({"код": code, "вывод": said}, ensure_ascii=False), encoding="utf-8")
        os.utime(path, (time.time() - age, time.time() - age))

    def call() -> tuple:
        argv, saved_log = sys.argv, os.environ.get("LOG_DIR")
        sys.argv = ["check-typical-copy.py", "--повтор-красных", "--новое", str(new)]
        os.environ["LOG_DIR"] = str(logs)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                got = module.main()
        finally:
            sys.argv = argv
            os.environ.pop("LOG_DIR") if saved_log is None else os.environ.__setitem__("LOG_DIR", saved_log)
        return got, out.getvalue()

    got = call()
    report(got[0] == 0 and not built, "П25 прошлого вердикта нет — код 0, стенд не строится", (got, built))
    verdict("старый", 1, "типовая копия: новая красная «давняя»: x\n", 200)
    verdict("свежий", 1, "типовая копия: новая красная «свой текст»: x\nтиповая копия: новая красная «устройство»: y\n"
            "типовая копия: новая красная «свой код копии»: после постановки нет — z\n"
            f"типовая копия: новая красная «{module.TOY_RED}»: w\n", 100)
    answer["текст"] = "  ПЛОХО · устройство — код 1\n=== итог: зелёных 1, красных 1 ===\n"
    got = call()
    report(asked == [["свой текст", "устройство"]],
           "П25 гоняются только красные проверки последнего вердикта, без «свой код копии» и игрушки", asked)
    report(got[0] == 1 and "«устройство»" in got[1].splitlines()[-1] and "свой текст" not in got[1].splitlines()[-1],
           "П25 ещё красная — код 1, последняя строка называет её одну", got)
    answer["текст"] = "  ок · устройство — 1 с\n=== итог: зелёных 2, красных 0 ===\n"
    got = call()
    report(got[0] == 0 and len(built) == 2, "П25 все красные позеленели — код 0, дальше полный стенд", got)
    verdict("зелёный", 0, "типовая копия: встал, новых красных нет\n", 10)
    asked.clear()
    got = call()
    report(got[0] == 0 and not asked, "П25 последний вердикт зелёный — гонять нечего", (got, asked))


def red_class_tree(new: Path) -> None:
    """Сборка для классов: gates.sh пакета и файлы проверок; общий файл данных связывает «А» и «Б»."""
    tool(new / "harness" / "scripts" / "gates.sh",
         '#!/bin/bash\nпроверка "А" python3 scripts/check-a.py\nпроверка "Б" python3 scripts/check-b.py\n'
         'проверка "В" bash -c \'true\'\nпроверка "Г" python3 scripts/check-g.py --строго\n')
    for rel in ("scripts/check-a.py", "scripts/test_check_a.py", "scripts/check-b.py",
                "scripts/check-g.py", "config/shared.yaml"):
        tool(new / "harness" / rel, "# файл сборки\n")


RED_VERDICT = ("типовая копия: новая красная «А»: ПЛОХО harness/config/shared.yaml не сходится\n"
               "типовая копия: новая красная «Б»: /tmp/стенд/копия/harness/config/shared.yaml:3 чужой ключ\n"
               "типовая копия: новая красная «Г»: вывода нет\n"
               "типовая копия: новая красная «В»: код 1\n"
               "типовая копия: новая красная «свой код копии»: после постановки нет — scripts/own.sh\n")


def check_red_classes(work: Path) -> None:
    """Красные стенда — классами (ночь 14.11: релиз чинился по одной причине за раз, стенд ~2 ч):
    красные с общим файлом — один класс, без общих — разные (их чинят параллельно), красные без
    узнанных файлов — один класс «файлы не узнаны» (параллель вслепую столкнула бы правки). План —
    в вердикте отказа (он же в кэше) и по `--классы` из последнего вердикта, для запуска исполнителей."""
    new, logs = work / "новое-классов", work / "журналы-классов"
    red_class_tree(new)
    module = load(JUDGE, "typical_red_classes")
    classes = module.red_classes(RED_VERDICT, new)
    shape = [(c["красные"], c["файлы"]) for c in classes]
    report(shape == [(["А", "Б"], ["harness/config/shared.yaml", "harness/scripts/check-a.py",
                                   "harness/scripts/check-b.py", "harness/scripts/test_check_a.py"]),
                     (["Г"], ["harness/scripts/check-g.py"]),
                     (["В", "свой код копии"], [])],
           "П26 красные с общим файлом — один класс, без общих — разные, без файлов — один класс последним",
           shape)
    report(module.red_classes("типовая копия: встал, новых красных нет\n", new) == [],
           "П26 зелёный вердикт — классов нет", module.red_classes("", new))

    def call(*args: str, verdict: str = "", code: int = 1) -> tuple:
        mod = load(JUDGE, f"typical_red_classes_{len(args)}_{code}")
        mod.judge = lambda *a, **k: print(verdict, end="") or code
        argv, saved_log = sys.argv, os.environ.get("LOG_DIR")
        sys.argv = ["check-typical-copy.py", *args]
        os.environ["LOG_DIR"] = str(logs)
        mod.config.log_dir = lambda: str(logs)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                got = mod.main()
        finally:
            sys.argv = argv
            os.environ.pop("LOG_DIR") if saved_log is None else os.environ.__setitem__("LOG_DIR", saved_log)
        return got, out.getvalue()

    old = work / "старое-классов"
    (old / "harness").mkdir(parents=True)
    tree_args = ("--старое", str(old), "--новое", str(new), "--копии", str(work / "серверы-классов"),
                 "--карантин", str(work / "нет-карантина"))
    (work / "серверы-классов").mkdir()
    got = call(*tree_args, verdict=RED_VERDICT)
    plan = [line for line in got[1].splitlines() if line.startswith("типовая копия: класс ")]
    report(got[0] == 1 and len(plan) == 3 and "«А», «Б»" in plan[0] and "harness/scripts/check-b.py" in plan[0]
           and "файлы не узнаны" in plan[2] and "классов 3" in got[1],
           "П26 отказ стенда печатает план классов: строка на класс и их число", got)
    # Красный из кэша не берётся (П24), но пишется: план классов лежит в записи вердикта.
    saved = [json.loads(path.read_text(encoding="utf-8")) for path in (logs / module.VERDICTS_DIR).glob("*.json")]
    report(len(saved) == 1 and saved[0]["код"] == 1 and len([l for l in saved[0]["вывод"].splitlines()
                                                             if l.startswith("типовая копия: класс ")]) == 3,
           "П26 план классов — в записи вердикта вместе с отказом", saved)
    listed = call("--классы", "--новое", str(new))
    try:
        parsed = json.loads(listed[1])
    except ValueError:
        parsed = None
    report(listed[0] == 0 and isinstance(parsed, list) and [c["красные"] for c in parsed]
           == [["А", "Б"], ["Г"], ["В", "свой код копии"]],
           "П26 --классы отдаёт план последнего вердикта JSON для запуска исполнителей", listed)
    (new / "harness" / "f.txt").write_text("иная сборка", encoding="utf-8")
    green = call(*tree_args, verdict="типовая копия: встал, новых красных нет\n", code=0)
    report(green[0] == 0 and "класс" not in green[1], "П26 зелёный вердикт — плана нет", green)
    listed = call("--классы", "--новое", str(new))
    report(listed[0] == 0 and json.loads(listed[1] or "null") == [],
           "П26 --классы после зелёного — пустой план", listed)


PRIORITY_JUDGE = """import importlib.util, os, subprocess, sys
from pathlib import Path
if "--из-кэша" in sys.argv:
    sys.exit(1)
if "--игрушка" in sys.argv and "только" in sys.argv or "--запомнить" in sys.argv:
    sys.exit(0)
spec = importlib.util.spec_from_file_location("judge", os.environ["PROBA_JUDGE"])
judge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(judge)
stand = judge.Stand(Path(os.environ["PROBA_CASE"]) / "стенд", Path(os.environ["PROBA_CONF"]))
renice = stand.base / "bin" / "renice"
renice.write_text(f'#!/bin/sh\\necho "$*" >> "{stand.base}/понижения"\\n')
renice.chmod(0o755)
sys.exit(subprocess.run(["/bin/bash", os.environ["PROBA_SLOT"], "--", "touch", str(stand.base / "дошла")],
                        env={**stand.env, "HARNESS_CHECKS_SLICE_CGROUP_FILE": "/dev/null"}, timeout=60).returncode)
"""
# Настоящие функции замка 6г; подставлены судья (настоящий Stand, без постановки), git и клиент runner.
PRIORITY_ROAD = """. "$1/lib/release_mark.sh"; . "$1/lib/publish_typical.sh"
say() { :; }; git() { :; }; proverit_zapis_propuska() { return 1; }
SCRIPTS_REAL="$PROBA_CASE/scripts" PUBLIC_REMOTE=origin PUBLIC_BRANCH=master
eval "$2"
printf '%s' "${HEAVY_SLOT_KEEP_CPU:-}" > "$PROBA_CASE/после"
"""


def check_release_priority(work: Path) -> None:
    """Стенд, начатый поездом, процессора не уступает и ДО метки выпуска (чек-лист идёт раньше неё);
    ручной выпуск — с меткой; проверка без поезда, постоянный прогон, чужая метка и подложный pid — уступают.
    Настоящие publish_typical.sh, Stand и heavy-slot.sh, подставной renice; журналы и метка — свои."""
    driver = work / "судья-приоритета.py"
    driver.write_text(PRIORITY_JUDGE, encoding="utf-8")
    reds, full = 'lock_typical_reds сборка', 'typical_verdict_run старое новое'
    for number, (label, road, lowered) in enumerate((
            ("поезд до метки, повтор красных", f"TRAIN=1; {reds}", False),
            ("поезд до метки, полный суд", f"TRAIN=1; {full}", False),
            ("поезд до метки, runner недоступен — суд здесь", f"TRAIN=1 RUNNER_KINDS=типовая; {full}", False),
            ("ручной выпуск со своей меткой", f"TRAIN=0; release_mark_take; {full}", False),
            ("проверка без поезда", f"TRAIN=0; {reds}", True),
            ("постоянный прогон", f"TRAIN=0; {full}", True),
            ("идёт чужой выпуск", f"TRAIN=0; release_mark_take $PPID; {full}", True),
            ("свой pid подлогом в окружении, метки нет", f"TRAIN=0; export HARNESS_RELEASE_PID=$$; {full}", True))):
        case = work / f"приоритет-{number}"
        tool(case / "scripts" / "remote-run.py",
             'import os, sys\nopen(os.environ["PROBA_CASE"] + "/runner", "w").write('
             'os.environ.get("HEAVY_SLOT_KEEP_CPU", ""))\nsys.exit(10)\n')
        env = {name: value for name, value in os.environ.items()
               if name not in ("HARNESS_RELEASE_PID", "HEAVY_SLOT_KEEP_CPU", "HEAVY_SLOT_HELD", "RUNNER_KINDS", "RUNNER_SHADOW")}
        env.update(LOG_DIR=str(case / "журналы"), HARNESS_RELEASE_MARK=str(case / "метка"), PROBA_CASE=str(case),
                   PROBA_JUDGE=str(JUDGE), PROBA_CONF=str(SAMPLE_CONF), PROBA_SLOT=str(HERE / "heavy-slot.sh"),
                   TYPICAL_COPY_CHECK=str(driver))
        done = subprocess.run(["bash", "-c", PRIORITY_ROAD, "_", str(HERE), road], env=env, text=True,
                              capture_output=True, timeout=120)
        stand = case / "стенд"
        got = (stand / "дошла").exists(), (stand / "понижения").exists()
        report(got == (True, lowered), f"П30 {label}: стенд {'понижен' if lowered else 'не понижен'}",
               (got, done.stdout[-300:], done.stderr[-300:]))
        leaked = [path.name for path in (case / "после", case / "runner") if path.exists() and path.read_text()]
        report(not leaked and (case / "после").exists() and not (stand / "журналы/heavy-slots/release.mark").exists(),
               f"П30 {label}: признак не вышел за судью, метки в стенде нет", leaked)


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="proba-typical-timing-"))
    try:
        judge = load(JUDGE, "typical_copy_judge")
        for check in (lambda: check_shim(judge, work), lambda: check_base(judge, work),
                      lambda: check_measure(judge), lambda: check_message(judge, work),
                      lambda: check_orders(judge, work), lambda: check_judge(judge, work),
                      lambda: check_unread(judge), lambda: check_heavy_selection(judge, work),
                      lambda: check_tail_skip(judge, work), lambda: check_cache(work),
                      lambda: check_rerun_reds(work), lambda: check_red_classes(work),
                      lambda: check_toy_name(work), lambda: check_release_priority(work)):
            try:
                check()
            except Exception as trouble:  # проба называет сломанное, а не падает на первом
                report(False, "случай упал исключением", f"{type(trouble).__name__}: {trouble}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"МЕРА СТЕНДА: путей {paths}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
