#!/usr/bin/env bash
# Проба общего пула тяжёлых прогонов (scripts/heavy-slot.sh, спека шага 2 § 4.2).
#
# Стенд свой: каталог mktemp, свой install.conf (LOG_DIR стенда) и harness.conf
# (HEAVY_SLOTS); замки мест и журнал событий — под стендом, боевые не трогаются.
# Двери мутаций: HEAVY_SLOT_SH — обёртка; HEAVY_SLOT_GATES, HEAVY_SLOT_PRECOMMIT,
# HEAVY_SLOT_ACCEPTANCE — вызывающие, которые обязаны идти через пул; HEAVY_SLOT_PUBLISH —
# выпуск, который ставит метку (и), HEAVY_SLOT_RELEASE_LIB — её библиотека.
# --только-память — один случай (ц); --только-короткие — (ч) и (ш); --только-выпуск — (щ).
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
SLOT="${HEAVY_SLOT_SH:-$HERE/heavy-slot.sh}"
GATES="${HEAVY_SLOT_GATES:-$HERE/gates.sh}"
PRECOMMIT="${HEAVY_SLOT_PRECOMMIT:-$HERE/pre-commit-gate.sh}"
ACCEPTANCE="${HEAVY_SLOT_ACCEPTANCE:-$HERE/acceptance.py}"
PUBLISH="${HEAVY_SLOT_PUBLISH:-$HERE/publish.sh}"
RELEASE_LIB="${HEAVY_SLOT_RELEASE_LIB:-$HERE/lib/release_mark.sh}"
source "$HERE/lib/selftest_cases.sh"
source "$HERE/lib/test_helpers.sh"

T=$(mktemp -d -t proba-heavy-slot-XXXXXX)
PIDS=()
cleanup() {
    local p
    for p in ${PIDS[@]+"${PIDS[@]}"}; do kill -KILL -- "-$p" 2>/dev/null; kill -KILL "$p" 2>/dev/null; done
    rm -rf "$T"
}
trap cleanup EXIT

mkdir -p "$T/log"
printf 'LOG_DIR="%s"\n' "$T/log" > "$T/install.conf"
printf 'HEAVY_SLOTS=2\n' > "$T/harness.conf"
unset HEAVY_SLOT_HELD HARNESS_IN_CHECKS_SLICE HEAVY_SLOTS HARNESS_LOG_DIR HARNESS_EVENTS_STATE HARNESS_RELEASE_PID HEAVY_SLOT_KEEP_CPU HEAVY_SLOT_MEM_MB HEAVY_SLOT_MEM_WAIT_S
export HARNESS_RELEASE_MARK="$T/release.mark"
export HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" LOG_DIR="$T/log"
export HARNESS_TASK=hr.proba-heavy-slot
# Проба сама бывает в срезе (ночные ворота): срез стенда назван файлом, а не машиной.
echo '0::/system.slice/proba.service' > "$T/cgroup-off"
export HARNESS_CHECKS_SLICE_CGROUP_FILE="$T/cgroup-off"
EVENTS="$T/log/heavy-slots.jsonl"

slot() { bash "$SLOT" -- "$@"; }

QUEUE="$T/log/heavy-slots/queue"
live_tickets() {
    local t n=0
    for t in "$QUEUE"/*; do [ -e "$t" ] && ! flock -n "$t" true 2>/dev/null && n=$((n + 1)); done
    echo "$n"
}
wait_tickets() {  # ждёт до 20 с, пока живых билетов станет $1
    local _
    for _ in $(seq 1 100); do [ "$(live_tickets)" = "$1" ] && return; sleep 0.2; done
    echo "  ПЛОХО стенд: живых билетов $(live_tickets), ждали $1" >&2
}

# Держатель единственного места в своей группе процессов; ждёт, пока место взято.
hold_one() {  # $1 = секунд держать; ставит HOLDER (pid обёртки)
    HEAVY_SLOTS=1 setsid bash "$SLOT" -- sleep "$1" </dev/null >/dev/null 2>&1 &
    HOLDER=$!
    PIDS+=("$HOLDER")
    # Судим по записи держателя, а не по замку: замок бывает ещё за предыдущей командой.
    local _ holder
    for _ in $(seq 1 200); do
        holder=$(cut -d' ' -f1 "$T/log/heavy-slots/1.who" 2>/dev/null)
        [ "$holder" = "$HOLDER" ] && return 0
        sleep 0.1
    done
    echo "  ПЛОХО стенд: держатель не взял место за 20 с" >&2
}

free_slot_1() {  # гасит держателя и ждёт, пока место 1 свободно
    kill -KILL -- "-$HOLDER" 2>/dev/null
    local _
    for _ in $(seq 1 40); do flock -n "$T/log/heavy-slots/1.lock" true 2>/dev/null && return; sleep 0.1; done
}

peak_of() {  # сколько команд шло разом по следу $1 (строки «s время» и «e время»)
    python3 - "$1" <<'PY'
import sys
moves = sorted((float(t), 1 if k == "s" else -1) for k, t in (l.split() for l in open(sys.argv[1])))
now = peak = 0
for _, d in sorted(moves, key=lambda m: (m[0], m[1])):
    now += d
    peak = max(peak, now)
print(peak)
PY
}

memory() { printf 'MemTotal: 64000000 kB\nMemAvailable: %s kB\n' "$(( $1 * 1024 ))" > "$HEAVY_SLOT_MEMINFO"; }

finish() { echo "heavy-slot: путей $CASES_PATHS, неудач $CASES_FAILED"; [ "$CASES_FAILED" = 0 ]; exit; }

# Обёртка стенда с подменёнными сроками: $1 = имя копии, дальше — выражения sed; ставит SLOT_COPY.
slot_copy() {
    local home="$T/$1/scripts"; shift
    mkdir -p "$home"
    ln -sfn "$HERE/lib" "$home/lib"
    sed "$@" "$SLOT" > "$home/heavy-slot.sh"
    SLOT_COPY="$home/heavy-slot.sh"
}

past() {  # $1 = команда, $2 = секунд: замер, который пул пишет в конце прогона
    printf '{"event": "heavy.slot-done", "data": {"секунд": "%s", "команда": "%s "}}\n' "$2" "$1" >> "$EVENTS"
}
queued() {  # $1 = проба стенда, дальше — ключи обёртки; ждёт, пока заявка встанет в очередь
    local script="$T/cmd/scripts/test_$1.sh" n; shift
    n=$(live_tickets)
    HEAVY_SLOTS=1 setsid bash "$SLOT_COPY" "$@" -- bash "$script" </dev/null >/dev/null 2>&1 &
    PIDS+=("$!")
    wait_tickets "$((n + 1))"
}
taken_order() {  # ждёт $1 строк и отдаёт порядок
    local _
    for _ in $(seq 1 300); do [ "$(cat "$T/short-order" 2>/dev/null | wc -l)" -ge "$1" ] && break; sleep 0.2; done
    paste -sd' ' "$T/short-order" 2>/dev/null
    rm -f "$T/short-order"
}
length_of() { LOG_DIR="$T/log" python3 -I "$HERE/lib/run_length.py" -- "$@"; echo "$?"; }

short_first_cases() {
    echo "(ч) короткие прогоны — раньше долгих"
    # БОЛЬНОЙ СЛУЧАЙ: проба одного случая на полминуты стояла в общем ряду с часовыми больше часа.
    local name gate command
    mkdir -p "$T/cmd/scripts"
    for name in long short fresh; do echo "echo $name >> '$T/short-order'" > "$T/cmd/scripts/test_$name.sh"; done
    rm -f "$EVENTS"
    # Замер сделан в другом дереве: команда та же.
    past "bash /repo/worktrees/agent-1/scripts/test_long.sh" 3000
    past "bash scripts/test_short.sh" 20
    slot_copy yields "s/^LONG_YIELD_S=.*/LONG_YIELD_S=600/"
    hold_one 600; wait_tickets 0
    queued long; queued short; queued fresh
    free_slot_1
    case_check "(ч) БОЛЬНОЙ СЛУЧАЙ: долгая пришла первой — короткая и без замера идут раньше" \
        "short fresh long" "$(taken_order 3)"
    wait_tickets 0
    hold_one 600; wait_tickets 0
    queued long; queued short; queued fresh --не-дольше 300; queued long --вне-очереди "стенд"
    free_slot_1
    case_check "(ч) вне очереди и коммит — впереди коротких, как прежде" "long fresh short long" "$(taken_order 4)"
    wait_tickets 0
    slot_copy impatient "s/^LONG_YIELD_S=.*/LONG_YIELD_S=3/"
    hold_one 600; wait_tickets 0
    queued long; sleep 4; queued short
    free_slot_1
    case_check "(ч) голодания нет: долгую, прождавшую предел обхода, короткая не обходит" "long short" "$(taken_order 2)"
    wait_tickets 0

    HEAVY_SLOTS=1 bash "$SLOT" -- bash -c 'sleep 2; exit 7' 2>/dev/null
    case_check "(ч) прогон кончился — его длительность в журнале" 1 \
        "$(grep '"heavy.slot-done"' "$EVENTS" | grep 'exit 7' | grep '"где": "1"' | grep '"код": "7"' | grep -c '"секунд": "[2-9]"')"
    case_check "(ч) без замера — короткая" 1 "$(length_of bash scripts/test_fresh.sh)"
    past "bash scripts/test_fresh.sh" 500
    case_check "(ч) превысила срок — дальше долгая" 0 "$(length_of bash scripts/test_fresh.sh)"
    case_check "(ч) другой случай той же пробы — другая команда" 1 "$(length_of bash scripts/test_fresh.sh --случай a)"
    past "bash scripts/test_fresh.sh" 1
    case_check "(ч) один быстрый провал долгую короткой не делает" 0 "$(length_of bash scripts/test_fresh.sh)"
    IFS=$'\t' read -r gate command < <(sed -nE 's/^ *проверка "([^"$]+)" +((bash|python3) scripts\/[a-z_]+\.(sh|py))$/\1\t\2/p' "$HERE/gates.sh" | head -1)
    printf '{"event": "gate.check", "data": {"name": "%s", "secs": 900.5}}\n' "$gate" > "$T/log/gates-timing.jsonl"
    # shellcheck disable=SC2086
    case_check "(ч) пул не мерил — берётся замер ворот («$gate»)" 0 "$(length_of $command)"
    rm -f "$T/log/gates-timing.jsonl"
}

