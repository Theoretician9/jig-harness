#!/usr/bin/env bash
#
# test_probe_stand_sweep.sh — проба уборки стендов у проб, поднимающих настоящий
# tg-dispatcher.sh (карточка hr.dispatcher-probes-leak).
#
# ЧТО ОХРАНЯЕТ. Диспетчер стенда запускается через setsid — в своей сессии, и
# сигнал, убивший пробу, до него не доходит. Пробу, убитую KILL-ом (timeout -k у
# прогона мутаций и ворот), EXIT-ловушка не убирает, а обработчик голосовых живёт
# в своей сессии и переживает убийство группы диспетчера: 04.11 нашлось 13
# сиротских диспетчеров и 29 процессов python со стендов.
#
# Пути (на каждую пробу; печатается их число):
#   1. выход: проба доходит до конца — код 0, процессов стенда после неё нет;
#   2. TERM посреди случая «диспетчер» — код 143, процессов стенда нет;
#   3. KILL посреди случая «диспетчер» оставляет сирот, следующий прогон той же
#      пробы их убирает;
#   4. стенд живого хозяина (параллельный прогон) следующий прогон не трогает.
#
#   bash scripts/test_probe_stand_sweep.sh [--случай пауза|лок|голос|метки|след|ворота|прогоны]
# «ворота» — общая уборка в начале scripts/gates.sh: мёртвый хозяин, живой, без owner.
# «прогоны» — каталоги harness-run-* ворот, убитых KILL: следующие ворота убирают только доказанно мёртвые.
# Метки и след уборку берут из scripts/lib/stand_sweep.sh: их пути судят и её.
# Код возврата: 0 — зелёная, 1 — красная. Последняя строка — итог с числом путей.
# Пробы берутся от места самой пробы (../ от scripts/): мутации идут «из-копии».
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"

# имя случая | файл пробы | префикс стенда | быстрый случай пробы (без диспетчера)
SUBJECTS=(
    "пауза|test_pane_door_pause.sh|proba-pane-door-|дверь"
    "лок|test_pane_lock_instant.sh|proba-pane-lock-|код"
    "голос|test_voice_worker.sh|proba-voice-worker-|код"
    "метки|test_delivery_marks.sh|proba-delivery-marks-|код"
    "след|test_delivery_trace.sh|proba-delivery-trace-|код"
)

ONLY=""
if [ "${1:-}" = "--случай" ]; then
    ONLY="${2:-}"
    case "$ONLY" in пауза|лок|голос|метки|след|ворота|прогоны) ;; *) echo "ПРОБА: неизвестный случай «$ONLY» (пауза|лок|голос|метки|след|ворота|прогоны)"; exit 1 ;; esac
elif [ -n "${1:-}" ]; then
    echo "ПРОБА: неизвестный ключ «$1»"; exit 1
fi

source "$KOREN/scripts/lib/selftest_cases.sh"

W=$(mktemp -d /tmp/proba-stand-sweep-XXXXXX)
CHILDREN=()   # прогоны проб и приманки — убрать при любом выходе
OWN_DIRS=()   # стенды, которые эта проба создала или осиротила сама
cleanup() {
    local p d
    for p in "${CHILDREN[@]}"; do kill -TERM "$p" 2>/dev/null; done
    sleep 1
    for p in "${CHILDREN[@]}"; do kill -KILL "$p" 2>/dev/null; done
    for d in "${OWN_DIRS[@]}"; do
        for p in $(stand_pids "$d"); do kill -KILL "$p" 2>/dev/null; done
        rm -rf "$d"
    done
    rm -rf "$W"
}
trap cleanup EXIT

stand_pids() {  # $1 = каталог стенда со слешем, $2 = подстрока командной строки (необязательно)
    local f pid
    for f in /proc/[0-9]*/environ; do
        grep -qaF -- "=$1" "$f" 2>/dev/null || continue
        pid="${f#/proc/}"; pid="${pid%/environ}"
        [ -z "${2:-}" ] || grep -qaF -- "$2" "/proc/$pid/cmdline" 2>/dev/null || continue
        echo "$pid"
    done
}
count() { stand_pids "$@" | wc -l; }
stand_of() {  # $1 = префикс, $2 = pid хозяина → каталог его стенда со слешем
    local f
    for f in /tmp/"$1"*/owner; do
        [ "$(cat "$f" 2>/dev/null)" = "$2" ] && { echo "${f%owner}"; return 0; }
    done
    return 1
}
# shellcheck disable=SC1091
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"
# shellcheck disable=SC2034
WAIT_FOR_STEP=0.2
alive() { kill -0 "$1" 2>/dev/null; }
running() { ps -o stat= -p "$1" 2>/dev/null | grep -qv Z; }  # зомби — уже убит
dispatcher_up() { [ "$(count "$1" tg-dispatcher.sh)" -gt 0 ]; }

