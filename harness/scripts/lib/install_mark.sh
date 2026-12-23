# shellcheck shell=bash
# Метка «идёт установка»: одна строка «<pid установщика> <время его старта> <живая|новая>».
#
# Пока установщик жив, фоновые процессы идут тихо: канал заглушён, обновление только
# сверяется, туннель панели не поднимается (scripts/run-background.sh). Метка судится по
# процессу, а не по наличию файла: прерванная установка не заглушит канал навсегда, а
# время старта не даст принять за установщика чужой процесс с тем же pid. Остановленный
# (Ctrl-Z) и неубранный зомби установкой не считаются, а зависший глушит не дольше
# INSTALL_QUIET_MAX_MIN минут от постановки метки.
# Ставят её оба установщика (USTANOVIT.sh и scripts/install-user.sh).
INSTALL_MARK_NAME="install-running"
INSTALL_QUIET_DEFAULT_MIN=180

install_proc() {  # $1 = pid → «<состояние> <время старта в тиках>»; нет процесса — rc 1
    local stat
    { read -r stat < "/proc/$1/stat"; } 2>/dev/null || return 1
    # Имя процесса в скобках бывает с пробелами: поля считаются после последней «)».
    # shellcheck disable=SC2086
    set -- ${stat##*) }
    printf '%s %s' "$1" "${20}"
}

# Опись раскладки кладёт сама установка, позже метки: если опись уже есть, харнес здесь стоял.
install_mark_set() {  # $1 = каталог состояния, $2 = pid установщика, $3 = каталог проекта
    local proc copy=новая
    proc=$(install_proc "$2") || return 1
    [ ! -s "$3/.layout-manifest" ] || copy=живая
    printf '%s %s %s\n' "$2" "${proc#* }" "$copy" > "$1/$INSTALL_MARK_NAME"
}

install_running() {  # $1 = каталог состояния → rc 0, если установщик из метки ещё работает
    local pid="" started="" copy proc marked limit="${INSTALL_QUIET_MAX_MIN:-}"
    # shellcheck disable=SC2034
    { read -r pid started copy < "$1/$INSTALL_MARK_NAME"; } 2>/dev/null || return 1
    [[ "$pid" =~ ^[0-9]+$ && -n "$started" ]] || return 1
    proc=$(install_proc "$pid") || return 1
    [ "${proc#* }" = "$started" ] || return 1
    case "$proc" in [TtZX]*) return 1 ;; esac
    # Нечисло в арифметике уронило бы обёртку, а с ней все фоновые процессы.
    [[ "$limit" =~ ^(0|[1-9][0-9]{0,5})$ ]] || limit=$INSTALL_QUIET_DEFAULT_MIN
    marked=$(stat -c %Y "$1/$INSTALL_MARK_NAME") || return 1
    [ $(( $(date +%s) - marked )) -lt $(( limit * 60 )) ]
}

# Живая копия: харнес здесь стоял до этой установки (слово метки) или владельцу уже писали.
# Её аварии ждут конца установки в очереди досыла, а тревоги новой копии — след недоделанной
# установки. Журнал, в котором время не разобрать, — живая копия: лишняя весть лучше пропавшей.
install_over_live() {  # $1 = каталог состояния, $2 = журнал исходящих tg_out.jsonl
    local first marked copy=""
    { read -r _ _ copy < "$1/$INSTALL_MARK_NAME"; } 2>/dev/null || return 1
    [ "$copy" != живая ] || return 0
    [ -s "$2" ] || return 1
    marked=$(stat -c %Y "$1/$INSTALL_MARK_NAME" 2>/dev/null) || return 1
    first=$(head -n 1 "$2" | jq -er .ts 2>/dev/null) || first="@0"
    first=$(date -d "$first" +%s 2>/dev/null) || first=0
    [ "$first" -lt "$marked" ]
}