new_owner() { sleep 900 >/dev/null 2>&1 & OWNER=$!; PIDS+=("$OWNER"); }
end_owner() { kill -KILL "$OWNER"; wait "$OWNER" 2>/dev/null; }
# Запускающая оболочка сразу выходит: родителя у прогона нет, как у setsid nohup помощника.
detached() {  # $1 = каталог, $2 = секунд, дальше — ключи обёртки; ставит RUN и ждёт, пока прогон взял место
    local dir="$1" secs="$2" _; shift 2
    rm -f "$T/run.pid"
    (cd "$dir" && CLAUDE_PID=$OWNER HEAVY_SLOTS=1 setsid nohup bash -c 'echo $$ > "$1"; shift; exec bash "$@"' _ \
        "$T/run.pid" "$SLOT_COPY" "$@" -- sleep "$secs" </dev/null >/dev/null 2>&1 &)
    until [ -s "$T/run.pid" ]; do sleep 0.1; done
    RUN=$(cat "$T/run.pid"); PIDS+=("$RUN")
    for _ in $(seq 1 300); do grep -q "^$RUN " "$T/log/heavy-slots/1.who" 2>/dev/null && return; sleep 0.1; done
    echo "  ПЛОХО стенд: прогон не взял место" >&2
}
gone() {  # ждёт до 30 с, пока pid $1 кончится
    local _
    for _ in $(seq 1 150); do kill -0 "$1" 2>/dev/null || { echo снят; return; }; sleep 0.2; done
    echo жив
}
stays() { sleep 5; kill -0 "$1" 2>/dev/null && echo жив || echo снят; }
drop_run() { kill -TERM "$RUN" 2>/dev/null; gone "$RUN" >/dev/null; }

owner_gone_cases() {
    echo "(ш) хозяина нет — место возвращается"
    # БОЛЬНОЙ СЛУЧАЙ: прогон помощника закончившейся сессии держал место три часа.
    local tree="$T/repo/worktrees/agent-gone" waiter nap="900.$$"  # дольше всех ожиданий случая: сам прогон кончиться не успеет
    mkdir -p "$tree" "$T/repo/worktrees/agent-removed"
    rm -f "$EVENTS"
    slot_copy watch "s/^OWNER_CHECK_S=.*/OWNER_CHECK_S=1/"

    new_owner; detached "$tree" "$nap"
    case_check "(ш) фоновый прогон (setsid nohup, родителя нет) при живом хозяине идёт" "жив" "$(stays "$RUN")"
    (cd "$tree" && CLAUDE_PID=$OWNER HEAVY_SLOTS=1 exec setsid bash "$SLOT_COPY" -- true) </dev/null >/dev/null 2>&1 &
    waiter=$!; PIDS+=("$waiter"); wait_tickets 1
    end_owner
    case_check "(ш) БОЛЬНОЙ СЛУЧАЙ: сессия хозяина кончилась — прогон снят, его команды нет, место свободно" "снят 0 0" \
        "$(gone "$RUN") $(pgrep -fxc "sleep $nap") $(flock -w 5 "$T/log/heavy-slots/1.lock" true; echo $?)"
    gone "$waiter" >/dev/null
    case_check "(ш) его заявки в очереди нет" 0 "$(live_tickets)"
    case_check "(ш) причина в журнале" 1 \
        "$(grep '"heavy.slot-orphan"' "$EVENTS" 2>/dev/null | grep "sleep $nap" | grep -c 'сессия кончилась')"
    drop_run

    # Двойник cat не читает сессию, пока лежит метка: так выглядит нехватка процессов на занятой машине.
    mkdir -p "$T/failing-cat"
    printf '#!/bin/sh\n[ -e "%s/unreadable" ] && case "$1" in /proc/[0-9]*/stat) exit 1 ;; esac\nexec %s "$@"\n' \
        "$T" "$(command -v cat)" > "$T/failing-cat/cat"
    chmod +x "$T/failing-cat/cat"
    new_owner; PATH="$T/failing-cat:$PATH" detached "$tree" "$nap"
    touch "$T/unreadable"
    case_check "(ш) сессия жива, но не прочиталась — прогон идёт" "жив" "$(stays "$RUN")"
    rm -f "$T/unreadable"
    drop_run

    new_owner; detached "$T/repo/worktrees/agent-removed" "$nap"
    rmdir "$T/repo/worktrees/agent-removed"
    case_check "(ш) дерево помощника убрано — снят" "снят" "$(gone "$RUN")"
    drop_run
    detached "$T/repo" "$nap"
    end_owner
    case_check "(ш) прогон основного дерева переживает смену сессии" "жив" "$(stays "$RUN")"
    drop_run
    new_owner; detached "$tree" "$nap" --не-дольше 300
    end_owner
    case_check "(ш) коммит (--не-дольше) не снимается" "жив" "$(stays "$RUN")"
    drop_run
    rm -f "$EVENTS"
}

mark_release() { bash -c 'source "$1"; release_mark_take "$2"' _ "$RELEASE_LIB" "$1"; }
mark_local() { bash -c 'source "$1"; release_local release_mark_take "$2"' _ "$RELEASE_LIB" "$1"; }
holder_of() { cut -d' ' -f3- "$T/log/heavy-slots/$1.who" 2>/dev/null; }
alive_for() { sleep 900 >/dev/null 2>&1 & PIDS+=("$!"); printf -v "$1" '%s' "$!"; }  # $1 = имя переменной для pid
end_pid() { kill -KILL "$1" 2>/dev/null; wait "$1" 2>/dev/null; }
start_probe() {  # доводы — команда; ставит PROBE
    setsid bash "$SLOT" -- "$@" </dev/null >/dev/null 2>"$T/probe.err" &
    PROBE=$!
    PIDS+=("$PROBE")
}
wait_held() {  # ждёт, пока место возьмёт pid $1
    local _
    for _ in $(seq 1 100); do grep -q "^$1 " "$T"/log/heavy-slots/[12].who 2>/dev/null && return; sleep 0.2; done
    echo "  ПЛОХО стенд: $1 не взял место" >&2
}