# $1 = префикс, $2 = файл пробы, $3 = файл вывода; запускает случай «диспетчер» и
# ждёт диспетчер стенда. Итог в RUN_PID и RUN_DIR («-» — стенда с диспетчером нет):
# прогон обязан быть ребёнком этой оболочки, иначе его код не дождаться.
start_dispatcher_run() {
    bash "$KOREN/scripts/$2" --случай диспетчер > "$3" 2>&1 < /dev/null &
    RUN_PID=$!; CHILDREN+=("$RUN_PID"); RUN_DIR=-
    wait_for 10 stand_of "$1" "$RUN_PID" >/dev/null || return 0
    RUN_DIR=$(stand_of "$1" "$RUN_PID")
    wait_for 60 dispatcher_up "$RUN_DIR" || RUN_DIR=-
}
leftover() {  # $1 = каталог стенда или «-»; печатает число процессов, остальное — в журнал
    local p
    [ "$1" != - ] || { echo нет-стенда; return; }
    for p in $(stand_pids "$1"); do ps -o pid=,etime=,args= -p "$p" | sed 's/^/    остался: /' >&2; done
    count "$1"
}

judge() {  # $1 = имя, $2 = файл пробы, $3 = префикс, $4 = быстрый случай
    local name="$1" probe="$2" prefix="$3" quick="$4"
    local pid d seen code xpid xd fake_live fake_dead decoy_live decoy_dead gone
    echo "── $name: $probe"

    # 1. выход
    bash "$KOREN/scripts/$probe" --случай диспетчер > "$W/$name-exit.out" 2>&1 < /dev/null &
    pid=$!; CHILDREN+=("$pid")
    wait_for 10 stand_of "$prefix" "$pid" >/dev/null
    d=$(stand_of "$prefix" "$pid") || d=""
    seen=нет
    while alive "$pid"; do
        [ -n "$d" ] && dispatcher_up "$d" && seen=да
        sleep 0.3
    done
    wait "$pid"; code=$?
    case_check "$name, выход: код пробы" 0 "$code"
    case_check "$name, выход: диспетчер стенда был виден (стенд найден по хозяину)" да "$seen"
    sleep 1
    case_check "$name, выход: процессов стенда после конца" 0 "$(leftover "${d:--}")"
    [ "$code" = 0 ] || tail -5 "$W/$name-exit.out" | sed 's/^/    /'

    # 2. TERM
    start_dispatcher_run "$prefix" "$probe" "$W/$name-term.out"; pid=$RUN_PID; d=$RUN_DIR
    case_check "$name, TERM: диспетчер стенда поднялся" да "$( [ "$d" != - ] && echo да || echo нет)"
    kill -TERM "$pid"
    wait_for 30 bash -c "! kill -0 $pid 2>/dev/null"
    wait "$pid"; code=$?
    case_check "$name, TERM: код пробы" 143 "$code"
    sleep 1
    case_check "$name, TERM: процессов стенда после TERM" 0 "$(leftover "$d")"

    # 3–4. KILL оставляет сирот; рядом стенд живого хозяина и стенд мёртвого.
    start_dispatcher_run "$prefix" "$probe" "$W/$name-kill.out"; xpid=$RUN_PID; xd=$RUN_DIR
    [ "$xd" != - ] && OWN_DIRS+=("$xd")
    kill -KILL "$xpid"; wait "$xpid" 2>/dev/null
    sleep 0.5
    case_check "$name, KILL: процессы стенда пережили пробу (условие)" да \
        "$( [ "$xd" != - ] && [ "$(count "$xd")" -gt 0 ] && echo да || echo нет)"
    fake_live=$(mktemp -d "/tmp/${prefix}XXXXXX"); OWN_DIRS+=("$fake_live/")
    echo $$ > "$fake_live/owner"
    PROBA_STAND="$fake_live/" sleep 600 &
    decoy_live=$!; CHILDREN+=("$decoy_live"); disown "$decoy_live"
    fake_dead=$(mktemp -d "/tmp/${prefix}XXXXXX"); OWN_DIRS+=("$fake_dead/")
    ( : ) & gone=$!; wait "$gone"
    echo "$gone" > "$fake_dead/owner"
    PROBA_STAND="$fake_dead/" sleep 600 &
    decoy_dead=$!; CHILDREN+=("$decoy_dead"); disown "$decoy_dead"
    bash "$KOREN/scripts/$probe" --случай "$quick" > "$W/$name-quick.out" 2>&1 < /dev/null
    code=$?
    case_check "$name, следующий прогон («$quick»): код" 0 "$code"
    case_check "$name, следующий прогон: процессов стенда, убитого KILL" 0 \
        "$(leftover "$xd")"
    case_check "$name, следующий прогон: процесс стенда мёртвого хозяина убит" нет "$(yes_no running "$decoy_dead")"
    case_check "$name, следующий прогон: процесс стенда живого хозяина цел" да "$(yes_no running "$decoy_live")"
    PATHS_JUDGED=$((PATHS_JUDGED + 4))
}

