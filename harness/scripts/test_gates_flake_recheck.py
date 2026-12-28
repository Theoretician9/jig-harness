#!/usr/bin/env python3
"""Проба: красная общего прогона ворот перепрогоняется соло; соло-зелёная — флейк, не красная.

    python3 scripts/test_gates_flake_recheck.py

Слово владельца 14.11.2026: «если это падает не потому что ошибка в коде, то зачем
нам эти флейки нужны». Три полных прогона ворот подряд дали по одному новому
красному, и каждый соло был зелёным 3/3. Договор:
  * GATES_RECHECK=1 (его ставит gates.sh) — красная общего прогона не считается
    сразу; gates_recheck_reds после барьера гонит её один раз отдельно;
  * соло зелёная — флейк: в RED не идёт, пишется событие gate.flake с именем в
    журнал секунд ворот, счётчик FLAKES растёт, вывод называет «флейк N раз за
    7 дней», а со второго за неделю — «— починить»;
  * соло красная — красная, как раньше: «ПЛОХО · имя (код N)» и вывод соло;
  * без GATES_RECHECK обёртка считает красную сразу (стенды проб читают счёт
    сразу после вызова);
  * gates.sh ставит GATES_RECHECK=1 и зовёт gates_recheck_reds перед КАЖДЫМ итогом.

Стенд — фиктивные проверки через вход обёртки; свой LOG_DIR, полные ворота не идут.
Двери для мутаций: GATES_CHECK_LIB (путь обёртки), GATES_SH (путь gates.sh).
Код возврата: 0 — все случаи зелёные, 1 — есть красный.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIB = os.environ.get("GATES_CHECK_LIB") or str(ROOT / "scripts/lib/gates_check.sh")
GATES_SH = os.environ.get("GATES_SH") or str(ROOT / "scripts/gates.sh")
JOURNAL = "gates-timing.jsonl"

# $1 — LOG_DIR стенда, $2 — обёртка, $3 — GATES_RECHECK, $4 — GATES_JOBS.
# «флейк» падает при первом запуске в прогоне и проходит при втором (метка в $1/был);
# каждый запуск проверки — строка в $1/<имя>.runs.
STAND = r"""
set -uo pipefail
export LC_ALL=C.UTF-8
LOG_DIR="$1"
. "$2"
GATES_RECHECK="$3"
GATES_JOBS="$4"
if [ -n "${STAND_HELD:-}" ]; then held() { [ "$1" = "$STAND_HELD" ]; }; GATES_HELD_CHECK=held; fi
rm -f "$1/был"
проверка "зелёная" bash -c 'echo x >> "$0/зелёная.runs"; echo всё хорошо' "$1"
проверка "флейк" bash -c 'echo x >> "$0/флейк.runs"; if [ -f "$0/был" ]; then echo второй раз прошла; else : > "$0/был"; echo упала в общем; exit 1; fi' "$1"
проверка "красная" bash -c 'echo x >> "$0/красная.runs"; echo сломано по-настоящему; exit 3' "$1"
if [ -n "${STAND_SHARDS:-}" ]; then
    for n in 1 2; do проверка "долгая $n/2" bash -c 'echo x >> "$0/долгая-$1.runs"; echo сломано; exit 3' "$1" "$n"; done