release_idle_cases() {
    echo "(щ) выпуск идёт: места закрыты, только пока у него местная работа"
    # БОЛЬНОЙ СЛУЧАЙ: ворота выпуска шли на втором сервере, два места стояли пустыми, 13 проб ждали до часа.
    local release work first second _
    unset HEAVY_SLOTS HEAVY_SLOT_RELEASE_SHARE
    printf 'HEAVY_SLOTS=2\nHEAVY_SLOT_RELEASE_SHARE=2\n' > "$HARNESS_CONF"
    alive_for release
    mark_release "$release"
    timeout 20 bash "$SLOT" -- true 2>/dev/null
    case_check "(щ) БОЛЬНОЙ СЛУЧАЙ: выпуск идёт, местной работы нет — проба идёт сразу" 0 "$?"

    start_probe sleep 900; first=$PROBE; wait_held "$first"
    start_probe sleep 900; second=$PROBE; wait_held "$second"
    start_probe true; wait_tickets 1
    HARNESS_RELEASE_PID="$release" timeout 20 bash "$SLOT" -- echo заявка-выпуска >/dev/null 2>&1
    case_check "(щ) БОЛЬНОЙ СЛУЧАЙ: выпуск пришёл, все места заняты пробами — идёт сразу, на своё место" \
        "0 echo заявка-выпуска " "$? $(holder_of r1)"
    sleep 3
    case_check "(щ) проба места выпуска не берёт — ждёт" 1 "$(live_tickets)"
    kill -KILL -- "-$first" "-$second" 2>/dev/null
    wait_tickets 0

    alive_for work
    mark_local "$work"
    start_probe true; wait_tickets 1
    sleep 4
    case_check "(щ) местная работа выпуска идёт — проба ждёт и говорит почему" "1 1" \
        "$(live_tickets) $(grep -c 'идёт выпуск' "$T/probe.err")"
    end_pid "$work"
    case_check "(щ) местная работа кончилась, выпуск ещё идёт — ждущая проба пошла" снят "$(gone "$PROBE")"
    end_pid "$PROBE"

    # Стенд поезда и наборы двери выката разом: у каждой работы своё слово.
    local other
    alive_for other; mark_local "$other"
    alive_for work; mark_local "$work"
    start_probe true; wait_tickets 1
    end_pid "$work"
    sleep 4
    case_check "(щ) две местные работы: кончилась одна — вторая места держит" 1 "$(live_tickets)"
    end_pid "$other"
    case_check "(щ) кончились обе — ждущая проба пошла" снят "$(gone "$PROBE")"
    end_pid "$PROBE"

    alive_for work
    mark_local "$work"
    case_check "(щ) слова кончившихся работ убраны" 1 "$(ls "$HARNESS_RELEASE_MARK".local* | wc -l)"
    start_probe true; wait_tickets 1
    sleep 2
    printf 'HEAVY_SLOTS=2\nHEAVY_SLOT_RELEASE_SHARE=1\n' > "$HARNESS_CONF"
    case_check "(щ) долю убавили в harness.conf — ждущая проба её перечитала и пошла" снят "$(gone "$PROBE")"
    end_pid "$PROBE"
    end_pid "$work"

    # Памяти хватает на одну: выпуск ждёт одну идущую пробу и проходит раньше пришедшей до него.
    memory 1000
    start_probe sleep 900; first=$PROBE; wait_held "$first"
    start_probe bash -c 'echo проба >> "$1"' _ "$T/release-order"; wait_tickets 1
    HARNESS_RELEASE_PID="$release" start_probe bash -c 'echo выпуск >> "$1"; sleep 1' _ "$T/release-order"
    wait_tickets 2
    sleep 3
    case_check "(щ) памяти нет — ждут и проба, и выпуск" 2 "$(live_tickets)"
    kill -KILL -- "-$first" 2>/dev/null
    for _ in $(seq 1 100); do [ "$(cat "$T/release-order" 2>/dev/null | wc -l)" -ge 2 ] && break; sleep 0.2; done
    case_check "(щ) память освободилась — выпуск раньше пробы, пришедшей до него" "выпуск проба" \
        "$(paste -sd' ' "$T/release-order" 2>/dev/null)"
    memory 64000
    end_pid "$release"
    # Пережил свой выпуск: место выпуска нужно следующему, а общие заняты.
    HEAVY_SLOTS=1 start_probe sleep 900; first=$PROBE; wait_held "$first"
    HEAVY_SLOTS=1 HARNESS_RELEASE_PID="$release" timeout 5 bash "$SLOT" -- true 2>/dev/null
    case_check "(щ) выпуска нет, а потомок жив — места выпуска не берёт, ждёт как все (timeout 124)" 124 "$?"
    kill -KILL -- "-$first" 2>/dev/null
    rm -f "$HARNESS_RELEASE_MARK" "$HARNESS_RELEASE_MARK".local*
    printf 'HEAVY_SLOTS=2\n' > "$HARNESS_CONF"

    # Поезд сам говорит, что стенд типовой копии (6г) идёт здесь: слово живо, пока жив стенд.
    case_check "(щ) 6г поезда — местная работа, пока идёт" "идёт кончилась" "$(TMPDIR="$T" bash -c '
        . "$1"; . "$2/lib/publish_typical.sh"; CLEANUP_DIRS=(); seen=$3
        say() { :; }; train_stage() { :; }; typical_red_stops_gates() { :; }
        lock_typical_copy() { release_local release_mark_owner >/dev/null && echo идёт > "$seen"; }
        typical_background_start сборка; sleep 3  # без wait: поезд забирает итог стенда только после ворот
        cat "$seen"; release_local release_mark_owner >/dev/null || echo кончилась' _ "$RELEASE_LIB" "$HERE" "$T/typical" 2>/dev/null | paste -sd' ')"
}

if [ "${1:-}" = --только-выпуск ]; then
    export HEAVY_SLOT_MEMINFO="$T/meminfo"
    memory 64000
    release_idle_cases
    finish
fi

if [ "${1:-}" = --только-короткие ]; then
    export HEAVY_SLOT_MEMINFO="$T/meminfo"
    memory 64000
    short_first_cases
    owner_gone_cases
    finish
fi

echo "(ц) место даётся, если хватает и памяти"
# БОЛЬНОЙ СЛУЧАЙ: четыре прогона по 2,5 ГБ на машине с 8 ГБ — рабочие службы перезапускаются.
# Объём подставляет проба: память машины на итог не влияет.
export HEAVY_SLOT_MEMINFO="$T/meminfo"
together() {  # $1 = заявок, $2 = мест, $3 = сколько должно идти разом; ещё одна заявка — на место очереди
    # Команды стоят до отмашки, а не по секундам: на занятой машине заявка идёт к месту десятки секунд.
    # Отмашка — когда нужные пошли, а лишняя (если она есть) получила отказ по памяти.
    local n key pids=() total=$(( $1 + 1 ))
    rm -f "$T/mem-trace" "$T/mem.err" "$T/go"
    for n in $(seq 0 "$1"); do
        key=(); [ "$n" != 0 ] || key=(--место-очереди)
        HEAVY_SLOTS="$2" timeout 400 bash "$SLOT" ${key[@]+"${key[@]}"} -- bash -c \
            'printf "s %s\n" "$(date +%s.%N)" >> "$1"; until [ -e "$2" ]; do sleep 0.2; done; sleep 2; printf "e %s\n" "$(date +%s.%N)" >> "$1"' \
            _ "$T/mem-trace" "$T/go" 2>>"$T/mem.err" &
        pids+=("$!")
    done
    for _ in $(seq 1 600); do
        [ "$(grep -c '^s' "$T/mem-trace" 2>/dev/null)" -ge "$3" ] 2>/dev/null \
            && { [ "$3" = "$total" ] || grep -q 'мало памяти' "$T/mem.err"; } && break
        sleep 0.2
    done
    touch "$T/go"
    wait "${pids[@]}"
    echo "$(peak_of "$T/mem-trace") из $(grep -c '^e' "$T/mem-trace")"
}
export HEAVY_SLOT_MEM_MB=2500
memory 3000
case_check "(ц) БОЛЬНОЙ СЛУЧАЙ: три заявки по 2500 МБ при 3000 доступных — по одной, прошли все" "1 из 3" "$(together 2 2 1)"
case_check "(ц) ждущая называет причину — память и числа" 1 "$(grep -c 'памяти.*3000 МБ.*2500' "$T/mem.err" | sed 's/^[1-9][0-9]*$/1/')"
memory 5500
case_check "(ц) при 5500 доступных те же заявки идут по две" "2 из 3" "$(together 2 2 2)"
memory 17000
case_check "(ц) машина с запасом (17000 МБ, 4 места и место очереди) — все пять разом" "5 из 5" "$(together 4 4 5)"
memory 500
HEAVY_SLOTS=2 timeout 120 bash "$SLOT" -- true 2>/dev/null
case_check "(ц) памяти меньше заявки, мест никто не держит — заявка идёт" 0 "$?"
rm -f "$HEAVY_SLOT_MEMINFO"
case_check "(ц) память не читается — судят только места" "3 из 3" "$(together 2 2 3)"
memory 3000
case_check "(ц) HEAVY_SLOT_MEM_MB=0 — судят только места" "3 из 3" "$(HEAVY_SLOT_MEM_MB=0 together 2 2 3)"