# Ворота подметают стенды всех проб разом: сирота пробы, которая сама больше не
# идёт, иначе живёт до её следующего прогона. Префикс — свой (дверь
# GATES_STAND_PREFIX): чужие стенды машины проба не трогает.
judge_gates() {
    local prefix="proba-gates-sweep-$$-" live dead bare decoy_live decoy_dead decoy_bare gone code
    echo "── ворота: scripts/gates.sh"
    live=$(mktemp -d "/tmp/${prefix}XXXXXX"); OWN_DIRS+=("$live/")
    echo $$ > "$live/owner"
    dead=$(mktemp -d "/tmp/${prefix}XXXXXX"); OWN_DIRS+=("$dead/")
    ( : ) & gone=$!; wait "$gone"
    echo "$gone" > "$dead/owner"
    bare=$(mktemp -d "/tmp/${prefix}XXXXXX"); OWN_DIRS+=("$bare/")
    PROBA_STAND="$live/" setsid sleep 600 & decoy_live=$!; CHILDREN+=("$decoy_live"); disown "$decoy_live"
    PROBA_STAND="$dead/" setsid sleep 600 & decoy_dead=$!; CHILDREN+=("$decoy_dead"); disown "$decoy_dead"
    PROBA_STAND="$bare/" setsid sleep 600 & decoy_bare=$!; CHILDREN+=("$decoy_bare"); disown "$decoy_bare"
    GATES_STAND_PREFIX="/tmp/$prefix" bash "$KOREN/scripts/gates.sh" --selftest > "$W/gates.out" 2>&1 < /dev/null
    code=$?
    case_check "ворота: код самотеста ворот" 0 "$code"
    [ "$code" = 0 ] || tail -5 "$W/gates.out" | sed 's/^/    /'
    case_check "ворота: процесс стенда мёртвого хозяина убит" нет "$(yes_no running "$decoy_dead")"
    case_check "ворота: процесс стенда живого хозяина цел" да "$(yes_no running "$decoy_live")"
    case_check "ворота: процесс каталога без owner цел" да "$(yes_no running "$decoy_bare")"
    PATHS_JUDGED=$((PATHS_JUDGED + 3))
}

