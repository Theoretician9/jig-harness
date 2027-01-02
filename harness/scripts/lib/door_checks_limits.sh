# shellcheck shell=bash
# door_checks_limits.sh — часть тестового этапа двери (door_checks.sh): пользователь, учётка стенда и пределы наборов из ключей.
# Сама не запускается: её подключает door_checks.sh.

# Префикс — граница между установками на одном docker: уборка сирот и всё прочее
# судят по нему одному.
dchk_prefix() { printf '%s-check-' "$PROJECT_NAME"; }

# root в любой записи: имя, «0», «00» — и в uid, и в gid (1000:0 даёт группу root).
dchk_id_is_root() { [ "$1" = root ] || { [[ $1 =~ ^[0-9]+$ ]] && [ $((10#$1)) = 0 ]; }; }

# Тесты идут не от root: пользователь контейнера — из ключа, пусто — пользователь
# STACK_RUN_AS. Отказ ДО первого вызова docker, словами с именами ключей.
dchk_uid_resolve() {
    local user=${STACK_RUN_AS:-} uid
    if [ -n "${STACK_CHECK_UID:-}" ]; then
        if dchk_id_is_root "${STACK_CHECK_UID%%:*}" || dchk_id_is_root "${STACK_CHECK_UID##*:}"; then
            say "ОШИБКА: проверки: STACK_CHECK_UID «$STACK_CHECK_UID» — uid или gid 0 это root; тесты ветки не идут от него; отказ до docker"
            return 1
        fi
        DCHK_UID=$STACK_CHECK_UID
        return 0
    fi
    if [ -z "$user" ]; then
        say "ОШИБКА: проверки: не заданы STACK_CHECK_UID и STACK_RUN_AS — тесты пошли бы от root контейнера; отказ до docker"
        return 1
    fi
    uid=$(id -u "$user" 2>/dev/null) \
        || { say "ОШИБКА: проверки: STACK_RUN_AS «$user» — такого пользователя нет; задай STACK_CHECK_UID или пользователя; отказ до docker"; return 1; }
    if [ "$uid" = 0 ] || [ "$user" = root ] || [ "$user" = "$(id -un)" ]; then
        say "ОШИБКА: проверки: STACK_RUN_AS «$user» — root или пользователь агента, STACK_CHECK_UID пуст; тесты ветки не должны идти от него; отказ до docker"
        return 1
    fi
    DCHK_UID="$uid:$(id -g "$user")"
}

# Учётка pg стенда — контракт с тестами продукта, как и адреса (STACK_STAND_ENV_PREFIX): тесты
# копии входят в базу своими именем, базой и паролем, и вшитая учётка роняла бы их на входе.
# Слово, которого нет, — умолчание. Пароль — стенда в сети --internal, не секрет продукта, но
# в отказ не печатается: ключ назван, значение нет.
dchk_stand_pg_parse() {
    local word name
    DCHK_PG_USER=app_user; DCHK_PG_DB=app_test; DCHK_PG_PASSWORD=test
    for word in ${STACK_STAND_PG:-}; do
        name=${word%%=*}
        [[ $word =~ ^[a-z]+=[A-Za-z0-9_]+$ ]] \
            || { say "ОШИБКА: проверки: STACK_STAND_PG: слово «$name=…» — нужно имя=значение из букв, цифр и _; отказ до docker"; return 1; }
        case "$name" in
            user) DCHK_PG_USER=${word#*=} ;;
            db) DCHK_PG_DB=${word#*=} ;;
            password) DCHK_PG_PASSWORD=${word#*=} ;;
            *) say "ОШИБКА: проверки: STACK_STAND_PG: незнакомое слово «$name» (известны: user db password); отказ до docker"; return 1 ;;
        esac
    done
}

# Пределы набора: пустой ключ берёт значение из DCHK_LIMITS. Опечатку («2гб») docker
# отверг бы уже после копии кода, а «0» у docker значит «без предела» — отказ до docker.
dchk_limits_ok() {
    local key default kind value pattern
    while read -r key default kind; do
        value=${!key:-}
        if [ -z "$value" ]; then
            [ "$default" != - ] || continue
            value=$default
        fi
        case "$kind" in
            size) pattern='^[0-9]+[kmg]?$' ;;
            int|int0) pattern='^[0-9]+$' ;;
            number) pattern='^[0-9]+(\.[0-9]+)?$' ;;
        esac
        if ! [[ $value =~ $pattern ]] || { [ "$kind" != int0 ] && ! awk -v v="${value%[kmg]}" 'BEGIN {exit !(v > 0)}'; }; then
            say "ОШИБКА: проверки: $key «$value» — нужно число больше 0 (память — с единицей docker: 512m, 2g; тишина — 0 выключает); отказ до docker"
            return 1
        fi
        printf -v "$key" '%s' "$value"
    done <<<"$DCHK_LIMITS"
}

# Переменные машины для шагов (STACK_CHECK_ENV, «ИМЯ=значение …»): режим прогона задаёт машина, а файл
# проверок пишет ветка. DCHK_* — слова двери. В отказе значения нет.
dchk_env_ok() {
    local word
    for word in ${STACK_CHECK_ENV:-}; do
        [[ $word =~ ^[A-Za-z_][A-Za-z0-9_]*= && $word != DCHK_* ]] && continue
        say "ОШИБКА: проверки: STACK_CHECK_ENV: слово «${word%%=*}» — нужно ИМЯ=значение, имя не с DCHK_; отказ до docker"
        return 1
    done
}

# Ключ старше env шага. Дописывается в сам шаг, поэтому входит в хэш памяти: зелёное без переменной
# за прогон с ней не сойдёт, и второй сервер получает её тем же путём.
dchk_env_apply() {  # $1 = JSON набора → он же с переменными машины в env каждого шага
    local -a words
    read -ra words <<<"${STACK_CHECK_ENV:-}"
    jq -c '($ARGS.positional | map(capture("^(?<key>[^=]+)=(?<value>.*)$")) | from_entries) as $machine
        | .steps |= map(.env = ((.env // {}) + $machine))' --args ${words[@]+"${words[@]}"} <<<"$1"
}

dchk_keys_ok() {
    local key missing=""
    for key in PROJECT_NAME PRODUCT_REPO LOG_DIR STACK_CHECKS_FILE STACK_CHECK_MIN_FREE_MB; do
        [ -n "${!key:-}" ] || missing="$missing $key"
    done
    [ -z "$missing" ] || { say "ОШИБКА: проверки: не заданы ключи:$missing — отказ до docker"; return 1; }
    dchk_limits_ok && dchk_env_ok && dchk_remote_keys_ok && dchk_uid_resolve && dchk_stand_pg_parse
}

# Пределы этого набора: поле из файла проверок, нет поля — ключ (умолчания уже в ключах).
dchk_suite_limits() {  # $1 = JSON набора, $2 = начало набора (SECONDS)
    local limit
    limit=$(jq -r .timeout_s <<<"$1")
    DCHK_MEMORY=$(jq -r --arg d "$STACK_CHECK_MEMORY" 'if .memory_g then "\(.memory_g)g" else $d end' <<<"$1")
    DCHK_CPUS=$(jq -r --arg d "$STACK_CHECK_CPUS" '.cpus // $d' <<<"$1")
    DCHK_PIDS=$(jq -r --arg d "$STACK_CHECK_PIDS" '.pids // $d' <<<"$1")
    DCHK_STALL_S=$(jq -r --arg d "$STACK_CHECK_STALL_SEC" '.stall_s // $d' <<<"$1")
    if [ "$DCHK_STALL_S" = 0 ]; then
        DCHK_CEILING=$limit
    elif [ -n "${STACK_CHECK_WALL_MAX_SEC:-}" ]; then
        DCHK_CEILING=$STACK_CHECK_WALL_MAX_SEC
    else
        DCHK_CEILING=$((3 * limit))
        [ "$DCHK_CEILING" -ge "$DEPLOY_CHECK_CEILING_MIN_SEC" ] || DCHK_CEILING=$DEPLOY_CHECK_CEILING_MIN_SEC
        [ "$DCHK_CEILING" -le "$DEPLOY_CHECK_CEILING_MAX_SEC" ] || DCHK_CEILING=$DEPLOY_CHECK_CEILING_MAX_SEC
    fi
    DCHK_DEADLINE=$(($2 + DCHK_CEILING))
}

# Поля набора против потолка машины: превышение — отказ с именами поля и ключа. Ядра не судятся: больше,
# чем есть на машине, docker не даёт сам. Память набора второго сервера — той машины, её делит бюджет
# службы (dchk_api_live_limits), здешняя ей не мера; число процессов судится одинаково.
dchk_ceiling_ok() {  # $1 = JSON набора; код 1 — причина в DCHK_REASON
    local memory pids own remote=false
    own=$(dchk_mem_mb "$STACK_CHECK_MEMORY")
    memory=$(awk -v own="$own" '/^MemTotal:/ {half = int($2 / 2048)} END {print (half > own) ? half : own}' \
        "${DEPLOY_CHECK_MEMINFO:-/proc/meminfo}")
    [ -z "${STACK_CHECK_MEMORY_MAX:-}" ] || memory=$(dchk_mem_mb "$STACK_CHECK_MEMORY_MAX")
    pids=$((10#$STACK_CHECK_PIDS > 4096 ? 10#$STACK_CHECK_PIDS : 4096))
    ! dchk_api_wanted "$(jq -r .name <<<"$1")" || remote=true
    DCHK_REASON=$(jq -r --arg mem "$memory" --arg pids "${STACK_CHECK_PIDS_MAX:-$pids}" --arg own "$DCHK_PIDS" --argjson remote "$remote" '
        def mb: (.[:-1] | tonumber) * {k: 0.0009765625, m: 1, g: 1024}[.[-1:]];
        def over(what; top; key): select(. > top) | "\(what) \(.) выше потолка машины \(top) (ключ \(key)); отказ до docker";
        ($mem | tonumber) as $mem | ($pids | tonumber) as $pids | [.steps[].parts // empty] as $parts
        | [ (.pids // empty | over("pids"; $pids; "STACK_CHECK_PIDS_MAX")),
            ($parts[] | .max_parallel * ($own | tonumber) | over("pids × max_parallel"; $pids; "STACK_CHECK_PIDS_MAX")),
            (select($remote | not) | .memory_g // empty | select(. * 1024 > $mem)
             | "memory_g \(.) выше потолка машины \($mem) МБ (ключ STACK_CHECK_MEMORY_MAX); отказ до docker"),
            (select($remote | not) | $parts[] | .max_parallel * (.memory | mb)
             | over("parts, МБ: memory × max_parallel"; $mem; "STACK_CHECK_MEMORY_MAX")) ]
        | first // empty' <<<"$1") || DCHK_REASON="пределы набора не разобраны"
    [ -z "$DCHK_REASON" ]
}

DOOR_PARTS_READ+=" checks_limits"   # последняя строка части: её ждёт door_parts_whole