wait_who() {  # ждёт до 2 мин, пока pid $1 возьмёт место; какое — всё равно: замок бывает ещё за прошлой командой
    local _
    for _ in $(seq 1 600); do grep -q "^$1 " "$T"/log/heavy-slots/*.who 2>/dev/null && return; sleep 0.2; done
    echo "  ПЛОХО стенд: pid $1 места не взял" >&2
}
rm -f "$EVENTS" "$T/eaten"
HEAVY_SLOTS=2 setsid bash "$SLOT" -- python3 -c '
import sys, time
eaten = bytearray(b"x") * (300 << 20)
open(sys.argv[1], "w").close()
time.sleep(900)' "$T/eaten" </dev/null >/dev/null 2>&1 &
EATER=$!
PIDS+=("$EATER")
wait_who "$EATER"
for _ in $(seq 1 600); do [ -e "$T/eaten" ] && break; sleep 0.2; done
memory 250
HEAVY_SLOTS=2 HEAVY_SLOT_MEM_MB=200 timeout 120 bash "$SLOT" -- true 2>/dev/null
case_check "(ц) держатель своё уже занял (300 МБ из 200) — второй раз не вычитается" 0 "$?"
memory 3000
s0=$(date +%s)
HEAVY_SLOTS=2 HEAVY_SLOT_MEM_WAIT_S=3 HEAVY_SLOT_WAIT_EVENT_S=1 timeout 120 bash "$SLOT" -- true 2>"$T/mem.err"
case_check "(ц) памяти нет дольше предела 3 с — заявка идёт, код 0" 0 "$?"
case_check "(ц) и не раньше предела" 1 "$(( $(date +%s) - s0 >= 3 ))"
case_check "(ц) событие heavy.slot-memory: предел, доступно, нужно" 1 \
    "$(grep '"heavy.slot-memory"' "$EVENTS" 2>/dev/null | grep '"секунд": "3"' | grep '"доступно_мб": "3000"' | grep -c '"нужно_мб": "2500"')"
case_check "(ц) heavy.slot-wait называет причину" 1 "$(grep '"heavy.slot-wait"' "$EVENTS" 2>/dev/null | grep -c '"причина": "память"')"
kill -KILL -- "-$EATER" 2>/dev/null
kill -KILL "$EATER" 2>/dev/null
wait "$EATER" 2>/dev/null
rm -f "$EVENTS"
unset HEAVY_SLOT_MEM_MB
memory 64000  # прочие случаи судят места, а не память
[ "${1:-}" != --только-память ] || finish

echo "(а) HEAVY_SLOTS=2, пять команд по 3 с"
start=$(date +%s.%N)
for n in 1 2 3 4 5; do
    slot bash -c 'printf "s %s\n" "$(date +%s.%N)" >> "$1"; sleep 3; printf "e %s\n" "$(date +%s.%N)" >> "$1"' _ "$T/trace" &
done
wait
wall=$(python3 -c 'import sys; print(float(sys.argv[2]) - float(sys.argv[1]))' "$start" "$(date +%s.%N)")
peak=$(peak_of "$T/trace")
case_check "(а) одновременно не больше 2 и места оба в деле" 2 "$peak"
case_check "(а) пять команд по 3 с в 2 места — не быстрее 9 с" 1 "$(python3 -c 'import sys; print(int(float(sys.argv[1]) >= 9))' "$wall")"
case_check "(а) строк хода 10 (все пять прошли)" 10 "$(wc -l < "$T/trace")"

echo "(б) вложенный вызов внутри места не ждёт"
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" -- bash "$SLOT" -- true
case_check "(б) место 1, вложенный heavy-slot — код 0, без взаимной блокировки" 0 "$?"

echo "(в) в срезе — без места"
hold_one 30
HEAVY_SLOTS=1 timeout 3 bash "$SLOT" -- true 2>/dev/null
case_check "(в) контроль: место занято — вне среза ждёт (timeout 124)" 124 "$?"
HEAVY_SLOTS=1 HARNESS_IN_CHECKS_SLICE=1 timeout 20 bash "$SLOT" -- true
case_check "(в) HARNESS_IN_CHECKS_SLICE=1 — команда идёт сразу" 0 "$?"
echo '0::/harness.slice/harness-checks.slice/harness-nightly-gates.service' > "$T/cgroup"
HEAVY_SLOTS=1 HARNESS_CHECKS_SLICE_CGROUP_FILE="$T/cgroup" timeout 20 bash "$SLOT" -- true
case_check "(в) юнит в cgroup среза без метки (ночные ворота) — идёт сразу" 0 "$?"

echo "(г) убитый держатель освобождает место"
kill -KILL "$HOLDER" 2>/dev/null
sleep 0.3
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" -- true 2>/dev/null
case_check "(г) KILL обёртки — место свободно, хотя её команда (sleep) жива" 0 "$?"
kill -KILL -- "-$HOLDER" 2>/dev/null

echo "(д) ожидание дольше 5 с — событие heavy.slot-wait"
rm -f "$EVENTS"
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" -- true
case_check "(д) свободное место — событий нет" 0 "$(cat "$EVENTS" 2>/dev/null | grep -c heavy.slot-wait)"
hold_one 9
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" -- echo метка-ожидания >/dev/null 2>&1
case_check "(д) ждавший получил место после держателя" 0 "$?"
verdict=$(python3 - "$EVENTS" <<'PY'
import json, sys
try:
    rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
except OSError:
    rows = []
rows = [r for r in rows if r.get("event") == "heavy.slot-wait"]
if len(rows) != 1:
    print(f"событий {len(rows)}")
    sys.exit()
r, d = rows[0], rows[0].get("data") or {}
bad = []
if not (5 <= int(d.get("секунд", 0)) <= 12):
    bad.append(f"секунд={d.get('секунд')}")
if "метка-ожидания" not in str(d.get("команда", "")):
    bad.append(f"команда={d.get('команда')!r}")
if r.get("task") != "hr.proba-heavy-slot":
    bad.append(f"task={r.get('task')}")
print("; ".join(bad) or "ок")
PY
)
case_check "(д) одно событие: секунды 5–12, команда, задача" ок "$verdict"

echo "(е) --не-дольше: держатель лока не ждёт место бесконечно"
rm -f "$EVENTS"
hold_one 90
s0=$(date +%s)
HEAVY_SLOTS=1 timeout 30 bash "$SLOT" --не-дольше 2 -- true 2>/dev/null
case_check "(е) место занято, предел 2 с — команда идёт без места, код 0" 0 "$?"
case_check "(е) и не раньше предела, не позже 12 с" 1 "$(( $(date +%s) - s0 >= 2 && $(date +%s) - s0 <= 12 ))"
case_check "(е) событие heavy.slot-overflow" 1 "$(grep -c '"heavy.slot-overflow"' "$EVENTS" 2>/dev/null)"

echo "(з) код команды и сигнал вызывающего доходят до команды"
# Место 1 держит (е): второе место свободно.
HEAVY_SLOTS=2 timeout 20 bash "$SLOT" -- bash -c 'exit 7' 2>/dev/null
case_check "(з) код команды 7 — код обёртки 7" 7 "$?"
# Срок сна свой у каждого прогона пробы: параллельный прогон не подменит ответ pgrep.
# TERM — одному pid обёртки (так гасит её вызывающий), не группе: timeout гасил бы группу
# целиком и пересылку не проверял.
NAP="31.$$"
HEAVY_SLOTS=2 bash "$SLOT" -- sleep "$NAP" 2>/dev/null &
wrapper=$!
sleep 0.5
kill -TERM "$wrapper"
wait "$wrapper" 2>/dev/null
sleep 0.3
case_check "(з) TERM обёртке — её команда (sleep) тоже кончилась" 0 "$(pgrep -fxc "sleep $NAP")"
pkill -fx "sleep $NAP" 2>/dev/null

echo "(ж) вызывающие идут через пул: при занятом месте ждут"
# Место занято держателем (hold_one выше): вызывающий обязан встать в ожидание.
caller_waits() {  # $1 = имя, дальше — команда
    local name="$1" out="$T/caller.out"; shift
    : > "$out"
    HEAVY_SLOTS=1 setsid "$@" </dev/null >"$out" 2>&1 &
    local pid=$!
    PIDS+=("$pid")
    local _
    for _ in $(seq 1 100); do grep -q 'жду своей очереди' "$out" && break; sleep 0.2; done
    kill -KILL -- "-$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
    case_check "(ж) $name ждёт место (вывод: $(head -c 120 "$out" | tr '\n' ' '))" 1 "$(grep -c 'жду своей очереди' "$out")"
}
caller_waits "gates.sh --selftest" bash "$GATES" --selftest
caller_waits "pre-commit-gate.sh --selftest-devmap" bash "$PRECOMMIT" --selftest-devmap
out=$(HEAVY_SLOTS=1 HEAVY_SLOT_COMMIT_WAIT_S=1 timeout 60 bash "$PRECOMMIT" --selftest-devmap 2>&1)
case_check "(ж) pre-commit под замком коммита ждёт не дольше HEAVY_SLOT_COMMIT_WAIT_S" 1 "$(grep -c 'иду без места' <<< "$out")"

verdict=$(python3 - "$ACCEPTANCE" "$SLOT" <<'PY'
import contextlib, importlib.util, os, sys, types
acc_path, slot = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.join(os.path.dirname(acc_path), "lib"))
spec = importlib.util.spec_from_file_location("acceptance_under_probe", acc_path)
acc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acc)
seen = []
stub = types.SimpleNamespace(
    settings=lambda root: {"окно_сбора_сек": 0, "задач": 1, "ждать_итога_мин": 1},
    request=lambda ids, command, *a, **k: (seen.append(command), (0, []))[1])
sys.modules["batch_queue"] = stub
with contextlib.redirect_stdout(sys.stderr):
    os.environ.pop("HEAVY_SLOT_HELD", None)
    acc._queued_mutations(["x"])
    os.environ["HEAVY_SLOT_HELD"] = "1"
    acc._queued_mutations(["x"])
free, held = seen
bad = []
if not (os.path.basename(free[1]) == "heavy-slot.sh" and free[2] == "--"):
    bad.append(f"без места заход не через heavy-slot: {free[:3]}")
if any(os.path.basename(a) == "heavy-slot.sh" for a in held):
    bad.append("место заявителя уже взято, а заход берёт второе")
print("; ".join(bad) or "ок")
PY
)
case_check "(ж) acceptance --мутации-задачи: заход через место; место заявителя — второе не берёт" ок "$verdict"

echo "(и) идёт выпуск: новым заявкам места нет, потомкам выпуска — есть"
# Выпуск стенда — живой процесс не из нашего рода; метку ставит библиотека от его имени.
sleep 60 >/dev/null 2>&1 &
REL=$!
PIDS+=("$REL")
bash -c 'source "$1"; release_mark_take "$2"' _ "$RELEASE_LIB" "$REL"
mark_local "$REL"  # у выпуска местная работа: доля держится
case_check "(и) метка выпуска: pid выпуска в первом поле" "$REL" "$(cut -d' ' -f1 "$HARNESS_RELEASE_MARK" 2>/dev/null)"
HEAVY_SLOTS=2 timeout 8 bash "$SLOT" -- true 2>"$T/rel.err"
case_check "(и) БОЛЬНОЙ СЛУЧАЙ: выпуск идёт, места свободны — новая заявка ждёт (timeout 124)" 124 "$?"
case_check "(и) ждущая заявка говорит, что ждёт выпуск" 1 "$(grep -c 'идёт выпуск' "$T/rel.err")"
HEAVY_SLOTS=2 HARNESS_RELEASE_PID="$REL" timeout 20 bash "$SLOT" -- true
case_check "(и) потомок выпуска (HARNESS_RELEASE_PID) берёт место сразу" 0 "$?"
HEAVY_SLOTS=2 HARNESS_RELEASE_PID=1 timeout 3 bash "$SLOT" -- true 2>/dev/null
case_check "(и) чужой HARNESS_RELEASE_PID — ждёт, как все" 124 "$?"
HEAVY_SLOTS=2 HEAVY_SLOT_KEEP_CPU=1 timeout 3 bash "$SLOT" -- true 2>/dev/null
case_check "(и) HEAVY_SLOT_KEEP_CPU места выпуска не даёт — ждёт, как все" 124 "$?"
HEAVY_SLOTS=2 HEAVY_SLOT_HELD=1 timeout 20 bash "$SLOT" -- true
case_check "(и) идущий (место уже взято, HEAVY_SLOT_HELD) дослуживает" 0 "$?"
rm -f "$EVENTS"
HEAVY_SLOTS=2 timeout 15 bash "$SLOT" --не-дольше 2 -- true 2>/dev/null
case_check "(и) --не-дольше при выпуске уходит по сроку, код 0" 0 "$?"
case_check "(и) и событие heavy.slot-overflow" 1 "$(grep -c '"heavy.slot-overflow"' "$EVENTS" 2>/dev/null)"
# Чужой pid в той же метке: снять её может только сам выпуск.
bash -c 'source "$1"; release_mark_drop' _ "$RELEASE_LIB"
case_check "(и) снятие не своим процессом — метка цела" 1 "$([ -s "$HARNESS_RELEASE_MARK" ] && echo 1 || echo 0)"
# Тот же pid, другое время старта: pid выпуска занят новым процессом — выпуска нет.
printf '%s 1\n' "$REL" | tee "$HARNESS_RELEASE_MARK" > "$HARNESS_RELEASE_MARK.local-$REL"
HEAVY_SLOTS=2 timeout 20 bash "$SLOT" -- true
case_check "(и) pid метки занят другим процессом (время старта не то) — выпуска нет" 0 "$?"
bash -c 'source "$1"; release_mark_take "$2"' _ "$RELEASE_LIB" "$REL"
kill -KILL "$REL" 2>/dev/null; wait "$REL" 2>/dev/null
HEAVY_SLOTS=2 timeout 20 bash "$SLOT" -- true
case_check "(и) выпуск умер, метка осталась — место выдаётся" 0 "$?"
out=$(bash -c 'source "$1"; release_mark_take; [ "$HARNESS_RELEASE_PID" = "$$" ] && echo pid; release_mark_drop; [ -e "$HARNESS_RELEASE_MARK" ] || echo снята' _ "$RELEASE_LIB" | paste -sd' ')
case_check "(и) взявший метку: HARNESS_RELEASE_PID = его pid; своё снятие убирает метку" "pid снята" "$out"
HEAVY_SLOTS=2 timeout 20 bash "$SLOT" -- true 2>"$T/rel.err"
case_check "(и) метки нет — место выдаётся молча (код:stderr)" "0:" "$?:$(head -c 120 "$T/rel.err")"
# Выпуск ставит метку после замка очереди, но до ворот, и снимает её в общем обработчике
# выхода. Метка раньше замка стояла бы с очередью взаимно: слиятель, держа замок, ждёт место
# пула, а метка мест не даёт. У поезда ворота в train_board, у обычного хода — после заметок.
# Функции выпуска лежат частями в lib/publish_*.sh: судится текст вместе с ними.
verdict=$(python3 - <(demon_text "$PUBLISH") <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
bad = []
def body(name):
    found = re.search(r"\n" + name + r"\(\) \{[^\n]*\n(.*?)\n\}", text, re.S)
    return found.group(1) if found else ""
if not re.search(r"^    release_mark_take\b", body("take_release_mark"), re.M):
    bad.append("take_release_mark метку не берёт")
# Поезд судится по путям: ветка if/else train_board — свой путь от входа до ворот. На каждом
# метка до ворот; замок очереди, если путь его берёт, — до метки; хоть один путь замок берёт.
# «train_timed <стадия> <команда>» — замер стадии хода (train.stage): судится команда, а не обёртка.
def head(line):
    parts = line.split()
    return parts[2] if parts[0] == "train_timed" and len(parts) > 2 else parts[0]
words = [head(l) for l in body("train_board").splitlines() if l.strip() and not l.lstrip().startswith("#")]
paths = [words]
if "if" in words and "fi" in words:
    i, j = words.index("if"), words.index("fi")
    paths = [words[:i] + part.split() + words[j + 1:] for part in " ".join(words[i + 1:j]).split(" else ")]
def path_ok(p):
    if "take_release_mark" not in p or "train_gates" not in p:
        return False
    mark = p.index("take_release_mark")
    lock = p.index("take_merge_queue_lock") if "take_merge_queue_lock" in p else -1
    return lock < mark < p.index("train_gates")
if not all(map(path_ok, paths)) or not any("take_merge_queue_lock" in p for p in paths):
    bad.append("поезд: метка не между замком очереди и воротами")
queue = text.find('\n    take_merge_queue_lock "${LOG_DIR')
mark = re.search(r"\n[^\s#][^\n]*\btake_release_mark\n", text)
found_notes = re.search(r"\n(?:train_timed \S+ )?build_in_scratch --заметки", text)
notes = found_notes.start() if found_notes else -1
if queue < 0 or not mark or notes < 0 or not queue < mark.start() < notes:
    bad.append("метка не берётся после замка очереди до заметок и ворот")
cleanup = body("cleanup_on_exit")
if "release_mark_drop" not in cleanup:
    bad.append("cleanup_on_exit метку не снимает")
if not re.search(r'\n(source|\.) [^\n]*/lib/release_mark\.sh"\n', text):
    bad.append("библиотека метки не подключена")
print("; ".join(bad) or "ок")
PY
)
case_check "(и) publish.sh: метка после замка очереди до ворот, снятие в cleanup_on_exit" ок "$verdict"