# Подставной sudo: право есть у читателя, который существует. Настоящий sudo копии пускает лишь root-овую
# копию читателя (USTANOVIT.sh, шаг 1б), и проба краснела бы от прав машины, а не от уборки.
fake_sudo() {
    mkdir -p "$W/bin"
    cat > "$W/bin/sudo" <<'SH'
#!/bin/bash
[ "$1" = -n ] && shift
[ "$1" = -l ] || exec "$@"
[ -x "$2" ]
SH
    chmod +x "$W/bin/sudo"
}
gates_under() { # $1 = каталог прогонов; прочие доводы — окружение: самотест ворот со своим журналом
    local runs="$1"; shift
    # Читатель держателей — из судимого дерева, а не root-овая копия установки.
    env PATH="$W/bin:$PATH" TMPDIR="$runs" LOG_DIR="$W/log" GATES_STAND_PREFIX="$W/none-" "HARNESS_HOLDERS_READER=$KOREN/scripts/tmp-sweep.py" \
        "$@" bash "$KOREN/scripts/gates.sh" --selftest
}
owner_line() { # $1 = pid → «pid время-запуска пространство-pid»
    echo "$1 $(sed 's/.*) //' "/proc/$1/stat" | cut -d' ' -f20) $(readlink "/proc/$1/ns/pid")"
}
judge_runs() {
    local runs="$W/runs" killed pid name decoy code gone
    echo "── прогоны: scripts/gates.sh, scripts/tmp-sweep.py"
    mkdir -p "$runs" "$W/log"
    fake_sudo
    gates_under "$runs" HEAVY_SLOT_HELD=1 > "$W/killed.out" 2>&1 < /dev/null &
    CHILDREN+=("$!")
    if ! wait_for 60 compgen -G "$runs/harness-run-*/.gates-owner" > /dev/null; then
        case_check "прогоны: ворота пометили свой каталог хозяином" да нет
        return
    fi
    killed=$(dirname "$(compgen -G "$runs/harness-run-*/.gates-owner" | head -1)")
    read -r pid _ < "$killed/.gates-owner"
    kill -KILL "$pid"; sleep 1
    case_check "прогоны: каталог ворот, убитых KILL, остался (условие)" да "$(yes_no test -d "$killed")"
    echo данные > "$killed/дамп.sql"

    ( : ) & gone=$!; wait "$gone"
    sleep 600 & decoy=$!; CHILDREN+=("$decoy"); disown "$decoy"
    for name in alive no-owner empty-owner reused held other-ns; do mkdir -p "$runs/harness-run-$name"; done
    owner_line "$decoy" > "$runs/harness-run-alive/.gates-owner"
    : > "$runs/harness-run-empty-owner/.gates-owner"
    echo "$decoy 1 $(readlink /proc/self/ns/pid)" > "$runs/harness-run-reused/.gates-owner"
    echo "$gone 1 $(readlink /proc/self/ns/pid)" > "$runs/harness-run-held/.gates-owner"
    echo "$gone 1 pid:[1]" > "$runs/harness-run-other-ns/.gates-owner"
    TMPDIR="$runs/harness-run-held" setsid sleep 600 & CHILDREN+=("$!"); disown "$!"
    mkdir -p "$W/outside"; echo "$gone 1 $(readlink /proc/self/ns/pid)" > "$W/outside/.gates-owner"
    ln -s "$W/outside" "$runs/harness-run-link"

    sweep_runs() { # $@ = окружение: тот же вызов, что у ворот, без их самотеста
        env PATH="$W/bin:$PATH" LOG_DIR="$W/log" "HARNESS_HOLDERS_READER=$KOREN/scripts/tmp-sweep.py" "$@" \
            bash -c '. "$1"; sweep_dead_runs "$2"' _ "$KOREN/scripts/lib/stand_sweep.sh" "$runs" 2>&1 < /dev/null
    }
    case_check "прогоны: TMP_SWEEP_ENABLED=0 — чужой каталог цел, число лежащих названо" "да да" \
        "$(yes_no grep -q "каталогов убитых прогонов 3, не убраны: TMP_SWEEP_ENABLED" <<< "$(sweep_runs TMP_SWEEP_ENABLED=0)") $(yes_no test -d "$killed")"
    sweep_runs TMP_SWEEP_ENABLED=1 HARNESS_HOLDERS_READER=/нет-читателя > "$W/no-right.out"
    case_check "прогоны: нет права видеть чужие процессы — каталог мёртвого прогона цел" да "$(yes_no test -d "$killed")"
    gates_under "$runs" TMP_SWEEP_ENABLED=1 > "$W/next.out" 2>&1 < /dev/null; code=$?
    case_check "прогоны: код следующих ворот" 0 "$code"
    [ "$code" = 0 ] || tail -5 "$W/next.out" | sed 's/^/    /'
    case_check "прогоны: каталог ворот, убитых KILL, убран" нет "$(yes_no test -d "$killed")"
    case_check "прогоны: pid занят другим процессом — каталог убран" нет "$(yes_no test -d "$runs/harness-run-reused")"
    case_check "прогоны: каталог живых ворот цел" да "$(yes_no test -d "$runs/harness-run-alive")"
    case_check "прогоны: каталог без метки хозяина цел" да "$(yes_no test -d "$runs/harness-run-no-owner")"
    case_check "прогоны: каталог с пустой меткой цел" да "$(yes_no test -d "$runs/harness-run-empty-owner")"
    case_check "прогоны: хозяин мёртв, но каталог держит процесс — цел" да "$(yes_no test -d "$runs/harness-run-held")"
    case_check "прогоны: хозяин из другого пространства pid — цел" да "$(yes_no test -d "$runs/harness-run-other-ns")"
    case_check "прогоны: ссылка и её цель целы" "да да" \
        "$(yes_no test -L "$runs/harness-run-link") $(yes_no test -f "$W/outside/.gates-owner")"
    case_check "прогоны: в журнале удалений два каталога" 2 "$(grep -c '"действие": "удалено"' "$W/log/уборка-tmp.jsonl")"
    PATHS_JUDGED=$((PATHS_JUDGED + 10))
}

PATHS_JUDGED=0
for s in "${SUBJECTS[@]}"; do
    IFS='|' read -r name probe prefix quick <<< "$s"
    [ -z "$ONLY" ] || [ "$ONLY" = "$name" ] || continue
    judge "$name" "$probe" "$prefix" "$quick"
done
[ -z "$ONLY" ] || [ "$ONLY" = ворота ] && judge_gates
[ -z "$ONLY" ] || [ "$ONLY" = прогоны ] && judge_runs

echo "судимых путей: $PATHS_JUDGED"
[ "$PATHS_JUDGED" -gt 0 ] || { echo "ПРОБА КРАСНАЯ: не судилось ни одного пути"; exit 1; }
[ "$CASES_FAILED" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: путей $PATHS_JUDGED, случаев $CASES_PATHS"; exit 0; }
echo "ПРОБА КРАСНАЯ: путей $PATHS_JUDGED, неудач $CASES_FAILED из $CASES_PATHS"; exit 1