fi
gates_wait_all
gates_recheck_reds
printf 'СЧЁТ %s %s %s\n' "$GREEN" "$RED" "${FLAKES:-нет}"
"""

# Слово владельца 16.12: «Зачем когда падает под нагрузкой надо делать заново». Красная ТОЛЬКО
# по сроку (TimeoutExpired, «timed out», код 124) — «не дошла»: соло ждёт, пока нагрузка
# (GATES_LOADAVG_FILE стенда) опустится ниже числа ядер, предел — GATES_SOLO_LOAD_WAIT_SEC.
# «срок» и «срок124» под высокой нагрузкой падают по сроку; «красная» — по делу и ждать не должна.
# Каждый запуск пишет в <имя>.runs нагрузку, которую видел. $5 — файл нагрузки.
STAND_LOAD = r"""
set -uo pipefail
export LC_ALL=C.UTF-8
LOG_DIR="$1"
. "$2"
GATES_RECHECK="$3"
GATES_JOBS="$4"
export L="$5"
проверка "красная" bash -c 'cut -d" " -f1 "$L" >> "$0/красная.runs"; echo сломано; exit 3' "$1"
проверка "срок" bash -c 'cut -d" " -f1 "$L" >> "$0/срок.runs"; read -r l _ < "$L"; if [ "$(wc -l < "$0/срок.runs")" -eq 1 ] || [ "${l%%.*}" -ge 100 ]; then echo "  ПЛОХО П-12 стенд: TimeoutExpired: Command [x] timed out after 180 seconds"; exit 1; fi; echo дошла' "$1"
проверка "срок124" bash -c 'cut -d" " -f1 "$L" >> "$0/срок124.runs"; read -r l _ < "$L"; if [ "$(wc -l < "$0/срок124.runs")" -eq 1 ] || [ "${l%%.*}" -ge 100 ]; then exit 124; fi; echo дошла' "$1"
gates_wait_all
gates_recheck_reds
printf 'СЧЁТ %s %s %s\n' "$GREEN" "$RED" "${FLAKES:-нет}"
"""

# Р4 разбора выкатов (замер 17.12): соло-перепрогоны шли по одному и держали хвост ворот
# 16–51 мин. Красные перепрогоняются РАЗОМ (не больше GATES_JOBS), печать и счёт — по порядку
# объявления. Каждый запуск пишет «начало конец» в <имя>.t; первая — дольше, чтобы порядок
# завершения разошёлся с объявленным.
STAND_PAR = r"""
set -uo pipefail
export LC_ALL=C.UTF-8
LOG_DIR="$1"
. "$2"
GATES_RECHECK=1
GATES_JOBS="$3"
for n in 1 2 3; do
    проверка "соло$n" bash -c 's=$(date +%s.%N); sleep "$2"; printf "%s %s\n" "$s" "$(date +%s.%N)" >> "$0/$1.t"; echo красна $1; exit 3' "$1" "соло$n" "$((4 - n))"
