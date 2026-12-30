#!/usr/bin/env bash
#
# heavy-slot.sh — общий пул мест для тяжёлых прогонов вне среза (job server).
#
#   bash scripts/heavy-slot.sh [--не-дольше <сек>] [--место-очереди] [--вне-очереди <причина>] -- <команда> [доводы...]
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
# замком коммита своего дерева (git-commit-locked.sh, предел GIT_COMMIT_LOCK_WAIT_S) и под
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
#
# Места опрашивает только голова, раз в секунду; прочие спят на flock билета перед собой и почти
# ничего не стоят (22.12: 81 ждущий опрашивал места дважды в секунду, load 88 на 8 ядрах).
#
# Раньше проб — выпуск, очередь слияния и коммит (--не-дольше: ждут, держа общий замок): время
# в их билете сдвинуто на FORESTALL_S назад. Порядок по-прежнему один — по имени билета, поэтому
# проба, прождавшая дольше сдвига, стоит впереди новых срочных: голодания нет. Обёртки прежней
# версии (копии в деревьях помощников) читают то же имя и тот же замок — порядок у них общий.
#
# Процессор — тоже выпуску и очереди слияния: они идут без понижения, проверки из деревьев
# помощников (worktrees/agent-*) — nice 19, прочие — nice 10. Понижается сама обёртка, до билета:
# ждущий уступает так же, как идущий (22.12 слияние 35 минут получало четверть ядра).
# HEAVY_SLOT_KEEP_CPU=1 — не понижать: стенд типовой копии внутри выпуска метки не видит (свой LOG_DIR),
# признак ставит lib/publish_typical.sh, в стенд передаёт check-typical-copy.py. На места и очередь не влияет.
#
# Два вида мест, одна очередь: обычная проба дерева едет на второй сервер (lib/remote_probe.py судит,
# нужна ли ей эта машина; включатель — слово «пробы» в RUNNER_KINDS), строка bash -c и сценарий вне дерева,
# которые сами зовут пробы, — тоже. Билет едущей несёт метку .r.:
# место там берёт первый из едущих, здесь — первый из всех, поэтому непереносимая впереди никого
# не держит. Сколько мест там, считает клиент remote-run.py; спрашивают его раз в REMOTE_ASK_S.
# Туда нельзя или связь пропала на прогоне — команда ждёт здесь со своим прежним временем прихода.
#
# --вне-очереди — первоочередная проба (стоит выпуск, ждёт владелец): впереди всех ждущих здесь и среди
# проб на втором сервере. Причина обязательна и идёт в журнал; предела мест ключ не обходит.
#
# Обычных ждущих у одного хозяина (рабочее дерево; в основном — сессия, у демона — его юнит) не
# больше OWNER_WAITERS: лишнему отказ, код REFUSED, событие heavy.slot-refused, команда не идёт.
set -u
# 8: за неделю до 22.12 ждущих у ВСЕХ хозяев вместе было не больше 8 в 99 % времени.
OWNER_WAITERS=8
REFUSED=76
# Полчаса: самое долгое обычное ожидание 22.12 — 1726 с.
FORESTALL_S=1800
REMOTE_ASK_S=15
# Месяц: раньше любого живого билета, и длина числа в имени та же.
FIRST_S=2592000
MAX_WAIT=""
FIRST_WHY=""
QUEUE_PLACE=""
STATUS=""
while :; do
    case "${1:-}" in
        --не-дольше) MAX_WAIT="${2:-}"; shift 2 ;;
        --место-очереди) QUEUE_PLACE=1; shift ;;
        --вне-очереди)
            FIRST_WHY="${2:-}"
            [ -n "${FIRST_WHY// /}" ] || { echo "heavy-slot: --вне-очереди: назови причину, она идёт в журнал" >&2; exit 2; }
            shift 2 ;;
        --состояние) STATUS=1; shift ;;
        --) break ;;
        # Без этого чужой ключ (--help) стоял бы в очереди как команда.
        -*) echo "heavy-slot: нет ключа $1 (bash scripts/heavy-slot.sh -- <команда>)" >&2; exit 2 ;;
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
    local k pid since cmd t came live=0 oldest="" now; now=$(date +%s)
    echo "мест $SLOTS, предел прогона $LIMIT с"
    for k in $(seq 1 "$SLOTS") mq; do
        if flock -n "$DIR/$k.lock" true 2>/dev/null; then echo "место $k: свободно"; continue; fi
        read -r pid since cmd 2>/dev/null < "$DIR/$k.who" || { echo "место $k: занято, держатель не записан"; continue; }
        echo "место $k: $(( (now - since) / 60 )) мин, pid $pid: $cmd"
    done
    for t in "$QDIR"/*; do
        [ -e "$t" ] || continue
        flock -n "$t" true 2>/dev/null && continue
        came=$(stat -c %Y "$t" 2>/dev/null) || continue  # время в имени у срочных сдвинуто
        live=$((live + 1))
        [ "${oldest:-$came}" -lt "$came" ] || oldest=$came
    done
    echo "ждут: $live${oldest:+, дольше всех $(( (now - oldest) / 60 )) мин}"
}
[ -z "$STATUS" ] || { show_state; exit 0; }

by_release() { [ "$(release_mark_owner)" = "${HARNESS_RELEASE_PID:-нет}" ]; }

yield_cpu() {
    local level=10
    [ -z "$QUEUE_PLACE${HEAVY_SLOT_KEEP_CPU:-}" ] && ! by_release || return 0
    case "$(pwd -P)/ $HERE/" in */worktrees/agent-*) level=19 ;; esac
    renice -n "$level" -p $$ >/dev/null 2>&1  # вызывающий уже ниже — поднять нельзя, остаётся как есть
}
yield_cpu

