#!/usr/bin/env bash
#
# heavy-slot.sh — общий пул мест для тяжёлых прогонов вне среза (job server).
#
#   bash scripts/heavy-slot.sh [--не-дольше <сек>] [--место-очереди] -- <команда> [доводы...]
#   bash scripts/heavy-slot.sh --состояние     # держатели мест (минут, команда) и число ждущих
#
# Зачем. Пробы и ворота помощников идут в cgroup сессии, мимо потолка
# harness-checks.slice: при 13–16 помощниках машина занята на 7,4 ядра из 8,
# load 21,9, и ответ в канал ждёт вместе со всеми (замер шага 2,
# 19.11). Мест HEAVY_SLOTS (harness.conf);
# лишние ждут своей очереди, а не душат машину.
#
# Место — flock на $LOG_DIR/heavy-slots/<k>.lock, k = 1..HEAVY_SLOTS: ядро снимает
# замок вместе с убитым держателем, файл-метка пережила бы его. Команда идёт
# РЕБЁНКОМ без дескриптора замка: внук, отпущенный жить (стенд пробы), места не
# держит — иначе осиротевшая проба занимала бы место сутками.
#
# Повторный вход второго места не берёт: место держит HEAVY_SLOT_HELD=1 у потомков.
# Без этого pre-commit, который зовут ворота, ждал бы место, занятое ими же.
# В срезе (HARNESS_IN_CHECKS_SLICE) свой потолок — команда идёт сразу.
# Ожидание дольше HEAVY_SLOT_WAIT_EVENT_S (5 с) — событие heavy.slot-wait.
#
# --не-дольше — для того, кто ждёт место, держа общий замок: pre-commit идёт под
# замком коммита своего дерева (git-commit-locked.sh, предел 300 с) и под
# index.lock. Бессрочное ожидание за часовыми воротами валило бы чужие коммиты по
# пределу замка; по сроку команда идёт без места, событие heavy.slot-overflow.
#
# --место-очереди — своё место ворот очереди слияния (mq.lock) сверх HEAVY_SLOTS: очередь
# держит общий замок, за ней стоят все подачи, и каждая минута её ожидания места
# умножается на число ждущих (замер 21.11: 40 ожиданий за 6 суток, 5,0 ч, до 7020 с).
# Очередь одна (замок merge-queue.lock), поэтому место одно; занято — как все, в общий пул.
#
# Пока идёт выпуск (метка lib/release_mark.sh), у него своя доля — HEAVY_SLOT_RELEASE_SHARE
# верхних мест: их берут только потомки выпуска (HARNESS_RELEASE_PID), сперва свою долю, потом
# свободное общее; прочие заявки берут лишь общие места. Весь пул выпуск не закрывает: 13.12 ход
# поезда держал его так почти 2 ч, и при свободных местах стояли все пробы. Доля = HEAVY_SLOTS —
# прежняя исключительность. Взявшие место дослуживают. Место очереди метка не закрывает: пока
# выпуск идёт, его берёт очередь (не больше одной её работы), и каждое такое
# окно — событие heavy.slot-take (место=mq, выпуск=pid) с парным heavy.slot-free (секунд).
#
# Прогон под местом живёт не дольше HEAVY_SLOT_MAX_MIN: зависший держал бы место сутками, а
# очередь за ним — часами. По сроку timeout гасит ВСЮ группу прогона (TERM, через 10 с KILL) —
# своя группа у timeout, поэтому и осиротевший прогон добивается в срок; событие heavy.slot-timeout.
#
# Очередь честная: заявка — файл-билет в $DIR/queue с временем прихода в имени, под flock
# ждущего; пул берёт только голова среди живых билетов (мёртвый билет ядро отпустило — его
# убирают). Мимо очереди — место очереди слияния (своё место) и потомки выпуска (голова под
# меткой выпуска места не возьмёт, а выпуск ждал бы её).
set -u
MAX_WAIT=""
QUEUE_PLACE=""
STATUS=""
while :; do
    case "${1:-}" in
        --не-дольше) MAX_WAIT="${2:-}"; shift 2 ;;
        --место-очереди) QUEUE_PLACE=1; shift ;;
        --состояние) STATUS=1; shift ;;
        *) break ;;
    esac