echo "(к) --место-очереди: своё место ворот очереди сверх HEAVY_SLOTS"
# БОЛЬНОЙ СЛУЧАЙ 21.11.2026: ворота очереди слияния ждали место пула, держа общий замок
# очереди, — за ними стояли все подачи (40 ожиданий за 6 суток, 5,0 ч, до 7020 с). Очередь
# одна, поэтому место у неё одно, своё (mq.lock); второй её вызов ждёт, как все.
# Место 1 ещё держит держатель (е): его 30 с истекают посреди (к) на медленном прогоне,
# и освобождённое место берёт контрольная заявка, а не наш держатель. Поэтому держатель
# (е) гасится, и наш берёт место 1 сам, с полным сроком.
kill -KILL -- "-$HOLDER" 2>/dev/null
wait "$HOLDER" 2>/dev/null
for i in $(seq 1 40); do
    flock -n "$T/log/heavy-slots/1.lock" true 2>/dev/null && break
    sleep 0.1
done
hold_one 90
HEAVY_SLOTS=1 timeout 3 bash "$SLOT" -- true 2>/dev/null
case_check "(к) контроль: все места заняты — обычная заявка ждёт (timeout 124)" 124 "$?"
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" --место-очереди -- true 2>/dev/null
case_check "(к) все места заняты — заявка с --место-очереди идёт сразу, код 0" 0 "$?"
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" --не-дольше 60 --место-очереди -- bash -c 'exit 5' 2>/dev/null
case_check "(к) вместе с --не-дольше (так зовёт очередь) — сразу, код команды 5" 5 "$?"
HEAVY_SLOTS=1 setsid bash "$SLOT" --место-очереди -- sleep 30 </dev/null >/dev/null 2>&1 &
QHOLDER=$!
PIDS+=("$QHOLDER")
held=0
for i in $(seq 1 40); do
    [ -e "$T/log/heavy-slots/mq.lock" ] && ! flock -n "$T/log/heavy-slots/mq.lock" true 2>/dev/null && { held=1; break; }
    sleep 0.1