CMDLINE=$(printf '%s ' "$@" | cut -c1-300)

urgent() { [ -n "$QUEUE_PLACE$MAX_WAIT" ] || by_release; }

owner_id() {  # чей это ждущий: дерево вызывающего (вне репозитория — дерево обёртки), в основном — ещё и сессия
    local tree
    tree=$(git rev-parse --show-toplevel 2>/dev/null) || tree=$(dirname "$HERE")
    [ -f "$tree/.git" ] || tree="$tree ${CLAUDE_CODE_SESSION_ID:-$(cat /proc/self/cgroup)}"
    cksum <<< "$tree" | cut -d' ' -f1
}

owner_waiting() {  # сколько живых обычных билетов у хозяина $1
    local t live=0
    for t in "$QDIR"/*."$1"; do
        [ -e "$t" ] && ! flock -n "$t" true 2>/dev/null && live=$((live + 1))
    done
    echo "$live"
}

refuse() {
    exec {JFD}>&-
    echo "heavy-slot: ОТКАЗ (код $REFUSED) — у тебя уже ждут места $OWNER_WAITERS прогонов, это предел. Дождись своих $OWNER_WAITERS и запусти снова. Команда НЕ шла: $CMDLINE" >&2
    harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-refused refused "ждут=$OWNER_WAITERS" \
        "команда=$CMDLINE" "мест=$SLOTS"
    exit "$REFUSED"
}

CAME=$(date +%s%N)
put_ticket() {  # $1 = на сколько секунд раньше прихода встать, $2 = хвост имени; ставит TFD и TICKET
    exec {TFD}>"$QDIR/.$$"
    flock "$TFD"
    TICKET="$QDIR/$(( CAME - $1 * 1000000000 )).$$$2"
    mv "$QDIR/.$$" "$TICKET"
}

SHIFT=${FIRST_WHY:+$FIRST_S}
SHIFT=${SHIFT:-0}

# Едет ли команда. REMOTE_WHY — почему осталась; пусто и REMOTE пуст — второго сервера у пула нет.
REMOTE=""; REMOTE_WHY=""
PROBE_DOOR="$HERE/lib/remote_probe.py"
if ! urgent && [ -z "${HARNESS_RELEASE_PID:-}" ] && [ -n "${REMOTE_RUNNER:-}" ] && [[ " ${RUNNER_KINDS:-} " == *" пробы "* ]]; then
    REMOTE_WHY=$(python3 -I "$PROBE_DOOR" можно -- "$@" 2>/dev/null) && REMOTE=1
    [ -n "$REMOTE$REMOTE_WHY" ] || REMOTE_WHY="судья переноса сломан"
fi

if urgent; then
    put_ticket "$FORESTALL_S" ""
else
    QUEUE_OWNER=$(owner_id)
    # Счёт и билет — под одним замком: иначе залп одного хозяина сосчитал бы себя до билетов.
    exec {JFD}>"$DIR/join.lock"
    flock "$JFD"
    [ "$(owner_waiting "$QUEUE_OWNER")" -lt "$OWNER_WAITERS" ] || refuse
    put_ticket "$SHIFT" "${REMOTE:+.r}.$QUEUE_OWNER"
    exec {JFD}>&-
fi
drop_ticket() { rm -f "$TICKET"; exec {TFD}>&-; }

queue_first() {  # код 0 — впереди нет живых билетов вида $1 (glob); иначе AHEAD — ближайший из них. Мёртвые убирает
    local t i before=()
    AHEAD=""
    for t in "$QDIR"/$1; do
        [[ "$t" < "$TICKET" ]] && before+=("$t")
    done
    for (( i = ${#before[@]} - 1; i >= 0; i-- )); do
        flock -n "${before[i]}" true 2>/dev/null && { rm -f "${before[i]}"; continue; }
        AHEAD=${before[i]}
        return 1
    done
}

wait_turn() {  # голова и те, кому открыто место мимо очереди, опрашивают места; прочие спят на билете впереди
    local limit=60
    if [ -z "$AHEAD" ] || [ -n "$QUEUE_PLACE" ]; then
        sleep 1 {TFD}>&-
        return
    fi
    [ -z "$MAX_WAIT" ] || limit=$(( started + MAX_WAIT - $(date +%s) ))
    [ "$limit" -gt 0 ] || return
    # Билет и вывод ребёнку не отдаются: убитый ждущий оставил бы сироту с живым билетом и открытой трубой.
    flock -w "$limit" "$AHEAD" true {TFD}>&- </dev/null >/dev/null 2>&1
}

take_slot() {  # ставит FD и SLOT на открытый и взятый замок; код 1 — мест нет (заняты или их держит доля выпуска)
    local k pool open
    AHEAD=""
    RELEASE=$(release_mark_owner) && [ "$RELEASE" != "${HARNESS_RELEASE_PID:-}" ] || RELEASE=""
    # Потомок выпуска идёт мимо очереди и берёт сперва свою долю. Прочим при выпуске — только общие
    # места: доля выпуска (верхние места) ждёт его. Место очереди метка не закрывает вовсе.
    pool=""
    if [ -z "$RELEASE" ] && [ -n "${HARNESS_RELEASE_PID:-}" ]; then
        pool="$(seq "$((COMMON + 1))" "$SLOTS") $(seq 1 "$COMMON")"
    elif queue_first '*'; then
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

leave_remote_line() {  # ушедший на здешнее место жив, и его билет там держал бы место до срока молчания
    [ -z "${STATE_DIR:-}" ] || rm -f "$STATE_DIR"/runner/очередь/[01]-"$CAME-$$"
}

stay_here() {  # $1 = причина; прежнее время прихода, метки «едет» больше нет
    local old=$TICKET old_lock=$TFD
    REMOTE=""; REMOTE_WHY=$1
    leave_remote_line
    put_ticket "$SHIFT" ".$QUEUE_OWNER"
    rm -f "$old"; exec {old_lock}>&-
}

run_there() {  # прогон на втором сервере; код 0 — итог есть (REMOTE_RC), 1 — ждать дальше
    local mark word child rc stopped=""
    mark=$(mktemp "$DIR/.remote-XXXXXX")
    python3 -I "$PROBE_DOOR" гнать --знак "$mark" --предел "$LIMIT" \
        --билет "$CAME-$$" ${FIRST_WHY:+--вне-очереди "$FIRST_WHY"} -- "$@" {TFD}>&- <&0 &
    child=$!
    trap 'kill -TERM "$child" 2>/dev/null; stopped=1' TERM INT HUP
    # Билет держим, пока нет места там: отказ не стоит места в очереди. Есть место — отдаём сразу: снимок
    # и отправка на занятой машине идут минутами, и следующий едущий ждал бы их зря.
    while [ ! -s "$mark" ] && kill -0 "$child" 2>/dev/null; do
        sleep 0.5 {TFD}>&- &
        wait $!  # сигнал прерывает wait, а не sleep
    done
    waited=$(( $(date +%s) - started ))
    if [ -s "$mark" ]; then
        drop_ticket
        echo "heavy-slot: проба идёт на втором сервере, вывод придёт в конце" >&2
    fi
    while :; do
        wait "$child"; rc=$?
        kill -0 "$child" 2>/dev/null || break
    done
    trap - TERM INT HUP
    word=$(cat "$mark"); rm -f "$mark"
    [ -z "$stopped" ] || { [ -n "$word" ] || drop_ticket; exit "$rc"; }
    [ "$word" != итог ] || { REMOTE_RC=$rc; return 0; }
    [ "$rc" != 12 ] || return 1
    [ -z "$word" ] || put_ticket "$SHIFT" ".r.$QUEUE_OWNER"
    echo "heavy-slot: второй сервер не дал итога (код $rc) — жду места здесь" >&2
    stay_here "второй сервер не дал итога"
    return 1
}

place_event() {  # $1 = где: runner или номер здешнего места. Одна строка на прогон — счёт уехавших и оставшихся
    [ -n "$REMOTE$REMOTE_WHY$FIRST_WHY" ] || return 0
    harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-place ok "где=$1" "ждал=$waited" \
        "причина=$REMOTE_WHY" "вне_очереди=$FIRST_WHY" "команда=$CMDLINE"
}

wait_event() {  # $1 = где дождались: runner или номер здешнего места
    [ "$waited" -gt "${HEAVY_SLOT_WAIT_EVENT_S:-5}" ] || return 0
    harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-wait ok "секунд=$waited" \
        "команда=$CMDLINE" "мест=$SLOTS" "едет=${REMOTE:-0}" "где=$1"
}

started=$(date +%s)
said=""
ask_at=0
while :; do
    if [ -n "$REMOTE" ] && [ "$(date +%s)" -ge "$ask_at" ] && queue_first '*.r.*'; then
        if run_there "$@"; then
            wait_event runner; place_event runner
            exit "$REMOTE_RC"
        fi
        ask_at=$(( $(date +%s) + REMOTE_ASK_S ))
    fi
    take_slot && break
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
        exec "$@"
    fi
    # Едущий спит на билете едущего: непереносимые впереди ему не помеха.
    [ -z "$REMOTE" ] || queue_first '*.r.*' || true
    wait_turn
done
taken=$(date +%s)
waited=$(( taken - started ))
drop_ticket
leave_remote_line
printf '%s %s %s\n' "$$" "$taken" "$CMDLINE" > "$DIR/$SLOT.who"
# Окно взятия mq пишется при каждом взятии: пересечение с ходом поезда считает разбор, а
# запись только под меткой сместила бы медиану к одному выпуску.
on_queue_slot=""
if [ "$SLOT" = mq ]; then
    on_queue_slot=1
    harness_event heavy-slots scripts/heavy-slot.sh heavy.slot-take ok "место=mq" "выпуск=$RELEASE"
fi
wait_event "$SLOT"
place_event "$SLOT"

export HEAVY_SLOT_HELD=1
# Сигнал обёртке (timeout, kill вызывающего) доходит до команды: без пересылки
# убитая обёртка отпустила бы место, а команда шла бы дальше мимо счёта.
timeout -k 10 "$LIMIT" "$@" {FD}>&- <&0 &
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