done
[ "${1:-}" = "--" ] && shift
[ $# -gt 0 ] || [ -n "$STATUS" ] || { echo "heavy-slot: нет команды (bash scripts/heavy-slot.sh -- <команда>)" >&2; exit 2; }
# Пул несёт пробы и ворота: под меткой проб deploy.sh не пускает паспорт машины (ограда двери).
# Метку вызывающего (стенд, ворота) не переписывать — она называет его каталог.
export HARNESS_PROBE_RUN="${HARNESS_PROBE_RUN:-heavy-slot}"
# Срез узнаётся и по cgroup: ночные юниты стоят в нём без метки HARNESS_IN_CHECKS_SLICE.
# В срезе метка места тоже ставится: вызывающий, который заворачивает сам себя
# (gates.sh), по ней не заходит в обёртку второй раз.
if [ -z "$STATUS" ] && { [ -n "${HEAVY_SLOT_HELD:-}${HARNESS_IN_CHECKS_SLICE:-}" ] \
   || grep -q 'harness-checks\.slice' "${HARNESS_CHECKS_SLICE_CGROUP_FILE:-/proc/self/cgroup}" 2>/dev/null; }; then
    export HEAVY_SLOT_HELD=1
    exec "$@"
fi

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck disable=SC1091
. "$HERE/lib/config.sh"
# shellcheck disable=SC1091
. "$HERE/lib/events.sh"
# shellcheck disable=SC1091
. "$HERE/lib/release_mark.sh"
konf_zagruzit
SLOTS="${HEAVY_SLOTS:-4}"
case "$SLOTS" in ''|*[!0-9]*|0) echo "heavy-slot: HEAVY_SLOTS=«$SLOTS» не число мест — беру 4" >&2; SLOTS=4 ;; esac
SHARE="${HEAVY_SLOT_RELEASE_SHARE:-2}"
case "$SHARE" in ''|*[!0-9]*) echo "heavy-slot: HEAVY_SLOT_RELEASE_SHARE=«$SHARE» не число мест — беру 2" >&2; SHARE=2 ;; esac
[ "$SHARE" -le "$SLOTS" ] || SHARE=$SLOTS
COMMON=$(( SLOTS - SHARE ))
LIMIT="${HEAVY_SLOT_MAX_S:-$(( ${HEAVY_SLOT_MAX_MIN:-120} * 60 ))}"
DIR="$LOG_DIR/heavy-slots"
QDIR="$DIR/queue"
mkdir -p "$QDIR"

show_state() {
    local k pid since cmd t live=0 oldest="" now; now=$(date +%s)
    echo "мест $SLOTS, предел прогона $LIMIT с"
    for k in $(seq 1 "$SLOTS") mq; do
        if flock -n "$DIR/$k.lock" true 2>/dev/null; then echo "место $k: свободно"; continue; fi
        read -r pid since cmd 2>/dev/null < "$DIR/$k.who" || { echo "место $k: занято, держатель не записан"; continue; }
        echo "место $k: $(( (now - since) / 60 )) мин, pid $pid: $cmd"
    done
    for t in "$QDIR"/*; do
        [ -e "$t" ] || continue
        flock -n "$t" true 2>/dev/null && continue
        live=$((live + 1)); oldest=${oldest:-${t##*/}}
    done
    echo "ждут: $live${oldest:+, дольше всех $(( (now - ${oldest%%.*} / 1000000000) / 60 )) мин}"
}
[ -z "$STATUS" ] || { show_state; exit 0; }

CMDLINE=$(printf '%s ' "$@" | cut -c1-300)
exec {TFD}>"$QDIR/.$$"
flock "$TFD"
TICKET="$QDIR/$(date +%s%N).$$"
mv "$QDIR/.$$" "$TICKET"
drop_ticket() { rm -f "$TICKET"; exec {TFD}>&-; }

