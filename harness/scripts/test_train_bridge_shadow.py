#!/usr/bin/env python3
"""Пробы «мост в тени» — до кода (П1 разбора выкатов 12.12, спека — «спека-тень-моста.md» в каталоге задачи).

Мост (TRAIN_TAKE_MASTER_GATES=1) — поезд берёт итог постоянного прогона master вместо своих ворот.
Включает его только владелец, и только по доказательству: 3 хода в тени, где итог моста и итог
своих ворот совпали. Договор тени, который судят пробы (`publish.sh --проверка --поезд`):

* ключ выключен (0 или нет в паспорте) — поезд гоняет свои ворота как сейчас и ВДОБАВОК считает,
  что решил бы мост для своей пары (срез проекта, срез пакета);
* строка постоянного прогона о ТОЧНО этой паре (тот же прошлый выпуск, судья, свежая) есть —
  одно событие `train.bridge_shadow` в release-train.jsonl: `тень` «мост_совпал» или
  «мост_разошёлся», `мост` (зелёные/красные — итог строки), `ворота` (свой итог), пара, `строка_ts`;
* такой строки нет (нет файла, строка о другой паре, другом судье) — `тень` «мост_неприменим»,
  `мост` пуст, ворота полные (свой выбор среза идёт);
* итог хода — ТОЛЬКО от своих ворот: мост «зелёные» при красном своём выборе хода не пускает;
* счёт тени — одной командой: `python3 scripts/lib/train_journal.py bridge-shadow <release-train.jsonl>`
  → «тень моста: совпал N, разошёлся M, неприменим K»;
* ключ меняет только владелец: код (scripts/, harness/ — .py и .sh, кроме проб) ключ не пишет,
  а ход тени не трогает паспорт стенда.

Стенд — Stand из test_train_takes_master_gates.py (двор test_publish_check_list.py, КОПИЯ publish.sh).
Свой выбор среза краснеет файлом «срез-красный» двора: заглушки выбора и ворот проекта коммитятся
в проект, срез их несёт.
Двери мутаций: PUBLISH_UNDER_TEST (копия publish.sh), SHADOW_SCAN_ROOT (корень для случая д).

Прогон (только фоном): python3 scripts/test_train_bridge_shadow.py [префикс случая…]
Итог: «ТЕНЬ МОСТА: случаев N, неудач M», код 0/1.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_publish_check_list import git, write  # noqa: E402
from test_train_takes_master_gates import ROWS, TAKEN, Stand, now_iso  # noqa: E402

KEY = "TRAIN_TAKE_MASTER_GATES"
EVENT = "train.bridge_shadow"
COUNTER = re.compile(r"тень моста: совпал (\d+), разошёлся (\d+), неприменим (\d+)")


def shadow_stand(root: Path, key: str | None = "0") -> Stand:
    """Stand с ключом key и заглушками выбора/ворот проекта, умеющими красный срез. Пара хода —
    HEAD проекта и HEAD пакета после коммита заглушек."""
    st = Stand(root, key=key)
    d = st.y.d
    write(st.y.project / "scripts/select-checks.py",
          "import pathlib, sys\nd = pathlib.Path(%r)\n" % str(d)
          + "(d / 'живое-звали').open('a').write('выбор ' + ' '.join(sys.argv[1:]) + '\\n')\n"
          "if '--живое' in sys.argv: print('журналы: диск')\n"
          "elif (d / 'срез-красный').exists(): print('правленая')\n"
          "else: print('')\n")
    write(st.y.project / "scripts/gates.sh",
          f'#!/bin/sh\necho "живые-ворота $*" >> "{d}/живое-звали"\n'
          f'case "$*" in *правленая*) if [ -e "{d}/срез-красный" ]; then\n'
          '  echo "  ПЛОХО · правленая (код 1)"\n'
          '  echo "=== итог: зелёных 0, красных 1, секунд 1 ==="\n  exit 1\nfi ;; esac\n'
          f'if [ -e "{d}/живое-красное" ]; then\n'
          '  echo "  ПЛОХО · журналы: диск (код 1)"\n'
          '  echo "=== итог: зелёных 0, красных 1, секунд 1 ==="\n  exit 1\nfi\n'
          'echo "=== итог: зелёных 1, красных 0, секунд 1 ==="\n')
    git(st.y.project, "add", "-A")
    git(st.y.project, "commit", "-qm", "заглушки красного среза")
    st.head = git(st.y.project, "rev-parse", "HEAD")
    st.head_package = git(st.y.package, "rev-parse", "HEAD")
    st.conf_before = (st.y.stand / "harness.conf").read_bytes()
    return st


def exact_row(st: Stand, **over) -> dict:
    return st.row(sha_проекта=st.head, sha_пакета=st.head_package, **over)


def red_slice(st: Stand) -> None:
    write(st.y.d / "срез-красный", "")


def steps(st: Stand) -> list[dict]:
    path = st.y.log / "release-train.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def shadow_events(st: Stand) -> list[dict]:
    return [s.get("data") or {} for s in steps(st) if s.get("event") == EVENT]


def green_record(st: Stand) -> dict:
    green = [s["data"] for s in steps(st) if s.get("event") == "train.step"
             and (s.get("data") or {}).get("состояние") == "ворота зелёные"]
    return green[-1] if green else {}


def one_shadow(st: Stand, out: str) -> dict:
    events = shadow_events(st)
    assert len(events) == 1, f"событий {EVENT} {len(events)}, ждали ровно 1: {events}\n{out[-2500:]}"
    ev = events[0]
    assert (ev.get("срез_проекта"), ev.get("срез_пакета")) == (st.head, st.head_package), \
        f"пара тени ≠ пара хода ({st.head[:8]}, {st.head_package[:8]}): {ev}"
    return ev


def assert_own_gates(st: Stand, out: str, why: str) -> None:
    """Ключ выключен: мост не взят, свой выбор среза шёл, срез — HEAD, паспорт не тронут."""
    assert TAKEN not in out, f"{why}: при выключенном ключе мост взят:\n{out}"
    assert st.slice_selections(), f"{why}: свой выбор среза не шёл (ворота не полные):\n{st.y.live_called()}\n{out}"
    assert f"срез: проект {st.head}" in out, f"{why}: срез не HEAD master:\n{out}"
    assert (st.y.stand / "harness.conf").read_bytes() == st.conf_before, f"{why}: ход тени изменил паспорт стенда"


def counter(journal: Path) -> tuple[int, int, int]:
    lib = Path(os.environ.get("TRAIN_JOURNAL_UNDER_TEST") or HERE / "lib/train_journal.py")
    proc = subprocess.run([sys.executable, "-I", str(lib), "bridge-shadow", str(journal)],
                          capture_output=True, text=True, timeout=60)
    m = COUNTER.search(proc.stdout)
    assert proc.returncode == 0 and m, f"счёт тени не прочитан (код {proc.returncode}): {proc.stdout}{proc.stderr}"
    return int(m[1]), int(m[2]), int(m[3])


# ── а: пара сошлась ──

def case_match_green(root):
    st = shadow_stand(root)
    st.put(exact_row(st))
    _, out = st.run()
    assert_own_gates(st, out, "пара сошлась, оба зелёные")
    ev = one_shadow(st, out)
    assert (ev.get("тень"), ev.get("мост"), ev.get("ворота")) == ("мост_совпал", "зелёные", "зелёные"), ev
    assert ev.get("строка_ts") == st.ts, f"строка_ts {ev.get('строка_ts')} ≠ {st.ts}"
    row = green_record(st)
    assert (row.get("срез_проекта"), row.get("срез_пакета")) == (st.head, st.head_package), row


def case_match_row_red(root):
    # Строка о паре красная, свой выбор зелёный: разошлись, ход едет по своим воротам.
    st = shadow_stand(root)
    st.put(exact_row(st, код=1, красных=1, красные=["правленая"], покрыто=False))
    _, out = st.run()
    assert_own_gates(st, out, "строка красная, свои зелёные")
    ev = one_shadow(st, out)
    assert (ev.get("тень"), ev.get("мост"), ev.get("ворота")) == ("мост_разошёлся", "красные", "зелёные"), ev
    assert green_record(st), f"свои ворота зелёные, а хода «ворота зелёные» нет:\n{out[-2500:]}"


def case_match_own_red(root):
    # Строка зелёная, свой выбор красный: разошлись — опасное направление, записано обоими итогами.
    st = shadow_stand(root)
    st.put(exact_row(st))
    red_slice(st)
    _, out = st.run()
    assert_own_gates(st, out, "строка зелёная, свои красные")
    ev = one_shadow(st, out)
    assert (ev.get("тень"), ev.get("мост"), ev.get("ворота")) == ("мост_разошёлся", "зелёные", "красный выбор"), ev


# ── б: пара не сошлась ──

def case_other_pair(root):
    # Строка о прошлом срезе (master и пакет ушли): мост сам сменил бы срез — в тени неприменим.
    st = shadow_stand(root)
    st.put(st.row())
    _, out = st.run()
    assert_own_gates(st, out, "строка о другой паре")
    ev = one_shadow(st, out)
    assert (ev.get("тень"), ev.get("мост")) == ("мост_неприменим", ""), ev
    assert ev.get("ворота") == "зелёные", ev


def case_other_package(root):
    # Проект тот же, пакет другой — пара не сошлась.
    st = shadow_stand(root)
    st.put(st.row(sha_проекта=st.head, sha_пакета=st.old_package))
    _, out = st.run()
    assert_own_gates(st, out, "тот же проект, другой пакет")
    assert one_shadow(st, out).get("тень") == "мост_неприменим", shadow_events(st)


def case_other_judge(root):
    st = shadow_stand(root)
    st.put(exact_row(st, судья="f" * 64))
    _, out = st.run()
    assert_own_gates(st, out, "строка другого судьи")
    assert one_shadow(st, out).get("тень") == "мост_неприменим", shadow_events(st)


def case_shared_prefix(root):
    # Две строки, чьи sha делят с парой хода первые 8 знаков, а дальше расходятся: пара не та.
    # Сравнение по префиксу взяло бы красную строку за свою — «мост_разошёлся» вместо «неприменим».
    st = shadow_stand(root)
    twin = lambda sha: sha[:8] + "".join("1" if c == "0" else "0" for c in sha[8:])  # noqa: E731
    red = {"код": 1, "красных": 1, "красные": ["правленая"], "покрыто": False}
    st.put(st.row(sha_проекта=twin(st.head), sha_пакета=st.head_package, **red),
           st.row(sha_проекта=st.head, sha_пакета=twin(st.head_package), **red))
    _, out = st.run()
    assert_own_gates(st, out, "общий префикс 8 знаков")
    assert one_shadow(st, out).get("тень") == "мост_неприменим", shadow_events(st)


def case_row_after_decision(root):
    # Демон дописал строку о точной паре ВО ВРЕМЯ своих ворот хода: мост решает до ворот
    # (train_take_master_gates) и этой строки не видел бы. Тень, засчитавшая её, мерит не мост, а
    # «мост, подождавший ворота», и завышает «мост_совпал» — доказательство П1 к ключу ложно.
    st = shadow_stand(root)
    late = st.y.d / "строка-во-время-ворот"
    stub = st.y.project / "scripts/select-checks.py"
    write(stub, stub.read_text(encoding="utf-8")
          + "import datetime, json, time\n"
          + f"late = pathlib.Path({str(late)!r})\n"
          + "if late.exists() and '--живое' not in sys.argv:\n"
          + "    time.sleep(2)\n"
          + "    row = json.loads(late.read_text())\n"
          + "    row['ts'] = datetime.datetime.now().astimezone().isoformat(timespec='seconds')\n"
          + f"    open({str(st.y.log / ROWS)!r}, 'a').write(json.dumps(row, ensure_ascii=False) + '\\n')\n"
          + "    late.unlink()\n")
    git(st.y.project, "commit", "-qam", "заглушка выбора дописывает строку демона")
    st.head = git(st.y.project, "rev-parse", "HEAD")
    write(late, json.dumps(exact_row(st), ensure_ascii=False))
    _, out = st.run()
    assert_own_gates(st, out, "строка о паре дописана во время своих ворот")
    assert not late.exists(), f"заглушка выбора не дописала строку — случай судит пустое:\n{out[-2500:]}"
    ev = one_shadow(st, out)
    assert ev.get("тень") == "мост_неприменим", \
        f"тень засчитала строку, которой мост в миг решения не видел: {ev}"


def case_no_rows(root):
    st = shadow_stand(root, key=None)
    _, out = st.run()
    assert_own_gates(st, out, "строк нет, ключа нет")
    ev = one_shadow(st, out)
    assert (ev.get("тень"), ev.get("мост"), ev.get("ворота")) == ("мост_неприменим", "", "зелёные"), ev


# ── в: ключ выключен — итог хода только от своих ворот ──

def case_off_never_bridge(root):
    st = shadow_stand(root)
    st.put(exact_row(st))
    red_slice(st)
    _, out = st.run()
    assert "ОТКАЗ: красные в выборе: правленая" in out, f"свой красный выбор не остановил ход:\n{out[-2500:]}"
    assert not green_record(st), f"мост зелёный пустил ход при выключенном ключе: {green_record(st)}"
    assert one_shadow(st, out).get("тень") == "мост_разошёлся", shadow_events(st)


def case_off_env_key(root):
    # Ключа в паспорте нет, в окружении 1: всё равно тень, итог — свои ворота.
    st = shadow_stand(root, key=None)
    st.put(exact_row(st))
    red_slice(st)
    _, out = st.run(extra_env={KEY: "1"})
    assert_own_gates(st, out, "ключ 1 только в окружении")
    assert not green_record(st), f"ключ из окружения пустил ход: {green_record(st)}"
    ev = one_shadow(st, out)
    assert (ev.get("тень"), ev.get("ворота")) == ("мост_разошёлся", "красный выбор"), ev


# ── г: счёт одной командой ──

def case_counter(root):
    st = shadow_stand(root)
    st.put(exact_row(st))
    st.run()
    journal = st.y.log / "release-train.jsonl"
    assert counter(journal) == (1, 0, 0), f"после одного совпавшего хода: {counter(journal)}"
    with journal.open("a", encoding="utf-8") as fh:
        for kind in ("мост_совпал", "мост_совпал", "мост_разошёлся", "мост_неприменим"):
            fh.write(json.dumps({"v": 1, "ts": now_iso(), "src": "scripts/publish.sh", "event": EVENT,
                                 "outcome": "ok", "data": {"тень": kind}}, ensure_ascii=False) + "\n")
        fh.write(json.dumps({"v": 1, "event": "train.step", "data": {"тень": "мост_совпал"}}, ensure_ascii=False) + "\n")
        fh.write("не json\n")
    assert counter(journal) == (3, 1, 1), f"счёт с чужими и битыми строками: {counter(journal)}"


# ── д: ключ меняет только владелец ──

WRITE_FORMS = (
    re.compile(r"(^|[^{\w\"'])" + KEY + r"\s*="),          # присваивание, export, local
    re.compile(r"\bsed\b.*" + KEY),                           # правка паспорта на месте
    re.compile(r"\b(echo|printf|tee)\b.*" + KEY),             # дописывание строкой
    re.compile(KEY + r".*>>?"),                               # перенаправление в файл
    re.compile(r"\[\s*[\"']" + KEY + r"[\"']\s*\]\s*="),      # словарь python
    re.compile(r"\.(write|write_text|replace)\(.*" + KEY),    # запись из python
)


def scanned_files(root: Path) -> list[Path]:
    files = []
    for top in ("scripts", "harness"):
        for path in sorted((root / top).rglob("*")):
            if path.suffix in (".py", ".sh") and path.is_file() and not path.name.startswith("test_"):
                files.append(path)
    return files


def case_owner_only(root):
    scan_root = Path(os.environ.get("SHADOW_SCAN_ROOT") or HERE.parent)
    files = scanned_files(scan_root)
    assert files, f"в {scan_root} не найдено ни одного .py/.sh — судить нечего"
    readers, writers = 0, []
    for path in files:
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if KEY not in line or line.lstrip().startswith("#"):
                continue
            if any(form.search(line) for form in WRITE_FORMS):
                writers.append(f"{path.relative_to(scan_root)}:{n}: {line.strip()[:160]}")
            else:
                readers += 1
    assert readers, f"ни одного чтения {KEY} в {scan_root} — разбор слеп"
    assert not writers, f"код пишет {KEY} (ключ меняет только владелец):\n" + "\n".join(writers)


CASES = [
    ("а) пара сошлась, оба зелёные — «мост_совпал», оба итога, строка_ts", case_match_green),
    ("а2) пара сошлась, строка красная, свои зелёные — «мост_разошёлся», ход едет", case_match_row_red),
    ("а3) пара сошлась, строка зелёная, свои красные — «мост_разошёлся»", case_match_own_red),
    ("б) строка о другой паре — «мост_неприменим», ворота полные", case_other_pair),
    ("б2) тот же проект, другой пакет — «мост_неприменим»", case_other_package),
    ("б3) другой судья — «мост_неприменим»", case_other_judge),
    ("б5) общий префикс 8 знаков, полные sha разные — «мост_неприменим»", case_shared_prefix),
    ("б6) строка о паре дописана во время своих ворот — мост её не видел, «мост_неприменим»", case_row_after_decision),
    ("б4) строк нет, ключа нет — «мост_неприменим»", case_no_rows),
    ("в) ключ 0: мост зелёный, свой выбор красный — ход стоит", case_off_never_bridge),
    ("в2) ключ только в окружении — тень, ход стоит по своим", case_off_env_key),
    ("г) счёт тени одной командой, чужие и битые строки не считаются", case_counter),
    ("д) код не пишет ключ — меняет только владелец", case_owner_only),
]


def main() -> int:
    failed = 0
    only = sys.argv[1:]
    cases = [c for c in CASES if not only or any(c[0].startswith(o) for o in only)]
    for title, case in cases:
        with tempfile.TemporaryDirectory(prefix="train-bridge-shadow-") as tmp:
            try:
                case(Path(tmp))
                print(f"  ок    {title}", flush=True)
            except (AssertionError, subprocess.TimeoutExpired) as err:
                failed += 1
                print(f"  ПЛОХО {title}: {str(err)[-3000:]}", flush=True)
    print(f"ТЕНЬ МОСТА: случаев {len(cases)}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
