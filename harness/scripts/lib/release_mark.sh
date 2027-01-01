# shellcheck shell=bash
# release_mark.sh — метка «идёт выпуск» для пула тяжёлых прогонов (heavy-slot.sh).
#
# Пока идёт publish.sh, его потомки берут в пуле свои места (HEAVY_SLOT_RELEASE_SHARE сверх общих):
# владелец ждёт выпуск, а место, отданное помощнику, растягивало ворота на часы.
# Общих мест сама метка не убавляет: ворота выпуска идут на втором сервере, и здешние места стояли бы
# пустыми. Убавляет их вторая метка (release_local) — процесс, чья работа выпуска идёт здесь мимо пула.
#
# Метка — файл «<pid> <время старта pid>», путь — HARNESS_RELEASE_MARK (дверь стенда)
# или $LOG_DIR/heavy-slots/release.mark. Выпуск жив, пока жив процесс с тем же pid
# И тем же временем старта: убитый без уборки выпуск оставляет метку, и его pid
# достаётся новому процессу — без времени старта пул стоял бы за чужим процессом.
# Потомки узнаются по HARNESS_RELEASE_PID, который выпуск экспортирует воротам.

# LOG_DIR даёт konf_zagruzit вызывающего; пустой — отказ, а не угаданный путь.
release_mark_path() {
    printf '%s' "${HARNESS_RELEASE_MARK:-${LOG_DIR:?release_mark: LOG_DIR не задан — konf_zagruzit до вызова}/heavy-slots/release.mark}"
}

# Время старта процесса — поле 22 /proc/<pid>/stat; имя команды (поле 2) бывает с пробелами.
release_pid_start() {  # $1 = pid → время старта; код 1 — процесса нет
    local stat fields
    stat=$(cat "/proc/$1/stat" 2>/dev/null) || return 1
    # После «) » идут поля с 3-го: 22-е — девятнадцатое от нуля.
    read -ra fields <<< "${stat##*) }"
    printf '%s' "${fields[19]:-}"
}

release_mark_take() {  # [$1 = pid выпуска, по умолчанию эта оболочка]
    local pid="${1:-$$}" path start
    path=$(release_mark_path)
    start=$(release_pid_start "$pid") || return 1
    mkdir -p "$(dirname "$path")"
    printf '%s %s\n' "$pid" "$start" > "$path.$pid" && mv -f "$path.$pid" "$path"
    export HARNESS_RELEASE_PID="$pid"
}

release_mark_drop() {  # снимает только свою метку: чужой выпуск дослуживает со своей
    local path pid _
    path=$(release_mark_path)
    read -r pid _ 2>/dev/null < "$path" || return 0
    [ "$pid" = "$$" ] && rm -f "$path"
    return 0
}

release_local() {  # $@ = функция метки: она работает с меткой здешней работы выпуска, а не самого выпуска
    # У каждой работы свой файл: 6г поезда и наборы двери выката идут разом, и общий файл терял бы вторую,
    # когда кончится первая. Подоболочка: HARNESS_RELEASE_PID и путь метки вызывающего остаются прежними.
    (
        path=$(release_mark_path) || exit 1
        for mark in "$path".local-*; do
            [[ $mark != *.local-*.* ]] || continue  # чужая метка ещё пишется
            HARNESS_RELEASE_MARK=$mark
            if release_mark_owner >/dev/null; then
                [ "$1" != release_mark_owner ] || { release_mark_owner; exit; }
            elif [ "$1" = release_mark_take ]; then
                rm -f "$mark"
            fi
        done
        [ "$1" != release_mark_owner ] || exit 1
        HARNESS_RELEASE_MARK="$path.local-${2:-$$}"
        "$@"
    )
}

release_mark_owner() {  # → pid идущего выпуска; код 1 — выпуска нет
    local path pid start
    path=$(release_mark_path)
    read -r pid start 2>/dev/null < "$path" || return 1
    [ -n "$pid" ] && [ "$(release_pid_start "$pid")" = "$start" ] || return 1
    printf '%s' "$pid"
}