queue_first() {  # код 0 — впереди нет живых билетов; мёртвые по пути убирает
    local t
    for t in "$QDIR"/*; do
        [ "$t" = "$TICKET" ] && return 0
        flock -n "$t" true 2>/dev/null && { rm -f "$t"; continue; }
        return 1
    done
}

take_slot() {  # ставит FD и SLOT на открытый и взятый замок; код 1 — мест нет (заняты или их держит доля выпуска)
    local k pool open
    RELEASE=$(release_mark_owner) && [ "$RELEASE" != "${HARNESS_RELEASE_PID:-}" ] || RELEASE=""
    # Потомок выпуска идёт мимо очереди и берёт сперва свою долю. Прочим при выпуске — только общие
    # места: доля выпуска (верхние места) ждёт его. Место очереди метка не закрывает вовсе.
    pool=""
    if [ -z "$RELEASE" ] && [ -n "${HARNESS_RELEASE_PID:-}" ]; then
        pool="$(seq "$((COMMON + 1))" "$SLOTS") $(seq 1 "$COMMON")"
    elif queue_first; then
        open=$SLOTS
        [ -z "$RELEASE" ] || open=$COMMON
        pool=$(seq 1 "$open")
    fi
    for k in ${QUEUE_PLACE:+mq} $pool; do
        exec {FD}>>"$DIR/$k.lock" || continue
        flock -n "$FD" && { SLOT=$k; return 0; }
        exec {FD}>&-
    done
    return 1
}

started=$(date +%s)
said=""
until take_slot; do
    if [ -n "$RELEASE" ] && [ "$said" != release ]; then
        echo "heavy-slot: идёт выпуск (pid $RELEASE) — $SHARE из $SLOTS мест его доля, жду общее место ($COMMON) в своей очереди" >&2; said=release
    elif [ -z "$RELEASE" ] && [ -z "$said" ]; then
        echo "heavy-slot: все $SLOTS мест заняты — жду своей очереди" >&2; said=1
    fi
    if [ -n "$MAX_WAIT" ] && [ $(( $(date +%s) - started )) -ge "$MAX_WAIT" ]; then
        echo "heavy-slot: места нет ${MAX_WAIT} с — иду без места" >&2
        harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-overflow skipped "секунд=$MAX_WAIT" \
            "команда=$CMDLINE" "мест=$SLOTS"
        drop_ticket
        export HEAVY_SLOT_HELD=1
        exec nice -n 10 "$@"
    fi
    sleep 0.5
done
taken=$(date +%s)
waited=$(( taken - started ))
drop_ticket
printf '%s %s %s\n' "$$" "$taken" "$CMDLINE" > "$DIR/$SLOT.who"
# Окно взятия mq пишется при каждом взятии: пересечение с ходом поезда считает разбор, а
# запись только под меткой сместила бы медиану к одному выпуску.
on_queue_slot=""
if [ "$SLOT" = mq ]; then
    on_queue_slot=1
    harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-take ok "место=mq" "выпуск=$RELEASE"
fi
if [ "$waited" -gt "${HEAVY_SLOT_WAIT_EVENT_S:-5}" ]; then
    harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-wait ok "секунд=$waited" \
        "команда=$CMDLINE" "мест=$SLOTS"
fi

export HEAVY_SLOT_HELD=1
# Сигнал обёртке (timeout, kill вызывающего) доходит до команды: без пересылки
# убитая обёртка отпустила бы место, а команда шла бы дальше мимо счёта.
timeout -k 10 "$LIMIT" nice -n 10 "$@" {FD}>&- <&0 &
child=$!
trap 'kill -TERM "$child" 2>/dev/null' TERM INT HUP
rc=0
while :; do
    wait "$child"; rc=$?
    kill -0 "$child" 2>/dev/null || break
done
if [ "$rc" = 124 ] || [ "$rc" = 137 ] && [ $(( $(date +%s) - taken )) -ge "$LIMIT" ]; then
    echo "heavy-slot: прогон держал место $SLOT дольше $LIMIT с — убит со всей группой" >&2
    harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-timeout error "место=$SLOT" \
        "предел_секунд=$LIMIT" "команда=$CMDLINE"
fi
[ -z "$on_queue_slot" ] || harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-free ok \
    "место=mq" "секунд=$(( $(date +%s) - taken ))"
exit "$rc"
