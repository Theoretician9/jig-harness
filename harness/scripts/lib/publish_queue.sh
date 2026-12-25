#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — уборка на выходе и замок очереди слияния на всё время публикации.
# Только функции: доводы, замки хода, самотест и порядок стадий — в точке входа, она же подключает файл.

cleanup_on_exit() {
    local rc=$?
    [ -z "${TYPICAL_BG_PID:-}" ] || typical_background_stop
    if [ "${TRAIN:-0}" = 1 ]; then train_record "${LOG_DIR:-}" "$rc"; fi
    train_slice_tree_remove
    release_train_lock
    release_merge_queue_lock
    drop_queue_yield_sign
    release_mark_drop
    local d
    for d in "${CLEANUP_DIRS[@]}"; do rm -rf "$d"; done
}

take_merge_queue_lock() { # $1=каталог журнала $2=предел ожидания, с → 0 взят, 1 отказ
    local otvet stroka
    # stderr держателя — в ту же трубу: чужой поток вывода он держал бы открытым, пока жив.
    coproc QUEUE_LOCK { exec python3 -I "$SCRIPTS_REAL/lib/queue_lock.py" hold "$1" "$2" 2>&1; }
    # bash снимает имена coproc, когда держатель выходит: номер и pid — в свои переменные.
    otvet=${QUEUE_LOCK[0]}
    QUEUE_LOCK_HOLDER=$QUEUE_LOCK_PID
    while read -r -u "$otvet" stroka; do
        case "$stroka" in
            взят) drop_queue_yield_sign; say "замок очереди слияния взят: слияния ждут конца публикации"; return 0 ;;
            занято) QUEUE_YIELD_SIGN="$1/merge-queue/выпуск-ждёт"; mkdir -p "$1/merge-queue"
                    echo "$BASHPID $(date +%s)" > "$QUEUE_YIELD_SIGN"
                    say "очередь слияния занята, жду до $2 с — знак «выпуск ждёт» положен…" ;;
            *) say "$stroka" ;;
        esac
    done
    drop_queue_yield_sign
    QUEUE_LOCK_HOLDER=""
    return 1
}

drop_queue_yield_sign() {
    [ -n "$QUEUE_YIELD_SIGN" ] && rm -f "$QUEUE_YIELD_SIGN"
    QUEUE_YIELD_SIGN=""
}

# Отпускает сразу, не дожидаясь закрытия трубы на выходе оболочки.
release_merge_queue_lock() {
    [ -n "$QUEUE_LOCK_HOLDER" ] || return 0
    kill "$QUEUE_LOCK_HOLDER" 2>/dev/null
    wait "$QUEUE_LOCK_HOLDER" 2>/dev/null
    QUEUE_LOCK_HOLDER=""
}
