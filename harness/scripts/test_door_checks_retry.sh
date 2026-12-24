#!/usr/bin/env bash
#
# test_door_checks_retry.sh — проба плагина повтора упавших тестов
# (scripts/lib/door_checks_retry.py).
#
# Контракт плагина: после основного цикла pytest повторяет упавшие на call тесты
# один раз, по одному; все прошли → код выхода 0 и запись JSON в DCHK_RETRY_DIR.
# Без повтора: ошибка setup/teardown, -x, упавших больше DCHK_RETRY_MAX, MAX не задан или 0.
# Повтор — полным протоколом теста: обёртки (предел времени, filterwarnings) действуют и на нём. Настройку
# забирает импорт плагина: pytest, запущенный из conftest или из теста, её не видит.
#
# Где идёт pytest, первое годное: образ $RETRY_IMAGE (любой местный с python3 и pytest; каждый случай —
# одноразовый контейнер grs-retry-*, без сети, убирается только он); python $RETRY_PYTHON; python3 хоста.
# Нигде pytest нет — случаи плагина названы пропущенными, не зелёными, а сторона двери судится.
#   HARNESS_RETRY_PLUGIN=<копия плагина> — испытуемый файл (мутация копии).
# Код: 0 — неудач нет. Итог: «DOOR-CHECKS-RETRY: случаев N, неудач M, пропущено K».
set -uo pipefail
export LC_ALL=C.UTF-8
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
PLUGIN="${HARNESS_RETRY_PLUGIN:-$HERE/lib/door_checks_retry.py}"
IMAGE="${RETRY_IMAGE:-}"
PY="${RETRY_PYTHON:-python3}"
SKIPPED=0
source "$HERE/lib/selftest_cases.sh"

T=$(mktemp -d -t door-retry-proba.XXXXXX)
chmod 755 "$T"
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/plug"
cp "$PLUGIN" "$T/plug/door_checks_retry.py" 2>/dev/null

# Тесты случая: flaky — падает при первом вызове (метка в каталоге случая), потом зелёный.
write_tests() {  # $1 = каталог, $2.. = виды
    local d=$1 k; shift
    : > "$d/test_x.py"
    cat >> "$d/test_x.py" <<'PY'
import os, pytest
D = os.path.dirname(__file__)

def once(name):
    mark = os.path.join(D, name)
    first = not os.path.exists(mark)
    open(mark, "w").close()
    return first
PY
    for k in "$@"; do
        case "$k" in
            flaky1) printf 'def test_flaky1():\n    assert not once("m1")\n' ;;
            flaky2) printf 'def test_flaky2():\n    assert not once("m2")\n' ;;
            red) printf 'def test_red():\n    assert False\n' ;;
            green) printf 'def test_green():\n    assert True\n' ;;
            tdown) printf '@pytest.fixture\ndef td():\n    yield\n    if not once("td"):\n        raise RuntimeError("teardown при повторе")\n\ndef test_tdown(td):\n    assert not once("m3")\n' ;;
            nested) printf 'def test_nested():\n    import subprocess, sys\n    d = os.path.join(D, "inner")\n    os.makedirs(d, exist_ok=True)\n    with open(os.path.join(d, "test_in.py"), "w") as f:\n        f.write("def test_in():\\n    assert False\\n")\n    r = subprocess.run([sys.executable, "-m", "pytest", "-q", d], capture_output=True, text=True)\n    open(os.path.join(D, "inner.out"), "w").write(r.stdout)\n    assert r.returncode == 1\n' ;;
            exit) printf 'def test_exit():\n    pytest.exit("прервано", returncode=2)\n' ;;
            collerr) printf 'collerr' > "$d/.collerr"; printf 'def broken(:\n' > "$d/test_bad.py" ;;
            fx2) printf '@pytest.fixture(scope="module")\ndef mod():\n    open(os.path.join(D, "setups"), "a").write("x")\n\ndef test_fa(mod):\n    assert not once("ma")\n\ndef test_fb(mod):\n    assert not once("mb")\n' ;;
            warn) printf 'import warnings\n\n@pytest.mark.filterwarnings("error")\ndef test_warn():\n    warnings.warn("старый вызов", UserWarning)\n' ;;
            wrap) cat > "$d/conftest.py" <<'PY'