done
gates_wait_all
gates_recheck_reds
printf 'СЧЁТ %s %s %s\n' "$GREEN" "$RED" "${FLAKES:-нет}"
"""

failed: list[str] = []
passed: list[str] = []


def case(name: str, ok: bool, detail: str = "") -> None:
    (passed if ok else failed).append(name)
    print(f"  {'ок' if ok else 'ПЛОХО'} · {name}" + ("" if ok else f" — {detail}"))


def run_stand(log_dir: Path, recheck: str = "1", jobs: str = "1", **extra: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_LOG_DIR", "GATES_"))}
    # Автовходы кэша разбирают всё дерево (100+ с под нагрузкой) — стенд судит перепрогон, не кэш.
    env.update(GATES_AUTO_INPUTS="0", **extra)
    proc = subprocess.run(["bash", "-c", STAND, "stand", str(log_dir), LIB, recheck, jobs],
                          capture_output=True, text=True, timeout=120, env=env)
    return proc.stdout + proc.stderr


def runs(log_dir: Path, name: str) -> int:
    path = log_dir / f"{name}.runs"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0


def flake_rows(log_dir: Path) -> list[dict]:
    path = log_dir / JOURNAL
    if not path.is_file():
        return []
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r.get("event") == "gate.flake"]


def flake_line(out: str) -> str:
    return next((l for l in out.splitlines() if l.lstrip().startswith("флейк · флейк")), "")


def judge_pass(label: str, jobs: str) -> None:
    with tempfile.TemporaryDirectory(prefix="gates-flake-") as tmp:
        log_dir = Path(tmp)
        out = run_stand(log_dir, "1", jobs)
        case(f"{label}: счёт — зелёных 1, красных 1 (только настоящая), флейков 1",
             "СЧЁТ 1 1 1" in out, out[-600:])
        case(f"{label}: красная и соло названа «ПЛОХО · красная (код 3)» с выводом",
             "ПЛОХО · красная (код 3)" in out and "сломано по-настоящему" in out, out[-600:])
        case(f"{label}: флейк не назван «ПЛОХО»", "ПЛОХО · флейк" not in out, out[-600:])
        case(f"{label}: флейк гонялся дважды (общий прогон + соло)", runs(log_dir, "флейк") == 2,
             f"запусков {runs(log_dir, 'флейк')}")
        case(f"{label}: красная гонялась дважды (общий прогон + соло)", runs(log_dir, "красная") == 2,
             f"запусков {runs(log_dir, 'красная')}")
        case(f"{label}: зелёная не перепрогонялась", runs(log_dir, "зелёная") == 1,
             f"запусков {runs(log_dir, 'зелёная')}")
        line = flake_line(out)
        case(f"{label}: строка флейка — «флейк 1 раз за 7 дней», без «починить»",
             "флейк 1 раз за 7 дней" in line and "починить" not in line, f"строка: «{line}»\n{out[-600:]}")
        rows = flake_rows(log_dir)
        case(f"{label}: событие gate.flake с именем проверки — одно, только у флейка",
             [(r.get("data") or {}).get("name") for r in rows] == ["флейк"], f"события: {rows}")


def run_load_stand(log_dir: Path, load: Path, wait: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_LOG_DIR", "GATES_"))}
    env.update(GATES_AUTO_INPUTS="0", GATES_LOADAVG_FILE=str(load), GATES_SOLO_LOAD_WAIT_SEC=wait, GATES_SOLO_LOAD_POLL_SEC="0.2")
    proc = subprocess.run(["bash", "-c", STAND_LOAD, "stand", str(log_dir), LIB, "1", "1", str(load)],
                          capture_output=True, text=True, timeout=120, env=env)
    return proc.stdout + proc.stderr


def seen(log_dir: Path, name: str) -> list[str]:
    path = log_dir / f"{name}.runs"
    return path.read_text(encoding="utf-8").split() if path.is_file() else []


def judge_load_wait() -> None:
    """Нагрузка 999 падает до 0.10 через 3 с после общего прогона: соло «срок» ждёт спада, «красная» — нет.
    Поломки: соло не ждёт (срок красный, видел 999); ждёт всякая красная («красная» видела 0.10);
    код 124 не считается сроком; предел ожидания не держится (стенд висит до таймаута пробы)."""
    with tempfile.TemporaryDirectory(prefix="gates-flake-load-") as tmp:
        log_dir, load = Path(tmp), Path(tmp) / "loadavg"
        load.write_text("999.00 999.00 999.00 1/1 1\n", encoding="utf-8")
        # Спад — через 3 с после первого хода последней проверки: соло без ожидания идёт раньше.
        dropper = subprocess.Popen(["bash", "-c", 'until [ -s "$1/срок124.runs" ]; do sleep 0.1; done; '
                                    'sleep 3; echo "0.10 0.10 0.10 1/1 1" > "$0"', str(load), tmp])
        out = run_load_stand(log_dir, load, "60")
        dropper.wait()
        case("срок под нагрузкой: соло ждало спада нагрузки и дошло (флейки 2, красная 1)",
             "СЧЁТ 0 1 2" in out and seen(log_dir, "срок")[1:] == ["0.10"]
             and seen(log_dir, "срок124")[1:] == ["0.10"],
             f"срок видел {seen(log_dir, 'срок')}, срок124 {seen(log_dir, 'срок124')}\n{out[-800:]}")
        case("срок под нагрузкой: вывод называет «не дошла» и ожидание спада",
             "не дошла · срок" in out, out[-800:])
        case("красная по делу: соло без ожидания нагрузки",
             seen(log_dir, "красная") == ["999.00", "999.00"], f"красная видела {seen(log_dir, 'красная')}")

    with tempfile.TemporaryDirectory(prefix="gates-flake-load-cap-") as tmp:
        log_dir, load = Path(tmp), Path(tmp) / "loadavg"
        load.write_text("999.00 999.00 999.00 1/1 1\n", encoding="utf-8")
        out = run_load_stand(log_dir, load, "1")
        case("нагрузка не спала за предел ожидания — соло всё равно идёт, красна — красная (3)",
             "СЧЁТ 0 3 0" in out and len(seen(log_dir, "срок")) == 2, out[-800:])


def judge_parallel_solo() -> None:
    """Поломки: соло по одному (интервалы соло не пересекаются, стена ~6 с); печать в порядке
    завершения (соло3 раньше соло1); счёт красных теряет параллельные (не 3)."""
    with tempfile.TemporaryDirectory(prefix="gates-flake-par-") as tmp:
        log_dir = Path(tmp)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_LOG_DIR", "GATES_"))}
        env.update(GATES_AUTO_INPUTS="0")
        out = subprocess.run(["bash", "-c", STAND_PAR, "stand", str(log_dir), LIB, "3"],
                             capture_output=True, text=True, timeout=120, env=env)
        out = out.stdout + out.stderr
        solo = []
        for n in (1, 2, 3):
            path = log_dir / f"соло{n}.t"
            lines = path.read_text().splitlines() if path.is_file() else []
            solo.append(tuple(map(float, lines[1].split())) if len(lines) == 2 else None)
        together = all(solo) and max(s for s, _ in solo) < min(e for _, e in solo)
        case("перепрогон красных разом: три соло шли одновременно", together, f"соло {solo}\n{out[-600:]}")
        order = re.findall(r"ПЛОХО · (соло\d) \(код 3\) — красная и соло", out)
        case("перепрогон разом: вердикты соло — в порядке объявления, счёт красных 3",
             order == ["соло1", "соло2", "соло3"] and "СЧЁТ 0 3 0" in out, f"порядок {order}\n{out[-600:]}")


QUARANTINE_ROW = """карантин:
  - гейт: "{gate}"
    карточка: hr.stand
    заведено: "{made}"
    срок: "{due}"