done
case_check "(к) держатель места очереди взял замок mq.lock" 1 "$held"
HEAVY_SLOTS=1 timeout 3 bash "$SLOT" --место-очереди -- true 2>/dev/null
case_check "(к) место очереди занято, обычные тоже — второй вызов с флагом ждёт (timeout 124)" 124 "$?"
kill -KILL -- "-$QHOLDER" 2>/dev/null
kill -KILL -- "-$HOLDER" 2>/dev/null
sleep 0.3

echo "(л) метка выпуска не закрывает место очереди"
# БОЛЬНОЙ СЛУЧАЙ 05–06.12: take_slot отказывал при метке выпуска ДО перебора мест — и месту
# очереди тоже. Очередь ждала место весь ход поезда, держа свой замок; за ней стояли все
# подачи (≈4,2 ч за 48 ч). Судим код при timeout 10 и отсутствие ожидания, а не время (В-4).
# Свои условия: держатели (к) погашены, метки (и) нет, замки мест свободны.
rm -f "$HARNESS_RELEASE_MARK"
for i in $(seq 1 40); do
    flock -n "$T/log/heavy-slots/mq.lock" true 2>/dev/null && flock -n "$T/log/heavy-slots/1.lock" true 2>/dev/null && break
    sleep 0.1
done
sleep 60 >/dev/null 2>&1 &
REL2=$!
PIDS+=("$REL2")
bash -c 'source "$1"; release_mark_take "$2"' _ "$RELEASE_LIB" "$REL2"
mark_local "$REL2"  # у выпуска местная работа: доля держится
case_check "(л) стенд: метка выпуска — pid своего выпуска" "$REL2" "$(cut -d' ' -f1 "$HARNESS_RELEASE_MARK" 2>/dev/null)"
rm -f "$EVENTS"
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" --место-очереди -- true 2>"$T/l.err"
rc=$?
case_check "(л) метка стоит, mq свободен — --место-очереди идёт: код 0, «идёт выпуск» нет, heavy.slot-wait нет" \
    "0:0:0" "$rc:$(grep -c 'идёт выпуск' "$T/l.err"):$(cat "$EVENTS" 2>/dev/null | grep -c '"heavy.slot-wait"')"
rm -f "$EVENTS"
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" --место-очереди -- sleep 1 2>/dev/null
rc=$?
verdict=$(python3 - "$EVENTS" "$REL2" <<'PY'
import json, sys
try:
    rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
except OSError:
    rows = []
take = [r.get("data") or {} for r in rows if r.get("event") == "heavy.slot-take"]
free = [r.get("data") or {} for r in rows if r.get("event") == "heavy.slot-free"]
bad = []
if [(d.get("место"), str(d.get("выпуск"))) for d in take] != [("mq", sys.argv[2])]:
    bad.append(f"heavy.slot-take {take}")
if len(free) != 1 or not str(free[0].get("секунд", "")).isdigit():
    bad.append(f"heavy.slot-free {free}")
print("; ".join(bad) or "ок")
PY
)
case_check "(л) под меткой взятие mq — событие heavy.slot-take (место=mq, выпуск=pid), после конца — heavy.slot-free с секундами" \
    "0:ок" "$rc:$verdict"
# Держатель mq — голый flock, не обёртка: под меткой обёртка до кода место бы не взяла.
setsid flock "$T/log/heavy-slots/mq.lock" sleep 30 </dev/null >/dev/null 2>&1 &
QHOLDER2=$!
PIDS+=("$QHOLDER2")
held=0
for i in $(seq 1 40); do
    ! flock -n "$T/log/heavy-slots/mq.lock" true 2>/dev/null && { held=1; break; }
    sleep 0.1
done
case_check "(л) стенд: mq.lock держит другой держатель" 1 "$held"
HEAVY_SLOTS=1 timeout 8 bash "$SLOT" --место-очереди -- true 2>"$T/l.err"
rc=$?
case_check "(л) метка стоит, mq занят — заявка с --место-очереди в общий пул не проходит: ждёт (124) и говорит «идёт выпуск»" \
    "124:1" "$rc:$(grep -c 'идёт выпуск' "$T/l.err")"
kill -KILL -- "-$QHOLDER2" 2>/dev/null
HEAVY_SLOTS=1 timeout 8 bash "$SLOT" -- true 2>"$T/l.err"
rc=$?
case_check "(л) контроль: без флага под меткой — ждёт (124), «идёт выпуск»" "124:1" "$rc:$(grep -c 'идёт выпуск' "$T/l.err")"
rm -f "$EVENTS"
rm -f "$HARNESS_RELEASE_MARK"
HEAVY_SLOTS=1 timeout 20 bash "$SLOT" --место-очереди -- true 2>/dev/null
rc=$?
case_check "(л) без метки взятие mq — пара take (выпуск пуст) и free" "0:1:1:1" \
    "$rc:$(grep -c '"heavy.slot-take"' "$EVENTS" 2>/dev/null):$(grep -c '"heavy.slot-free"' "$EVENTS" 2>/dev/null):$(grep '"heavy.slot-take"' "$EVENTS" 2>/dev/null | grep -c '"выпуск": *""')"
kill -KILL "$REL2" 2>/dev/null

echo "(м) предел времени под местом: зависший прогон убит вместе с потомками"
# БОЛЬНОЙ СЛУЧАЙ 12.12: место держал зависший test_live_map_budget.py трое суток, 44 прогона
# ждали места часами. Внук глух к TERM — судим и добивание KILL, а не только вежливый TERM.
rm -f "$EVENTS"
for _ in $(seq 1 40); do flock -n "$T/log/heavy-slots/1.lock" true 2>/dev/null && break; sleep 0.1; done
HANG="32.$$"
s0=$(date +%s)
HEAVY_SLOTS=1 HEAVY_SLOT_MAX_S=2 timeout 40 bash "$SLOT" -- \
    bash -c 'trap "" TERM; sleep "$1" & wait; echo метка-зависания' _ "$HANG" >/dev/null 2>&1
took=$(( $(date +%s) - s0 ))
case_check "(м) обёртка вышла по пределу (2 с + добивание), а не по внешнему timeout 40 с: ≤ 30 с" \
    1 "$(( took <= 30 ))"
case_check "(м) внук, глухой к TERM, убит" 0 "$(pgrep -fxc "sleep $HANG")"
pkill -KILL -fx "sleep $HANG" 2>/dev/null
case_check "(м) место свободно сразу после" 0 "$(flock -n "$T/log/heavy-slots/1.lock" true 2>/dev/null; echo $?)"
verdict=$(python3 - "$EVENTS" <<'PY'
import json, sys
try:
    rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
except OSError:
    rows = []
rows = [r.get("data") or {} for r in rows if r.get("event") == "heavy.slot-timeout"]
if len(rows) != 1:
    print(f"событий heavy.slot-timeout {len(rows)}")
    sys.exit()
d, bad = rows[0], []
if str(d.get("предел_секунд")) != "2":
    bad.append(f"предел_секунд={d.get('предел_секунд')}")
if "метка-зависания" not in str(d.get("команда", "")):
    bad.append(f"команда={d.get('команда')!r}")
if str(d.get("место")) != "1":
    bad.append(f"место={d.get('место')}")
print("; ".join(bad) or "ок")
PY
)
case_check "(м) событие heavy.slot-timeout: место, команда, предел" ок "$verdict"
HEAVY_SLOTS=1 HEAVY_SLOT_MAX_S=5 timeout 20 bash "$SLOT" -- bash -c 'sleep 1; exit 3' 2>/dev/null
case_check "(м) контроль: прогон короче предела — свой код 3, без убийства" 3 "$?"

echo "(н) ждущие берут место в порядке прихода"
rm -f "$T/order"
ORDERED=()
hold_one 600; wait_tickets 0
for n in 1 2 3 4 5; do
    HEAVY_SLOTS=1 timeout 200 bash "$SLOT" -- bash -c 'echo "$1" >> "$2"; sleep 0.2' _ "$n" "$T/order" 2>/dev/null &
    ORDERED[n]=$!
    wait_tickets "$n"