from pathlib import Path

import pytest


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    with open(Path(__file__).parent / "wraps", "a") as f:
        f.write("x")
    return (yield)
PY
                ;;
            confnest) mkdir -p "$d/inner"; printf 'def test_in():\n    assert False\n' > "$d/inner/test_in.py"
                cat > "$d/conftest.py" <<'PY'
import subprocess
import sys
from pathlib import Path

inner = Path(__file__).parent / "inner"
run = subprocess.run([sys.executable, "-m", "pytest", "-q", "--confcutdir", str(inner), str(inner)],
                     capture_output=True, text=True)
(Path(__file__).parent / "inner.out").write_text(run.stdout)
collect_ignore = ["inner"]
PY
                ;;
            inproc) mkdir -p "$d/inner"; printf 'def test_in():\n    assert False\n' > "$d/inner/test_in.py"
                printf 'collect_ignore = ["inner"]\n' > "$d/conftest.py"
                printf 'def test_inproc():\n    assert pytest.main(["-q", "--confcutdir", os.path.join(D, "inner"), os.path.join(D, "inner")]) == 1\n' ;;
            setup) printf '@pytest.fixture\ndef boom():\n    raise RuntimeError("setup")\n\ndef test_setup(boom):\n    pass\n' ;;
        esac >> "$d/test_x.py"
    done
}