"""


def judge_quarantine_held() -> None:
    """Функция gates.sh «под действующим карантином?» на своём карантине и своей карте; судья — настоящий.
    Поломки: просроченная запись или запись без карточки снимает соло; действующая не снимает."""
    gates = Path(GATES_SH).read_text(encoding="utf-8")
    body = re.search(r"^gates_quarantine_held\(\) \{.*?^\}", gates, re.M | re.S)
    today, gate = datetime.now().date(), "флейки ворот"
    stands = {
        "действует": (gate, 2, "hr.stand", True), "просрочен": (gate, -1, "hr.stand", False),
        "карточки нет в карте": (gate, 2, "hr.other", False),
        "запись о другой проверке": ("карта", 2, "hr.stand", False)}
    for label, (row_gate, days, card, held) in stands.items():
        with tempfile.TemporaryDirectory(prefix="gates-held-") as tmp:
            root = Path(tmp)
            (root / "harness/config").mkdir(parents=True)
            (root / "scripts").symlink_to(ROOT / "scripts")
            (root / "harness/config/gates-quarantine.yaml").write_text(QUARANTINE_ROW.format(
                gate=row_gate, made=today - timedelta(days=3), due=today + timedelta(days=days)), encoding="utf-8")
            (root / "dev-map.yaml").write_text(
                f"lines:\n  - id: core\n    tasks:\n      - id: {card}\n        status: wip\n", encoding="utf-8")
            done = subprocess.run(
                ["bash", "-c", f'{body.group(0) if body else ""}\ngates_quarantine_held "$1"', "held", gate],
                capture_output=True, text=True, timeout=120, env={**os.environ, "ROOT": tmp})
            case(f"gates.sh, карантин «{label}»: {'без соло' if held else 'соло идёт'}",
                 body is not None and (done.returncode == 0) == held,
                 f"код {done.returncode}: {(done.stdout + done.stderr)[-300:]}")
    hackathon_end = gates.find('exit "$HK_RC"')
    case("gates.sh: о карантине спрашивают ворота с судом карантина, а не быстрые",
         gates.find("\nGATES_HELD_CHECK=gates_quarantine_held\n") > hackathon_end > 0,
         "строки нет или она до конца ветки --хакатон")


def main() -> int:
    judge_pass("последовательно", "1")
    judge_pass("пул 3", "3")

    with tempfile.TemporaryDirectory(prefix="gates-flake-again-") as tmp:
        log_dir = Path(tmp)
        run_stand(log_dir)
        out = run_stand(log_dir)
        line = flake_line(out)
        case("второй флейк той же проверки за неделю — «флейк 2 раз за 7 дней — починить»",
             "флейк 2 раз за 7 дней — починить" in line, f"строка: «{line}»\n{out[-600:]}")

    with tempfile.TemporaryDirectory(prefix="gates-flake-old-") as tmp:
        log_dir = Path(tmp)
        old = (datetime.now().astimezone() - timedelta(days=8)).isoformat(timespec="seconds")
        recent = (datetime.now().astimezone() - timedelta(days=6)).isoformat(timespec="seconds")
        rows = [{"v": 1, "ts": old, "src": "scripts/gates.sh", "event": "gate.flake", "outcome": "ok",
                 "data": {"name": "флейк"}},
                {"v": 1, "ts": recent, "src": "scripts/gates.sh", "event": "gate.flake", "outcome": "ok",
                 "data": {"name": "другая"}}]
        (log_dir / JOURNAL).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                       encoding="utf-8")
        line = flake_line(run_stand(log_dir))
        case("флейк старше 7 дней и флейк другой проверки не в счёт — «1 раз»",
             "флейк 1 раз за 7 дней" in line, f"строка: «{line}»")

    with tempfile.TemporaryDirectory(prefix="gates-flake-off-") as tmp:
        log_dir = Path(tmp)
        out = run_stand(log_dir, "0")
        case("без GATES_RECHECK красная считается сразу, перепрогона нет",
             "СЧЁТ 1 2" in out and runs(log_dir, "флейк") == 1 and not flake_rows(log_dir),
             f"запусков флейка {runs(log_dir, 'флейк')}\n{out[-600:]}")

    # Очередь слияния знает, что проверка красна на самом master (М4 тяжёлых прогонов): её
    # красная ветки соло не повторяется — флейк ветки дал бы ту же красную, что master.
    # Поломка: HARNESS_GATES_NO_RECHECK не читается (красная гонится дважды); снимает соло всем (флейк красный).
    with tempfile.TemporaryDirectory(prefix="gates-flake-norecheck-") as tmp:
        log_dir = Path(tmp)
        out = run_stand(log_dir, HARNESS_GATES_NO_RECHECK="другая|красная")
        case("HARNESS_GATES_NO_RECHECK: названная красная — без соло, флейк — с соло",
             (runs(log_dir, "красная"), runs(log_dir, "флейк"), "СЧЁТ 1 1 1" in out) == (1, 2, True),
             f"запусков красной {runs(log_dir, 'красная')}, флейка {runs(log_dir, 'флейк')}\n{out[-600:]}")

    # Поезд и очередь слияния берут имена из выбора, а там шард назван целиком: «долгая 1/2».
    # Поломка: со средой сверяется только имя без шарда — известная красная гонится второй раз.
    for named, want in (("долгая 1/2", (1, 2)), ("долгая", (1, 1))):
        with tempfile.TemporaryDirectory(prefix="gates-flake-shard-") as tmp:
            log_dir = Path(tmp)
            out = run_stand(log_dir, STAND_SHARDS="1", HARNESS_GATES_NO_RECHECK=named)
            got = (runs(log_dir, "долгая-1"), runs(log_dir, "долгая-2"))
            case(f"HARNESS_GATES_NO_RECHECK «{named}»: запусков шардов 1/2 и 2/2 — {want}", got == want,
                 f"запусков {got}\n{out[-600:]}")

    # Простой поезда 23.12: красная под действующим карантином выпуск не держит, а её соло шло 8 мин.
    # Поломка: GATES_HELD_CHECK не спрашивается (красная гонится дважды); снимает соло всем (флейк красный).
    with tempfile.TemporaryDirectory(prefix="gates-flake-held-") as tmp:
        log_dir = Path(tmp)
        out = run_stand(log_dir, STAND_HELD="красная")
        case("красная под карантином — без соло и названа «ПЛОХО», новая красная — с соло",
             (runs(log_dir, "красная"), runs(log_dir, "флейк"), "СЧЁТ 1 1 1" in out,
              "ПЛОХО · красная (код 3)" in out) == (1, 2, True, True),
             f"запусков красной {runs(log_dir, 'красная')}, флейка {runs(log_dir, 'флейк')}\n{out[-600:]}")

    judge_quarantine_held()
    judge_load_wait()
    judge_parallel_solo()

    gates = Path(GATES_SH).read_text(encoding="utf-8")
    finals = [m.start() for m in re.finditer(r'echo "=== итог', gates)]
    wired = all("gates_recheck_reds" in gates[gates.rfind("gates_wait_all", 0, at):at] for at in finals)
    case("gates.sh: перед каждым итогом после барьера — gates_recheck_reds",
         len(finals) >= 2 and wired, f"итогов {len(finals)}, у всех ли перепрогон: {wired}")
    case("gates.sh: включает перепрогон (GATES_RECHECK=1)",
         re.search(r"^GATES_RECHECK=1\b", gates, re.M) is not None, "строки GATES_RECHECK=1 нет")
    case("gates.sh: число флейков — в итоге прогона",
         all("flake" in gates[at:gates.find("\n", at)].lower() for at in finals), "строка итога не называет флейки")

    total = len(passed) + len(failed)
    print(f"ФЛЕЙКИ ВОРОТ: случаев {total}, неудач {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
