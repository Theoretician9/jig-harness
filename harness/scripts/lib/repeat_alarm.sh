#!/usr/bin/env bash
# shellcheck shell=bash
# Счёт повторов «починил сам»: одна удачная починка — служебное, та же починка раз за
# разом — беда, которую починка не лечит.
#
# Считает сторож, а не разборщик отчётов: журнал под капотом читает только
# report-digest.py, и пока он выключен (DIGEST_ENABLED пуст), повтор не увидел бы никто.
# Порог общий с разборщиком — DIGEST_REPEAT_MAX за сутки.
#
#   verdict=$(repeat_verdict <ключ>)  записать случай; печатает «тихо N», «тревога N»
#                                     или «сказано N» (N — случаев за сутки)
#   repeat_told <ключ>                тревога доставлена: до конца суток повтор молчит
#   repeat_over <ключ>                0 — тревога была, а повторов за сутки уже меньше порога:
#                                     карточку пора гасить; отметка снята
#
# Состояние — $LOG_DIR/повторы/<ключ>.times (эпохи случаев) и <ключ>.told.
REPEAT_WINDOW_SEC=86400

repeat_recent() { # $1 = ключ → число случаев за сутки
    { cat "$LOG_DIR/повторы/$1.times" 2>/dev/null || true; } \
        | awk -v since="$(( $(date +%s) - REPEAT_WINDOW_SEC ))" '$1 >= since { n++ } END { print n + 0 }'
}

repeat_verdict() {
    local dir="$LOG_DIR/повторы" now count
    now=$(date +%s)
    mkdir -p "$dir"
    printf '%s\n' "$now" >> "$dir/$1.times"
    count=$(repeat_recent "$1")
    if [ "$count" -lt "${DIGEST_REPEAT_MAX:-5}" ]; then
        echo "тихо $count"
    elif [ -f "$dir/$1.told" ] && [ $(( now - $(stat -c %Y "$dir/$1.told") )) -lt "$REPEAT_WINDOW_SEC" ]; then
        echo "сказано $count"
    else
        echo "тревога $count"
    fi
}

repeat_told() { : > "$LOG_DIR/повторы/$1.told"; }

repeat_over() {
    [ -f "$LOG_DIR/повторы/$1.told" ] || return 1
    [ "$(repeat_recent "$1")" -lt "${DIGEST_REPEAT_MAX:-5}" ] || return 1
    rm -f "$LOG_DIR/повторы/$1.told" "$LOG_DIR/повторы/$1.times"
}

# bash scripts/lib/repeat_alarm.sh --selftest
if [ "${BASH_SOURCE[0]}" = "$0" ] && [ "${1:-}" = "--selftest" ]; then
    # shellcheck disable=SC1091
    source "$(dirname "$(readlink -f "$0")")/selftest_cases.sh"
    LOG_DIR=$(mktemp -d); trap 'rm -rf "$LOG_DIR"' EXIT
    DIGEST_REPEAT_MAX=3
    case_check "первый и второй случай — тихо" "тихо 1 тихо 2" "$(repeat_verdict a) $(repeat_verdict a)"
    case_check "БОЛЬНОЙ СЛУЧАЙ: порог за сутки — тревога" "тревога 3" "$(repeat_verdict a)"
    case_check "весть не ушла — тревога и на следующем случае" "тревога 4" "$(repeat_verdict a)"
    repeat_told a
    case_check "сказано — повтор молчит" "сказано 5" "$(repeat_verdict a)"
    case_check "повторы ещё в сутках — гасить рано" "рано" "$(repeat_over a && echo пора || echo рано)"
    touch -d '25 hours ago' "$LOG_DIR/повторы/a.told"
    case_check "круг длится вторые сутки — тревога снова" "тревога 6" "$(repeat_verdict a)"
    printf '%s\n' "$(( $(date +%s) - 90000 ))" > "$LOG_DIR/повторы/a.times"
    case_check "сутки без повторов — гасить пора" "пора" "$(repeat_over a && echo пора || echo рано)"
    case_check "погашенное второй раз не гасят" "рано" "$(repeat_over a && echo пора || echo рано)"
    printf '%s\n%s\n' "$(( $(date +%s) - 90000 ))" "$(( $(date +%s) - 90000 ))" > "$LOG_DIR/повторы/b.times"
    case_check "вчерашние случаи не в счёт" "тихо 1" "$(repeat_verdict b)"
    case_check "ключи считаются врозь" "тихо 1" "$(repeat_verdict c)"
    printf 'repeat_alarm: путей %d, неудач %d\n' "$CASES_PATHS" "$CASES_FAILED"
    [ "$CASES_FAILED" -eq 0 ]
    exit
fi