done
free_slot_1
wait "${ORDERED[@]}"
case_check "(н) порядок взятия = порядок прихода" "1 2 3 4 5" "$(paste -sd' ' "$T/order" 2>/dev/null)"

echo "(о) --состояние: держатели и ждущие"
hold_one 60; wait_tickets 0
HEAVY_SLOTS=1 setsid bash "$SLOT" -- true </dev/null >/dev/null 2>&1 &
WAITER=$!
PIDS+=("$WAITER")
wait_tickets 1
out=$(HEAVY_SLOTS=1 timeout 20 bash "$SLOT" --состояние 2>&1)
case_check "(о) код 0" 0 "$?"
case_check "(о) место 1 занято командой держателя" 1 "$(grep -c '^место 1: .*sleep 60' <<< "$out")"
case_check "(о) ждут: 1" 1 "$(grep -c '^ждут: 1' <<< "$out")"
kill -KILL -- "-$WAITER" 2>/dev/null
kill -KILL -- "-$HOLDER" 2>/dev/null
for _ in $(seq 1 40); do flock -n "$T/log/heavy-slots/1.lock" true 2>/dev/null && break; sleep 0.1; done
out=$(HEAVY_SLOTS=1 timeout 20 bash "$SLOT" --состояние 2>&1)
case_check "(о) держатель убит — место 1 свободно, ждут: 0" "1:1" \
    "$(grep -c '^место 1: свободно' <<< "$out"):$(grep -c '^ждут: 0' <<< "$out")"