# run_case <имя> <MAX> <доп. аргументы pytest> -- <виды тестов>: RC и число записей REC.
run_case() {
    local name=$1 max=$2 extra=$3; shift 4
    local d="$T/$name"
    mkdir -p "$d/rec"; chmod 777 "$d" "$d/rec"
    write_tests "$d" "$@"
    local -a vars=(PYTHONPATH="$ROOT/plug" DCHK_RETRY_DIR="$ROOT/$name/rec" ${max:+DCHK_RETRY_MAX="$max"}
                   PYTEST_ADDOPTS="-p door_checks_retry -p no:cacheprovider $extra" HOME=/tmp)
    if [ "$ROOT" = /x ]; then
        docker run --rm --network none --name "grs-retry-$name-$$" --user "$(id -u):$(id -g)" -v "$T:/x" -w "/x/$name" \
            "$IMAGE" env "${vars[@]}" python3 -m pytest -q > "$d/out" 2>&1
    else
        (cd "$d" && env -i PATH="$PATH" LC_ALL=C.UTF-8 "${vars[@]}" "$PY" -m pytest -q) > "$d/out" 2>&1
    fi
    RC=$?
    REC=$(find "$d/rec" -name '*.json' | wc -l)
    RECOVERED=$(cat "$d"/rec/*.json 2>/dev/null | grep -c '"recovered": *true')
    printf '    [%s] код %s, записей %s\n' "$name" "$RC" "$REC"
}

echo "--- повтор упавших тестов ($PLUGIN)"
ROOT=""  # каталог проб глазами pytest; пусто — гонять негде
if [ -n "$IMAGE" ] && docker image inspect "$IMAGE" >/dev/null 2>&1; then ROOT=/x
elif "$PY" -c 'import pytest' 2>/dev/null; then ROOT=$T; fi
if [ -n "$ROOT" ]; then
run_case a 20 "" -- green flaky1
case_check "а: флейк → код 0" 0 "$RC"
case_check "а: запись повтора с recovered" 1 "$RECOVERED"
case_check "а: имя флейка в записи" 1 "$(grep -c 'test_flaky1' "$T"/a/rec/*.json 2>/dev/null | head -1)"
run_case b 20 "" -- green red
case_check "б: стабильно красный → код 1" 1 "$RC"
case_check "б: записи не recovered" 0 "$RECOVERED"
run_case c 1 "" -- flaky1 flaky2
case_check "в: упавших больше порога → код 1" 1 "$RC"
case_check "в: записей нет (повтора не было)" 0 "$REC"
run_case d 20 "" -- green setup
case_check "г: ошибка setup → код 1" 1 "$RC"
case_check "г: записей нет" 0 "$REC"
run_case e 0 "" -- flaky1
case_check "д: порог 0 → без повтора, код 1" 1 "$RC"
case_check "д: записей нет" 0 "$REC"
run_case f 20 "-x" -- flaky1 green
case_check "е: -x → без повтора, код 1" 1 "$RC"
run_case g "" "" -- flaky1
case_check "ж: порог не задан → без повтора, код 1" 1 "$RC"
run_case i 20 "" -- flaky1 red
case_check "и: флейк + стабильно красный → код 1" 1 "$RC"
run_case j 20 "" -- tdown
case_check "к: teardown падает при повторе → код 1" 1 "$RC"
run_case k 20 "" -- red exit
case_check "л: pytest.exit при упавшем тесте → не зелёный, без повтора" "1 0" "$([ "$RC" -ne 0 ] && echo 1) $REC"
run_case l 20 "--continue-on-collection-errors" -- flaky1 collerr
case_check "м: ошибка сбора + флейк → код ≠0, без повтора" "1 0" "$([ "$RC" -ne 0 ] && echo 1) $REC"
run_case n 20 "" -- fx2
case_check "н: два флейка одного модуля — фикстура модуля поднята 2 раза (основной + повтор)" 2 "$(wc -c < "$T/n/setups" 2>/dev/null || echo 0)"
case_check "н: код 0" 0 "$RC"
case_check "о: строка повтора — последняя в выводе" да "$(grep -q 'door_checks_retry: 2 флейков, повтор зелёный — код 0' <<<"$(tail -n 1 "$T/n/out")" && echo да || echo нет)"
# Почему: тест продукта сам гонит pytest и ждёт от него красного; унаследовав DCHK_RETRY_DIR,
# вложенный прогон клал свою запись «не вылечен» в каталог шага и повторял чужие тесты.
run_case o 20 "" -- green nested
case_check "п: вложенный красный pytest, внешний зелёный → код 0" 0 "$RC"
case_check "п: записей повтора нет" 0 "$REC"
case_check "п: вложенный прогон был и повтора не делал" "да нет" "$(grep -q '1 failed' "$T/o/inner.out" 2>/dev/null && echo да || echo нет) $(grep -q door_checks_retry: "$T/o/inner.out" 2>/dev/null && echo да || echo нет)"
run_case p 20 "" -- flaky1 nested
case_check "р: флейк снаружи при вложенном красном → код 0, запись одна, recovered" "0 1 1" "$RC $REC $RECOVERED"
run_case h 20 "" -- flaky1 flaky2
case_check "з: два флейка в пределах порога → код 0" 0 "$RC"
# Почему: обёртки теста (предел времени, filterwarnings) стоят на протоколе; повтор мимо него снимал их, и
# стабильно красное становилось зелёным.
run_case q 20 "" -- warn
case_check "с: filterwarnings(error) действует и на повторе → код 1" 1 "$RC"
case_check "с: повтор был и не вылечил" "1 0" "$REC $RECOVERED"
run_case r 20 "" -- flaky1 wrap
case_check "т: обёртка протокола звана дважды — прогон и повтор, код 0" "2 0" "$(wc -c < "$T/r/wraps" 2>/dev/null) $RC"
# Почему: conftest грузится до pytest_configure; запущенный из него pytest наследовал настройку.
run_case s 20 "" -- green confnest
case_check "у: pytest из conftest — был, без повтора и записей" "0 да нет 0" "$RC $(grep -q '1 failed' "$T/s/inner.out" 2>/dev/null && echo да || echo нет) $(grep -q door_checks_retry: "$T/s/inner.out" 2>/dev/null && echo да || echo нет) $REC"
run_case t 20 "" -- inproc
case_check "ф: pytest.main из теста — без повтора и записей" "0 0" "$RC $REC"
else
    SKIPPED=30
    echo "  пропуск: случаи плагина (30) — pytest нет ни в образе RETRY_IMAGE «${IMAGE:-не задан}», ни у $PY"
fi


# ── сторона двери: окружение шага и сбор флейков (без docker) ──────────────
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
DR="$T/door"; mkdir -p "$DR/host/rec" "$DR/logs"
printf '%s' '{"recovered": true, "tests": [{"name": "t.py::test_a", "passed": true, "seconds": 1.5}]}' > "$DR/host/rec/retry-1.json"
printf '%s' '{"recovered": false, "tests": [{"name": "t.py::test_red", "passed": false, "seconds": 0.1}]}' > "$DR/host/rec/retry-2.json"
OUT=$(bash -c 'say() { printf "%s\n" "$*"; }
    source "$1" || exit 127
    DCHK_RETRY_HOST=$2/host; DCHK_RETRY_MAX=7; DCHK_LOG_ROOT=$2/logs; DCHK_SHA=abc
    dchk_retry_env "{\"env\": {\"PYTHONPATH\": \"/w\", \"PYTEST_ADDOPTS\": \"-q\"}}"
    echo ---
    dchk_collect_flaky nabor 3
    echo "FLAKY=$DCHK_FLAKY"' door "$LIB" "$DR" 2>&1)
case_check "дверь: PYTHONPATH дополняется, не теряется" да "$(grep -qx 'PYTHONPATH=/dchk:/w' <<<"$OUT" && echo да || echo нет)"
case_check "дверь: плагин в PYTEST_ADDOPTS вместе с опциями шага" да "$(grep -qx 'PYTEST_ADDOPTS=-p door_checks_retry -q' <<<"$OUT" && echo да || echo нет)"
case_check "дверь: порог передан плагину" да "$(grep -qx 'DCHK_RETRY_MAX=7' <<<"$OUT" && echo да || echo нет)"
case_check "дверь: флейк в логе выката" да "$(grep -q 'флейк: t.py::test_a, повтор зелёный' <<<"$OUT" && echo да || echo нет)"
case_check "дверь: флейк в записке набора" 'FLAKY=[{"step":3,"tests":[{"name":"t.py::test_a","seconds":1.5}]}]' "$(grep '^FLAKY=' <<<"$OUT")"
case_check "дверь: карантин flaky.jsonl — одна строка" 1 "$(wc -l < "$DR/logs/flaky.jsonl" 2>/dev/null || echo 0)"
case_check "дверь: не прошедший повтор не флейк" 0 "$(grep -c test_red "$DR/logs/flaky.jsonl" 2>/dev/null)"


# Почему: каталог записей пишет код ветки — запись-ссылка показала бы двери чужой файл хоста.
printf '%s' '{"recovered": true, "tests": [{"name": "t.py::chuzhoj", "seconds": 1}]}' > "$DR/chuzhoj.json"
ln -s "$DR/chuzhoj.json" "$DR/host/rec/retry-3.json"
OUT=$(bash -c 'say() { printf "%s\n" "$*"; }
    source "$1" || exit 127
    DCHK_RETRY_HOST=$2/host; DCHK_LOG_ROOT=$2/logs; dchk_collect_flaky nabor 3; echo "FLAKY=$DCHK_FLAKY"' door "$LIB" "$DR" 2>&1)
case_check "дверь: запись-ссылка не читается" 'FLAKY=[]' "$(grep '^FLAKY=' <<<"$OUT")"
case_check "дверь: непринятая запись названа, чужой файл цел" "1 да" \
    "$(grep -c 'запись повтора не принята.*retry-3.json' <<<"$OUT") $([ -e "$DR/chuzhoj.json" ] && echo да || echo нет)"
# Почему: повтор красит красное зелёным — копия получает его только своим ключом.
threshold() {  # $1 = ключ, $2 = JSON набора → порог и подключён ли плагин
    TMPDIR=$DR STACK_CHECK_RETRY_FAILED=$1 bash -c 'say() { printf "%s\n" "$*"; }
        source "$1" || exit 127
        dchk_limits_ok; dchk_retry_setup "$2"; echo "$DCHK_RETRY_MAX ${DCHK_RETRY_HOST:+плагин}"' door "$LIB" "$2" 2>&1
}
case_check "порог: ключ пуст → повтора нет" "0 " "$(threshold "" '{}')"
case_check "порог: ключ 7 → плагин с порогом 7" "7 плагин" "$(threshold 7 '{}')"
case_check "порог: поле набора старше ключа" "0 " "$(threshold 7 '{"retry_failed":0}')"

# ── хронический флейк и итог выката (без docker) ───────────────────────────
CR="$T/chron"; mkdir -p "$CR"
for r in r1 r2; do printf '{"run":"%s","suite":"nabor","names":["t.py::test_a"]}\n' "$r"; done > "$CR/flaky-runs.jsonl"
printf '{"run":"r0","suite":"drugoj","names":[]}\n' >> "$CR/flaky-runs.jsonl"
chronic() {  # $1 = JSON набора, $2 = DCHK_FLAKY → слова вердикта
    bash -c 'say() { printf "%s\n" "$*"; }
        source "$1" || exit 127
        DCHK_LOG_ROOT=$2; DCHK_FLAKY=$4
        if dchk_chronic_check nabor "$3"; then echo "ХРОНИЧЕСКИЙ: $DCHK_REASON"; else echo "ЧИСТО"; fi' x "$LIB" "$CR" "$1" "$2" 2>&1
}
FL='[{"step":1,"tests":[{"name":"t.py::test_a","seconds":1}]}]'
case_check "хронический: тот же тест в 3 запусках подряд → красный с причиной" да \
    "$(grep -q 'ХРОНИЧЕСКИЙ: хронический флейк t.py::test_a — разобрать' <<<"$(chronic '{}' "$FL")" && echo да || echo нет)"
case_check "хронический: другой тест в этом запуске → чисто" ЧИСТО \
    "$(chronic '{}' '[{"step":1,"tests":[{"name":"t.py::test_b","seconds":1}]}]')"
case_check "хронический: порог flaky_runs 0 → не судим" ЧИСТО "$(chronic '{"flaky_runs":0}' "$FL")"
case_check "хронический: порог 4, в журнале 2 запуска → чисто" ЧИСТО "$(chronic '{"flaky_runs":4}' "$FL")"
# Почему: оборванная строка журнала — обычный след обрыва двери; одна она выключала суд навсегда.
printf '{"run":"r3","sui\n' >> "$CR/flaky-runs.jsonl"
case_check "хронический: битая строка журнала суд не выключает" да \
    "$(grep -q 'ХРОНИЧЕСКИЙ' <<<"$(chronic '{}' "$FL")" && echo да || echo нет)"
SUM=$(bash -c 'say() { printf "%s\n" "$*"; }
    source "$1" || exit 127
    DCHK_RESULTS=$2; dchk_flaky_summary' x "$LIB" '[{"name":"n","flaky":[{"step":1,"tests":[{"name":"t.py::test_a"},{"name":"t.py::test_b"}]}]}]' 2>&1)
case_check "итог выката: «флейк 2: имена»" "флейк 2: t.py::test_a, t.py::test_b" "$SUM"

echo "DOOR-CHECKS-RETRY: случаев $CASES_PATHS, неудач $CASES_FAILED, пропущено $SKIPPED"
[ "$CASES_FAILED" -eq 0 ]