echo "(п) выпуск держит свою долю пула, а не весь пул"
# БОЛЬНОЙ СЛУЧАЙ 13.12: ход поезда 15:18–17:07 закрыл пул целиком — при 6 местах три стояли
# пустыми, а пробы помощников и очереди ждали «идёт выпуск» почти 2 ч. Доля выпуска —
# HEAVY_SLOT_RELEASE_SHARE (2) верхних мест, пока у него местная работа; прочие — общие. Стенд: 3 места.
sleep 60 >/dev/null 2>&1 &
REL3=$!
PIDS+=("$REL3")
bash -c 'source "$1"; release_mark_take "$2"' _ "$RELEASE_LIB" "$REL3"
mark_local "$REL3"  # у выпуска местная работа: доля держится
who_has() { grep -l -- "$1" "$T"/log/heavy-slots/*.who 2>/dev/null | sed 's@.*/@@' | paste -sd' '; }
HEAVY_SLOTS=3 timeout 20 bash "$SLOT" -- echo метка-п-общая 2>"$T/p.err" >/dev/null
case_check "(п) БОЛЬНОЙ СЛУЧАЙ: выпуск идёт, общее место свободно — заявка идёт сразу (код 0)" 0 "$?"
case_check "(п) общая заявка взяла общее место 1, не долю выпуска" "1.who" "$(who_has метка-п-общая)"
HEAVY_SLOTS=3 HARNESS_RELEASE_PID="$REL3" timeout 20 bash "$SLOT" -- echo метка-п-выпуск >/dev/null
case_check "(п) потомок выпуска идёт сразу и берёт своё место (r1), а не общее" "0:r1.who" "$?:$(who_has метка-п-выпуск)"
HEAVY_SLOTS=3 setsid bash "$SLOT" -- sleep 30 </dev/null >/dev/null 2>&1 &
PHOLDER=$!
PIDS+=("$PHOLDER")
for _ in $(seq 1 40); do ! flock -n "$T/log/heavy-slots/1.lock" true 2>/dev/null && break; sleep 0.1; done
HEAVY_SLOTS=3 timeout 8 bash "$SLOT" -- true 2>"$T/p.err"
case_check "(п) общее место занято, доля выпуска свободна — общая заявка ждёт (timeout 124) и говорит «идёт выпуск»" \
    "124:1" "$?:$(grep -c 'идёт выпуск' "$T/p.err")"
kill -KILL -- "-$PHOLDER" 2>/dev/null
kill -KILL "$REL3" 2>/dev/null

echo "(р) 80 ждущих одного хозяина: лишним отказ, ждущие спят"
# БОЛЬНОЙ СЛУЧАЙ 22.12: помощник поставил 81 проверку, каждая опрашивала места дважды в секунду —
# load 88 на 8 ядрах, поезд стоял 20 минут.
MAX_OWN=$(sed -n 's/^OWNER_WAITERS=\([0-9]*\)$/\1/p' "$SLOT"); MAX_OWN=${MAX_OWN:-0}
# Заявка из дерева $1 сессии $2; дальше — доводы обёртки. Ставит ASKED (pid обёртки).
ask() {
    local tree="$1" session="$2"; shift 2
    (cd "$tree" && HEAVY_SLOTS=1 CLAUDE_CODE_SESSION_ID="$session" exec setsid bash "$SLOT" "$@") </dev/null 2>>"$T/ask.err" &
    ASKED=$!
    PIDS+=("$ASKED")
}
MAIN="$T/main"; TREE="$T/tree"
git init -q "$MAIN"
git -C "$MAIN" -c user.name=p -c user.email=p@p commit -q --allow-empty -m p
git -C "$MAIN" worktree add -q "$TREE" 2>/dev/null
rm -f "$EVENTS" "$T/ask.err" "$HARNESS_RELEASE_MARK"
hold_one 600; wait_tickets 0
VOLLEY=()
for n in $(seq 1 80); do
    ask "$MAIN" s1 -- bash -c 'echo "$1" >> "$2"' _ "$n" "$T/volley"
    VOLLEY+=("$ASKED")
    sleep 0.05
done
for _ in $(seq 1 150); do
    [ "$(cat "$T/ask.err" | grep -c ОТКАЗ)" -ge "$((80 - MAX_OWN))" ] && break
    sleep 0.2
done
alive() { local p; for p in "${VOLLEY[@]}"; do kill -0 "$p" 2>/dev/null && echo "$p"; done; }
for _ in $(seq 1 100); do [ "$(alive | wc -l)" -le "$MAX_OWN" ] && break; sleep 0.2; done
case_check "(р) БОЛЬНОЙ СЛУЧАЙ: из 80 ждут $MAX_OWN, отказов — остальные, в выводе и в журнале" \
    "$MAX_OWN:$((80 - MAX_OWN)):$((80 - MAX_OWN))" \
    "$(live_tickets):$(grep -c "ОТКАЗ (код 76).*Дождись своих $MAX_OWN" "$T/ask.err"):$(cat "$EVENTS" 2>/dev/null | grep -c '"heavy.slot-refused"')"
WAITING=(); refused=0
for p in "${VOLLEY[@]}"; do
    if kill -0 "$p" 2>/dev/null; then WAITING+=("$p"); continue; fi
    wait "$p"; [ $? = 76 ] && refused=$((refused + 1))
done
case_check "(р) код каждого отказа 76, команда отказанных не шла" "$((80 - MAX_OWN)):0" \
    "$refused:$(cat "$T/volley" 2>/dev/null | wc -l)"
# ЦП последнего ждущего вместе с детьми, тиков по 10 мс: прежний опрос тратил ~35 за 5 с.
cpu_ticks() { sed 's/.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $12 + $13 + $14 + $15}'; }
last=${WAITING[-1]:-$$}
c0=$(cpu_ticks "$last"); sleep 5; c1=$(cpu_ticks "$last")
case_check "(р) ждущий не в голове за 5 с тратит не больше 30 мс ЦП (вышло $((c1 - c0)) тиков)" 1 "$((c1 - c0 <= 3))"
ask "$MAIN" s2 -- true; wait_tickets "$((MAX_OWN + 1))"
case_check "(р) другая сессия основного дерева ждёт, а не отказана" 1 "$(kill -0 "$ASKED" 2>/dev/null && echo 1)"
ask "$TREE" s1 -- true; wait_tickets "$((MAX_OWN + 2))"
case_check "(р) своё рабочее дерево — свой счёт: та же сессия ждёт" 1 "$(kill -0 "$ASKED" 2>/dev/null && echo 1)"
(cd "$MAIN" && HEAVY_SLOTS=1 CLAUDE_CODE_SESSION_ID=s1 timeout 20 bash "$SLOT" --не-дольше 1 -- true 2>/dev/null)
case_check "(р) коммит (--не-дольше) того же хозяина не отказан: идёт по сроку, код 0" 0 "$?"
kill -KILL "$last" 2>/dev/null; wait "$last" 2>/dev/null; sleep 0.3
ask "$MAIN" s1 -- true; wait_tickets "$((MAX_OWN + 2))"
case_check "(р) убитый ждущий в счёт не идёт: новая заявка хозяина ждёт" 1 "$(kill -0 "$ASKED" 2>/dev/null && echo 1)"
free_slot_1
wait_tickets 0
case_check "(р) место освободилось — ждавшие прошли все, кроме убитого" "$((MAX_OWN - 1))" \
    "$(cat "$T/volley" 2>/dev/null | wc -l)"
# Без предела (прежняя обёртка) ждущие остались бы под следующими случаями.
for p in "${VOLLEY[@]}"; do kill -KILL -- "-$p" 2>/dev/null; done

echo "(с) выпуск, очередь слияния и коммит — раньше проб"
ask_note() {  # $1 = имя, которое команда допишет в порядок; дальше — ключи обёртки
    local name="$1" n; shift
    n=$(live_tickets)
    ask "$MAIN" s1 "$@" -- bash -c 'echo "$1" >> "$2"; sleep 0.2' _ "$name" "$T/order"
    wait_tickets "$((n + 1))"
}
order() {  # ждёт строк $1 и отдаёт порядок
    local _
    for _ in $(seq 1 150); do [ "$(cat "$T/order" 2>/dev/null | wc -l)" -ge "$1" ] && break; sleep 0.2; done
    paste -sd' ' "$T/order" 2>/dev/null
}
rm -f "$T/order"
hold_one 600; wait_tickets 0
setsid flock "$T/log/heavy-slots/mq.lock" sleep 600 </dev/null >/dev/null 2>&1 &
MQ_HOLDER=$!
PIDS+=("$MQ_HOLDER")
ask_note проба1
ask_note проба2
ask_note коммит --не-дольше 300
ask_note очередь --место-очереди
free_slot_1
case_check "(с) коммит и очередь слияния пришли позже проб — взяли место раньше" "коммит очередь проба1 проба2" "$(order 4)"
kill -KILL -- "-$MQ_HOLDER" 2>/dev/null
wait_tickets 0
rm -f "$T/order"
hold_one 600; wait_tickets 0
sleep 600 >/dev/null 2>&1 &
REL4=$!
PIDS+=("$REL4")
export HEAVY_SLOT_RELEASE_SHARE=0  # доли нет: первенство даёт очередь, а не закрытые места
ask_note проба1
ask_note проба2
bash -c 'source "$1"; release_mark_take "$2"' _ "$RELEASE_LIB" "$REL4"
HARNESS_RELEASE_PID="$REL4" ask_note поезд
free_slot_1
case_check "(с) заявка поезда получает место первой" "поезд проба1 проба2" "$(order 3)"
unset HEAVY_SLOT_RELEASE_SHARE
kill -KILL "$REL4" 2>/dev/null
rm -f "$HARNESS_RELEASE_MARK"
wait_tickets 0

echo "(т) голодания нет: проба, прождавшая дольше сдвига, впереди новых срочных"
mkdir -p "$T/short/scripts"
ln -s "$HERE/lib" "$T/short/scripts/lib"
sed 's/^FORESTALL_S=.*/FORESTALL_S=3/' "$SLOT" > "$T/short/scripts/heavy-slot.sh"
rm -f "$T/order"
hold_one 600; wait_tickets 0
SLOT_KEPT="$SLOT"; SLOT="$T/short/scripts/heavy-slot.sh"
ask_note проба
sleep 4
ask_note коммит --не-дольше 300
SLOT="$SLOT_KEPT"
free_slot_1
case_check "(т) порядок: проба, потом коммит" "проба коммит" "$(order 2)"
wait_tickets 0

echo "(у) гибель ждущих не держит очередь"
rm -f "$T/order"
hold_one 600; wait_tickets 0
ask_note голова; FIRST=$ASKED
ask_note середина; MIDDLE=$ASKED
ask_note хвост
# KILL одному pid обёртки: её спящий ребёнок остаётся сиротой, билет обязан умереть с нею.
kill -KILL "$MIDDLE" "$FIRST"
sleep 1.5
case_check "(у) голова и середина убиты — живой билет один" 1 "$(live_tickets)"
free_slot_1
case_check "(у) место берёт хвост" "хвост" "$(order 1)"
wait_tickets 0

echo "(ф) ждущие прежней обёртки и новые: один порядок, место одно на всех"
# Прежний порядок ожидания (до 22.12): билет без хозяина, опрос дважды в секунду.
cat > "$T/former.sh" <<'FORMER'
DIR="$1"; QDIR="$DIR/queue"; shift
exec {TFD}>"$QDIR/.$$"
flock "$TFD"
TICKET="$QDIR/$(date +%s%N).$$"
mv "$QDIR/.$$" "$TICKET"
queue_first() {
    local t
    for t in "$QDIR"/*; do
        [ "$t" = "$TICKET" ] && return 0
        flock -n "$t" true 2>/dev/null && { rm -f "$t"; continue; }
        return 1
    done
}
take_slot() {
    queue_first || return 1
    exec {FD}>>"$DIR/1.lock"
    flock -n "$FD" && return 0
    exec {FD}>&-
    return 1
}
until take_slot; do sleep 0.5; done
rm -f "$TICKET"; exec {TFD}>&-
"$@" {FD}>&-
FORMER
rm -f "$T/order"
# Команда пишет имя и проверяет, что под местом она одна.
cat > "$T/alone.sh" <<'ALONE'
echo "$1" >> "$2/order"
mkdir "$2/alone" 2>/dev/null || echo "$1" >> "$2/twice"
sleep 0.7
rmdir "$2/alone" 2>/dev/null
ALONE
hold_one 600; wait_tickets 0
n=0
for name in новый1 прежний1 новый2 прежний2 коммит; do
    n=$((n + 1))
    case "$name" in
        прежний*) setsid bash "$T/former.sh" "$T/log/heavy-slots" bash "$T/alone.sh" "$name" "$T" </dev/null >/dev/null 2>&1 & PIDS+=("$!") ;;
        новый*) ask "$MAIN" s1 -- bash "$T/alone.sh" "$name" "$T" ;;
        коммит) ask "$MAIN" s1 --не-дольше 300 -- bash "$T/alone.sh" "$name" "$T" ;;
    esac
    wait_tickets "$n"
done
free_slot_1
case_check "(ф) срочный первым, прочие — в порядке прихода, обе версии вперемежку" \
    "коммит новый1 прежний1 новый2 прежний2" "$(order 5)"
wait_tickets 0
sleep 1
case_check "(ф) под одним местом двух команд разом не было" 0 "$(cat "$T/twice" 2>/dev/null | wc -l)"

echo "(х) процессор уступают выпуску и очереди: помощник — nice 19"
# БОЛЬНОЙ СЛУЧАЙ 22.12: слияние 35 минут получало четверть ядра и кончилось, как только процессы
# помощников опустили до 19. Сама проба бывает уже понижена, а поднять nice нельзя, поэтому уровень
# читается из вызова renice (подставной, пишет доводы); одна проверка — настоящим nice команды.
AGENT="$T/worktrees/agent-x"
mkdir -p "$T/worktrees" "$T/shim" "$T/plain/scripts"
git -C "$MAIN" worktree add -q "$AGENT" 2>/dev/null
# Обёртка вне worktrees/agent-*: сама проба бывает запущена из дерева помощника.
ln -s "$HERE/lib" "$T/plain/scripts/lib"
cp "$SLOT" "$T/plain/scripts/heavy-slot.sh"
printf '#!/bin/bash\necho "$2" >> "%s"\n' "$T/levels" > "$T/shim/renice"
chmod +x "$T/shim/renice"
level_from() {  # $1 = дерево, дальше — ключи обёртки → запрошенный уровень или «нет»
    local tree="$1"; shift
    rm -f "$T/levels"
    (cd "$tree" && PATH="$T/shim:$PATH" HEAVY_SLOTS=1 timeout 30 bash "$T/plain/scripts/heavy-slot.sh" "$@" -- true) 2>/dev/null
    cat "$T/levels" 2>/dev/null || echo нет
}
case_check "(х) дерево помощника — 19, основное — 10, очередь слияния — без понижения" "19 10 нет" \
    "$(level_from "$AGENT") $(level_from "$MAIN") $(level_from "$AGENT" --место-очереди)"
sleep 600 >/dev/null 2>&1 &
REL5=$!
PIDS+=("$REL5")
bash -c 'source "$1"; release_mark_take "$2"' _ "$RELEASE_LIB" "$REL5"
case_check "(х) потомок выпуска — без понижения" "нет" "$(HARNESS_RELEASE_PID="$REL5" level_from "$AGENT")"
kill -KILL "$REL5" 2>/dev/null
case_check "(х) стенд выпуска (HEAVY_SLOT_KEEP_CPU) — без понижения" "нет" "$(HEAVY_SLOT_KEEP_CPU=1 level_from "$AGENT")"
rm -f "$HARNESS_RELEASE_MARK"
case_check "(х) команда помощника идёт под nice 19" 19 \
    "$(cd "$AGENT" && HEAVY_SLOTS=1 timeout 30 bash "$SLOT" -- nice 2>/dev/null)"
hold_one 600; wait_tickets 0
ask "$AGENT" s1 -- true; wait_tickets 1
case_check "(х) ждущий помощника тоже под nice 19" 19 "$(ps -o ni= -p "$ASKED" | tr -d ' ')"
free_slot_1
wait_tickets 0

short_first_cases
owner_gone_cases
release_idle_cases

finish
