# shellcheck shell=bash
# door_checks.sh — тестовый этап двери выката: наборы ветки идут в одноразовых
# контейнерах без сети, с потолками памяти, времени и процессов; итог ложится
# запиской deploy.checks в журнал deploy-checks.
#
#   source scripts/lib/door_checks.sh
#   door_checks_run    <sha> <ветка> [<образ>:<sha12>]   прогнать наборы, записать записку
#   door_checks_cached <sha> <ветка> [<образ>:<sha12>]   записка success есть — не гонять
#
# Зависимости: функция say (ставит зовущий), git -C "$PRODUCT_REPO", соседние
# server_checks.py и events.sh. Ключи: PROJECT_NAME PRODUCT_REPO LOG_DIR
# STACK_CHECKS_FILE STACK_CHECKS_ONLY STACK_CHECK_MIN_FREE_MB STACK_CHECK_UID
# STACK_RUN_AS STACK_STAND_IMAGES («pg=<образ> redis=<образ>») STACK_STAND_ENV_PREFIX
# STACK_STAND_PG («user=<имя> db=<база> password=<пароль>»), STACK_REMOTE_API_SUITES / STACK_REMOTE_API_CLIENT /
# STACK_REMOTE_API_CONCURRENT (наборы второго сервера), STACK_CHECK_FAST_FIRST, STACK_CHECK_HOLD_SLOTS;
# пределы набора — DCHK_LIMITS ниже.
#
# Записка tests=success — единственное, чему верит выкат на прод, поэтому «не
# отработало» (установка, таймаут, память, отказ docker) всегда error, а не failure:
# по такому прогону о коде судить нельзя. Контейнеры, сети и образы стенда — только
# по именам с префиксом этой установки.
#
# Два вида набора. С полем image (артефакт этапа B или готовый образ): тесты идут
# на том образе, что едет, сети нет с самого run, установки нет. Без поля: ОДИН
# контейнер образа base — старт с сетью, установка через exec, затем отключение
# сети, затем шаги через exec; ни build, ни кэша образа. Образ набора снимается (commit) только
# для шага с parts и убирается с набором.

DCHK_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
DOOR_CHECKS_PY="${HARNESS_SERVER_CHECKS_PY:-$DCHK_DIR/server_checks.py}"
# Пределы набора — ключи harness.conf: машины копий разные, и вшитый предел ронял
# набор по памяти или душил прод. Умолчания — здесь, а не в образце конфига: конфиг
# копии новых ключей при обновлении не получает, и пустой ключ дал бы docker run
# --memory "". Строка: ключ, значение при пустом ключе («-» — предел выключен), вид.
# Поле набора в файле проверок (memory_g, cpus, pids, stall_s) старше ключа: ключ — предел
# машины по умолчанию, а тяжёлый набор знает свою меру сам (dchk_suite_limits).
# Файл проверок пишет ветка, поэтому поле выше потолка машины — отказ (dchk_ceiling_ok): MEMORY_MAX, пусто —
# половина памяти машины, PIDS_MAX, пусто — 4096; оба умолчания не ниже ключа предела.
# LOG_MAX_MB — журнал набора: вывод тестов ложится на диск хоста, а его объём решает ветка.
# PIDS держит форк-бомбу кода ветки; CPU_SHARES 256 против 1024 боевых служб уступает
# им процессор. STALL_SEC 0 — тишина не судится, стена набора — его timeout_s. Судится —
# стена STACK_CHECK_WALL_MAX_SEC, а без ключа 3×timeout_s между DEPLOY_CHECK_CEILING_MIN_SEC
# (короткий timeout_s при живом журнале не срок казни) и DEPLOY_CHECK_CEILING_MAX_SEC (timeout_s
# пишет ветка: болтливый набор держал бы лок проверок без конца). Умолчания границ равны, то есть
# стена — 14400 с; длиннее её делает копия своим ключом MAX.
# RETRY_FAILED — порог повтора упавших тестов внутри прогона pytest (больше упавших — уже не
# флейк); 0 — повтора нет: он красит красное зелёным, и включать его — выбор копии.
# MIN_FREE_GB — свободный диск до старта набора; пусто — не мерить.
# Ожидание нагрузки по умолчанию выключено: у копии с вечно занятым хостом оно
# превратило бы медленный выкат в отказ.
DCHK_LIMITS="STACK_CHECK_MEMORY 2g size
STACK_CHECK_CPUS 2 number
STACK_CHECK_PIDS 512 int
STACK_CHECK_MEMORY_MAX - size
STACK_CHECK_PIDS_MAX - int
STACK_CHECK_LOG_MAX_MB 1024 int
STACK_CHECK_CPU_SHARES 256 int
STACK_CHECK_IO_WEIGHT - int
STACK_CHECK_NICE 10 int
STACK_CHECK_STALL_SEC 900 int0
STACK_CHECK_WALL_MAX_SEC - int
DEPLOY_CHECK_CEILING_MIN_SEC 14400 int
DEPLOY_CHECK_CEILING_MAX_SEC 14400 int
STACK_CHECK_RETRY_FAILED 0 int0
STACK_CHECK_MIN_FREE_GB - int0
STACK_CHECK_LOAD_MAX_PER_CPU - number
STACK_CHECK_LOAD_WAIT_SEC 600 int
STACK_CHECK_PARALLEL 1 int"
# Рост процессорного времени контейнера за окно опроса (10 с), который считается работой: фоновая
# мелочь контейнера и запасной опрос через docker exec тоже тратят процессор и сбрасывали бы тишину.
DCHK_BUSY_USEC=200000
# Хронический флейк: один и тот же тест флейкует в стольких запусках набора подряд
# (по flaky-runs.jsonl) — набор красный, пока флейк не разобран. Ключ набора
# flaky_runs перекрывает; 0 — не судить.
DOOR_CHECKS_FLAKY_RUNS=3

# shellcheck disable=SC1091
source "$DCHK_DIR/events.sh"
# shellcheck disable=SC1091
source "$DCHK_DIR/release_mark.sh"

DCHK_SHA=""
DCHK_ID=""
DCHK_PREFIX=""
DCHK_UID=""
DCHK_COPY=""
DCHK_UPLOAD=""        # копия для второго сервера: контейнерам не монтируется, подменить её нечем
DCHK_WORK_ROOT=""
DCHK_LOG_ROOT=""
DCHK_CONT=""          # контейнер набора, пока он жив (своя у подоболочки набора)
DCHK_RESULTS_DIR=""   # итоги наборов файлами: подоболочки не пишут в глобали родителя
DCHK_STAND_NET=""     # имя сети стенда, пока он поднят; пусто — стенда нет
DCHK_MEM_NOW=0
DCHK_MEM_MIN=""
DCHK_LOAD_MAX=0
DCHK_LOG_SIZE=0       # размер журнала набора и процессорное время контейнеров в прошлом окне
DCHK_CPU_USEC=0
DCHK_MOVED=0          # SECONDS последнего хода набора
DCHK_REASON=""
DCHK_RESULT=error
DCHK_PASSED=0
DCHK_SKIPPED=0
DCHK_RESULTS="[]"
DCHK_JOBS=()          # pid подоболочек наборов: уборка гасит их до снятия docker прогона
DCHK_LOCAL=()         # из них местные, что ещё идут: пока есть хоть один, держится метка выпуска
DCHK_RETRY_HOST=""    # каталог плагина повтора и записей, монтируется в /dchk
DCHK_RETRY_MAX=0
DCHK_FLAKY="[]"       # флейки набора: [{step, tests}]
DCHK_REMEMBERED="[]"  # шаги набора, взятые из памяти: [{step, ts}]
DCHK_TESTS=""
DCHK_SUITE_KEY=""     # ключ памяти набора; пусто — памяти нет
DCHK_MEMO_STEPS=false # брать ли шаги из памяти (dchk_suite_body)
DCHK_LAST_FULL=""     # день последнего полного прогона набора; пусто — шагам не подаётся
DCHK_PG_USER=app_user
DCHK_PG_DB=app_test
DCHK_PG_PASSWORD=test
DCHK_HALT=""          # флаг остановки (только при dchk_concurrent): первый красный любого вида его ставит
DCHK_HALTED=0         # набор снят по флагу остановки: в записку не идёт, как не начатый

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

dchk_keys_ok() {
    local key missing=""
    for key in PROJECT_NAME PRODUCT_REPO LOG_DIR STACK_CHECKS_FILE STACK_CHECK_MIN_FREE_MB; do
        [ -n "${!key:-}" ] || missing="$missing $key"
    done
    [ -z "$missing" ] || { say "ОШИБКА: проверки: не заданы ключи:$missing — отказ до docker"; return 1; }
    dchk_limits_ok && dchk_remote_keys_ok && dchk_uid_resolve && dchk_stand_pg_parse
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

# Уборка прогона — по имени: наборы идут в подоболочках, и их DCHK_CONT и стенды родителю
# не видны. Подоболочки сперва гасятся: каждая по TERM убирает своё (dchk_chain), в том числе
# задание второго сервера и образ частей, которых по имени контейнера не найти.
dchk_cleanup() {
    [ "${#DCHK_JOBS[@]}" = 0 ] || { kill "${DCHK_JOBS[@]}" 2>/dev/null; wait "${DCHK_JOBS[@]}" 2>/dev/null; }
    DCHK_JOBS=()
    dchk_remove_run
    dchk_mark_drop
    # Рядом с копией — итоги, флаг остановки, спеки и каталоги частей: все с её именем.
    [ -z "$DCHK_COPY" ] || rm -rf "$DCHK_COPY" "$DCHK_COPY".*
    DCHK_COPY=""
}

dchk_remove_run() {
    local own="$DCHK_PREFIX$DCHK_ID-" name
    [ -n "$DCHK_ID" ] || return 0
    while IFS= read -r name; do
        case "$name" in "$own"*) docker rm -f "$name" >/dev/null 2>&1 </dev/null 6>&- || true ;; esac
    done < <(docker ps -a --format '{{.Names}}' </dev/null 6>&- 2>/dev/null)
    while IFS= read -r name; do
        case "$name" in "$own"*) docker network rm "$name" >/dev/null 2>&1 </dev/null 6>&- || true ;; esac
    done < <(docker network ls --format '{{.Name}}' </dev/null 6>&- 2>/dev/null)
}

# Стенд pg-redis: сеть --internal не пускает код ветки наружу, потолки памяти нужны,
# потому что сервер переподписан. Убирается по точным именам с меткой прогона.
# Алиас redis зовётся stand-kv: предохранитель тестов продукта считает боевым любой
# адрес с подстрокой «redis».
dchk_stand_down() {
    [ -n "$DCHK_STAND_NET" ] || return 0
    docker rm -f "$DCHK_STAND_NET-pg" "$DCHK_STAND_NET-redis" >/dev/null 2>&1 || true
    docker network rm "$DCHK_STAND_NET" >/dev/null 2>&1 || true
    DCHK_STAND_NET=""
}

# kill -9 двери оставляет стенд: trap не срабатывает. Под checks.lock этой установки
# чужого живого стенда с её префиксом быть не может, поэтому всё с префиксом, кроме
# своего, осиротело; стенд другой установки несёт другой префикс. Имена без
# -pg/-redis (контейнеры наборов) не трогаем.
dchk_sweep_orphans() {
    local prefix=$DCHK_PREFIX name
    while IFS= read -r name; do
        case "$name" in
            "$prefix"*-pg|"$prefix"*-redis) ;;
            # Контейнеры частей и соло живут, пока идут тесты, а не по sleep набора: сами не умирают.
            "$prefix"*) [[ $name =~ -(p[0-9]+|s[0-9]+-[0-9]+)$ ]] || continue ;;
            *) continue ;;
        esac
        case "$name" in "$prefix$DCHK_ID-"*) continue ;; esac
        docker rm -f "$name" >/dev/null 2>&1 </dev/null 6>&- && say "убран осиротевший стенд: $name"
    done < <(docker ps -a --format '{{.Names}}' </dev/null 6>&- 2>/dev/null)
    while IFS= read -r name; do
        case "$name" in "$prefix"*) ;; *) continue ;; esac
        case "$name" in "$prefix$DCHK_ID-"*) continue ;; esac
        docker network rm "$name" >/dev/null 2>&1 </dev/null 6>&- && say "убран осиротевший стенд: $name"
    done < <(docker network ls --format '{{.Name}}' </dev/null 6>&- 2>/dev/null)
    return 0
}

# Образ службы стенда из STACK_STAND_IMAGES («pg=<образ> redis=<образ>»); нет — отказ.
dchk_stand_image() {  # $1 = pg|redis
    local word
    for word in ${STACK_STAND_IMAGES:-}; do
        case "$word" in "$1="?*) printf '%s' "${word#*=}"; return 0 ;; esac
    done
    return 1
}

# Поднять стенд; при отказе — DCHK_REASON «стенд не поднялся: …», уборка сделана.
# Срок готовности Postgres: DEPLOY_CHECK_STAND_WAIT_SEC (штатно 120 с). Сеть стенда
# зовётся как контейнер набора: у наборов, идущих разом, стенды свои.
dchk_stand_up() {  # $1 = лог
    local net="$DCHK_CONT" deadline pg_image redis_image
    pg_image=$(dchk_stand_image pg) || { DCHK_REASON="стенд не поднялся: в STACK_STAND_IMAGES нет образа pg"; return 1; }
    redis_image=$(dchk_stand_image redis) || { DCHK_REASON="стенд не поднялся: в STACK_STAND_IMAGES нет образа redis"; return 1; }
    DCHK_STAND_NET="$net"  # сразу: отказ на полпути убирает то, что успело встать
    if ! docker network create --internal "$net" >>"$1" 2>&1 </dev/null 6>&-; then
        DCHK_REASON="стенд не поднялся: сеть не создана"
        if grep -q "address pool" "$1" 2>/dev/null; then
            DCHK_REASON="стенд не поднялся: у docker кончились адреса сетей (сетей $(docker network ls -q 2>/dev/null </dev/null 6>&- | wc -l)), пустые — docker network ls"
        fi
    elif ! docker run -d --name "$net-pg" --memory 512m --memory-swap 512m --network "$net" --network-alias pg \
            -e "POSTGRES_USER=$DCHK_PG_USER" -e "POSTGRES_PASSWORD=$DCHK_PG_PASSWORD" -e "POSTGRES_DB=$DCHK_PG_DB" \
            "$pg_image" >>"$1" 2>&1 </dev/null 6>&-; then
        DCHK_REASON="стенд не поднялся: postgres не запущен"
    elif ! docker run -d --name "$net-redis" --memory 128m --memory-swap 128m --network "$net" --network-alias stand-kv \
            "$redis_image" >>"$1" 2>&1 </dev/null 6>&-; then
        DCHK_REASON="стенд не поднялся: redis не запущен"
    else
        # Срок считается от старта служб: запуск контейнеров сам занимает секунды.
        deadline=$((SECONDS + ${DEPLOY_CHECK_STAND_WAIT_SEC:-120}))
        # -h 127.0.0.1: временный сервер initdb слушает только unix-сокет, и без -h
        # pg_isready даёт ложное «готов» до настоящего старта. Потолок на сам exec:
        # зависший docker иначе съел бы срок ожидания целиком.
        until timeout "${DEPLOY_CHECK_STAND_EXEC_SEC:-10}" docker exec "$net-pg" pg_isready -h 127.0.0.1 -U "$DCHK_PG_USER" -d "$DCHK_PG_DB" >>"$1" 2>&1 </dev/null 6>&-; do
            if [ "$SECONDS" -ge "$deadline" ]; then
                DCHK_REASON="стенд не поднялся: postgres не готов за ${DEPLOY_CHECK_STAND_WAIT_SEC:-120} с"
                break
            fi
            sleep 1
        done
    fi
    [ -n "$DCHK_REASON" ] || return 0
    dchk_stand_down
    return 1
}

# Один замер: свободная память и нагрузка; минимум и максимум идут в записку.
dchk_sample() {
    local load
    DCHK_MEM_NOW=$(awk '/^MemAvailable:/ {printf "%d", $2 / 1024}' "${DEPLOY_CHECK_MEMINFO:-/proc/meminfo}")
    DCHK_MEM_NOW=${DCHK_MEM_NOW:-0}
    if [ -z "$DCHK_MEM_MIN" ] || [ "$DCHK_MEM_NOW" -lt "$DCHK_MEM_MIN" ]; then DCHK_MEM_MIN=$DCHK_MEM_NOW; fi
    load=$(cut -d' ' -f1 "${DEPLOY_CHECK_LOADAVG:-/proc/loadavg}")
    DCHK_LOAD_MAX=$(awk -v a="$DCHK_LOAD_MAX" -v b="$load" 'BEGIN {print (b > a) ? b : a}')
}

# Пятиминутная нагрузка на ядро не выше STACK_CHECK_LOAD_MAX_PER_CPU; порог пуст — не
# судится. Пятиминутная, как LOAD_MAX_PER_CPU сторожа машины: минутную дёргает одна
# сборка. DCHK_LOAD_NOW — для слов отказа.
dchk_host_load_ok() {
    [ -n "${STACK_CHECK_LOAD_MAX_PER_CPU:-}" ] || return 0
    DCHK_LOAD_NOW=$(cut -d' ' -f2 "${DEPLOY_CHECK_LOADAVG:-/proc/loadavg}")
    awk -v load5="$DCHK_LOAD_NOW" -v cpus="$(nproc)" -v max="$STACK_CHECK_LOAD_MAX_PER_CPU" \
        'BEGIN {exit !(load5 / cpus <= max)}'
}

# Ключи нагрузки судит и дверь без файла проверок: она ждёт хост перед сборкой и тегом,
# и «2,0» в пороге иначе молча выключало бы ожидание. Пустой срок получает умолчание.
dchk_load_keys_ok() { DCHK_LIMITS=$(grep '^STACK_CHECK_LOAD_' <<<"$DCHK_LIMITS") dchk_limits_ok; }

# Набор ждёт память и нагрузку, каждую своим сроком: на перегруженном хосте он отнял
# бы процессор у прода и сам упал бы по времени, ничего не сказав о коде.
dchk_wait_host() {
    local mem_deadline=$((SECONDS + ${DEPLOY_CHECK_MEM_WAIT_SEC:-600}))
    local load_deadline=$((SECONDS + STACK_CHECK_LOAD_WAIT_SEC))
    while :; do
        dchk_sample
        if [ "$DCHK_MEM_NOW" -lt "$STACK_CHECK_MIN_FREE_MB" ]; then
            [ "$SECONDS" -lt "$mem_deadline" ] \
                || { DCHK_REASON="доступно $DCHK_MEM_NOW МБ, нужно $STACK_CHECK_MIN_FREE_MB"; return 1; }
        elif ! dchk_host_load_ok; then
            [ "$SECONDS" -lt "$load_deadline" ] \
                || { DCHK_REASON="хост перегружен: load5 $DCHK_LOAD_NOW на $(nproc) ядер при пороге $STACK_CHECK_LOAD_MAX_PER_CPU на ядро, ждал $STACK_CHECK_LOAD_WAIT_SEC с"; return 1; }
        else
            return 0
        fi
        sleep 1
    done
}

# Шёл ли набор за окно опроса: вырос журнал или процессорное время контейнеров. Процессор
# читается, только когда журнал молчит: вызов docker под нагрузкой хоста стоит секунды. Первое
# чтение (DCHK_CPU_USEC=0) засчитывается ходом — это просто начало. Размер, а не mtime: mtime
# секундный, и его двигает пустая запись.
dchk_progressed() {  # $1 = лог набора
    local size cpu grew=1
    size=$(stat -c %s "$1")
    if [ "$size" != "$DCHK_LOG_SIZE" ]; then DCHK_LOG_SIZE=$size; return 0; fi
    cpu=$(dchk_cpu_usec)
    [ $((cpu - DCHK_CPU_USEC)) -lt "$DCHK_BUSY_USEC" ] || grew=0
    DCHK_CPU_USEC=$cpu
    return "$grew"
}

# Тишина: дольше DCHK_STALL_S не растут ни журнал, ни процессорное время — буферизованный вывод
# pytest и go test молчит, работая, а настоящее зависание не тратит ни того, ни другого. Набор
# на втором сервере своего контейнера здесь не имеет, и его судит один журнал.
dchk_judge_silence() {  # $1 = лог набора
    [ "$DCHK_STALL_S" != 0 ] || return 0
    if dchk_progressed "$1"; then
        DCHK_MOVED=$SECONDS
    elif [ $((SECONDS - DCHK_MOVED)) -ge "$DCHK_STALL_S" ]; then
        DCHK_REASON="завис: нет движения, тишина журнала и процессора $((SECONDS - DCHK_MOVED)) с при пределе $DCHK_STALL_S с (stall_s набора или ключ STACK_CHECK_STALL_SEC)"
    fi
}

dchk_watch_start() {  # $1 = лог набора
    DCHK_LOG_SIZE=$(stat -c %s "$1"); DCHK_CPU_USEC=0; DCHK_MOVED=$SECONDS
}

# Вывод набора (и список частей от collect) дорос до предела — причина и код 0.
dchk_log_full() {  # $1 = журнал набора
    local mb
    mb=$(stat -c %s "$1" ${DCHK_PARTS_DIR:+"$DCHK_PARTS_DIR/collect.out"} 2>/dev/null \
        | awk '{n += $1} END {printf "%d", n / 1048576}')
    [ "$mb" -ge "$STACK_CHECK_LOG_MAX_MB" ] || return 1
    DCHK_REASON="журнал набора дорос до $mb МБ при пределе $STACK_CHECK_LOG_MAX_MB МБ (ключ STACK_CHECK_LOG_MAX_MB)"
}

# Тик присмотра (раз в секунду) — один для местного набора, его частей и задания второго сервера. Память:
# опрос раз в 10 с — порог «до набора» не ловит набор, раздувшийся на ходу; ниже половины порога
# контейнеры снимаются, соседям память нужнее (второй сервер меряет свою сам). Тишина — раз в
# DEPLOY_CHECK_STALL_POLL_SEC; живой прогон не трогаем. Потолок — на
# случай набора, что пишет вечно. Причина поставлена → контейнеры сняты, код 1.
dchk_guard() {  # $1 = журнал набора, $2 = номер тика
    if [ "$SECONDS" -ge "$DCHK_DEADLINE" ]; then
        DCHK_REASON="потолок безопасности $(((DCHK_CEILING + 59) / 60)) мин ($DCHK_CEILING с: ключ STACK_CHECK_WALL_MAX_SEC, без него 3×timeout_s, не ниже $DEPLOY_CHECK_CEILING_MIN_SEC; тишина 0 — timeout_s)"
    elif ! dchk_log_full "$1" && ! dchk_halt_seen; then
        if [ -n "$DCHK_CONT" ] && [ $(($2 % 10)) -eq 0 ]; then
            dchk_sample
            if [ "$DCHK_MEM_NOW" -lt $((STACK_CHECK_MIN_FREE_MB / 2)) ]; then
                DCHK_REASON="снят по памяти: доступно $DCHK_MEM_NOW МБ при пороге $STACK_CHECK_MIN_FREE_MB"
            fi
        fi
        [ -n "$DCHK_REASON" ] || [ $(($2 % ${DEPLOY_CHECK_STALL_POLL_SEC:-10})) -ne 0 ] || dchk_judge_silence "$1"
    fi
    [ -n "$DCHK_REASON" ] || return 0
    [ -z "$DCHK_CONT" ] || dchk_remove_conts
    return 1
}

# Соседний набор (другого вида) уже красный: этот снимается — итог прогона известен.
dchk_halt_seen() {
    [ -n "$DCHK_HALT" ] && [ -e "$DCHK_HALT" ] || return 1
    DCHK_REASON="остановлен: красный соседний набор"; DCHK_HALTED=1
}

# Присмотр за клиентом (docker или API второго сервера): пока он жив — тики присмотра.
dchk_supervise() {  # $1 = pid клиента, $2 = журнал набора
    local ticks=0
    dchk_watch_start "$2"
    while kill -0 "$1" 2>/dev/null; do
        sleep 1
        ticks=$((ticks + 1))
        dchk_guard "$2" "$ticks" || return 0
    done
}

# Код клиента → слово: 0 — passed; таймаут и отказ docker — error; прочее — failed.
dchk_step_word() {  # $1 = код
    case "$1" in
        0) echo passed ;;
        124|125|126|127|137) echo error ;;
        *) echo failed ;;
    esac
}

# Команда под присмотром (тишина, потолок, память). Метка движения в dchk_supervise стартует с каждой
# команды: пауза между шагами — не тишина. timeout здесь — последняя страховка за потолком (остаток +
# 30 с + 30 с на -k), если присмотр сам не отработал. fd 6 (лок) закрыт для команды: пережившее нас
# дитя не должно держать лок.
dchk_watched() {  # $1 = куда stdout, $2 = журнал (stderr и присмотр), $3.. = команда
    local out=$1 log=$2 rc=0 pid left=$((DCHK_DEADLINE - SECONDS))
    shift 2
    [ "$left" -gt 1 ] || left=1
    timeout -k 30 "$((left + 30))" "$@" >>"$out" 2>>"$log" </dev/null 6>&- &
    pid=$!
    dchk_supervise "$pid" "$log"
    wait "$pid" || rc=$?
    [ -z "$DCHK_REASON" ] || return 125
    return "$rc"
}

# Файл $2 cgroup контейнера $1 — с хоста, драйвер cgroup systemd или cgroupfs: docker exec тратит
# процессор того же контейнера, и под нагрузкой хоста опрос сам обнулял бы тишину. Иная раскладка
# (rootless, дверь в контейнере) — через exec.
dchk_cgroup_file() {
    local id dir root=${DEPLOY_CHECK_CGROUP_ROOT:-/sys/fs/cgroup}
    id=$(timeout 10 docker inspect --format '{{.Id}}' "$1" 2>/dev/null </dev/null 6>&-) || id=""
    for dir in "system.slice/docker-$id.scope" "docker/$id"; do
        [ -z "$id" ] || ! cat "$root/$dir/$2" 2>/dev/null || return 0
    done
    timeout 10 docker exec "$1" cat "/sys/fs/cgroup/$2" 2>/dev/null </dev/null 6>&-
}

# Поле $2 файла $3 cgroup контейнера $1; нет файла (cgroup v1) или контейнера — 0.
dchk_cgroup_field() {
    dchk_cgroup_file "$1" "$3" \
        | awk -v f="$2" '$1 == f {n = $2} END {print n + 0}'
}
dchk_oom_count() { dchk_cgroup_field "$DCHK_CONT" oom_kill memory.events; }

# Процессорное время набора: его контейнер и идущие части — при частях сам он простаивает.
dchk_cpu_usec() {
    local name sum=0
    [ -n "$DCHK_CONT" ] || { echo 0; return 0; }
    for name in "$DCHK_CONT" $(dchk_part_conts); do
        sum=$((sum + $(dchk_cgroup_field "$name" usage_usec cpu.stat)))
    done
    echo "$sum"
}

# Код 137 — KILL. Под docker exec ядро по памяти убивает процесс шага, а не init контейнера,
# и State.OOMKilled молчит; вырос счётчик oom_kill — значит, предел памяти.
dchk_exec() {  # $1 каталог, $2 команда, $3 лог, $4.. = -e KEY=VAL
    local dir=$1 cmd=$2 log=$3 rc=0 oom_before
    shift 3
    oom_before=$(dchk_oom_count)
    dchk_watched "$log" "$log" docker exec -w "/w/$dir" "$@" "$DCHK_CONT" sh -c "$cmd" || rc=$?
    if [ "$rc" = 137 ]; then
        if [ "$(dchk_oom_count)" -gt "$oom_before" ]; then
            DCHK_REASON="снят ядром по памяти (OOM) при пределе $DCHK_MEMORY (memory_g набора или ключ STACK_CHECK_MEMORY)"
        else
            DCHK_REASON="убит сигналом KILL (код 137), счётчик OOM контейнера не вырос"
        fi
    fi
    return "$rc"
}

# Контейнеры набора идут без повышения прав (dchk_box_args). Слова sudo об этом — не итог кода:
# команда не исполнилась. Строки su тут нет: «must be suid» busybox пишет и без запрета. Судится и при коде 0: шаг мог отказ проглотить. Образец — начало строки
# самой программы: те же слова внутри теста красного и зелёного не меняют.
DCHK_DENIED='^sudo: .*no new privileges|^sudo: .*must be owned by uid 0 and have the setuid bit set'
dchk_denied() {  # $1 = журнал, $2 = его размер до команды; код 0 — причина в DCHK_REASON
    local line
    [ -z "$DCHK_REASON" ] || return 1
    line=$(tail -c "+$(($2 + 1))" "$1" | grep -aE "$DCHK_DENIED" | head -1) || true
    [ -n "$line" ] || return 1
    DCHK_REASON="набору не хватило прав: «${line:0:200}»; контейнер идёт без повышения прав (no-new-privileges, cap-drop ALL) — нужное от root собрать в образ набора"
}

# Красному шагу с отказом ядра — подсказка, итог прежний: такой отказ бывает и у честного теста.
dchk_denied_hint() {  # $1 = журнал, $2 = его размер до команды, $3 = слово «шаг n» или «установка»
    [ -z "$DCHK_REASON" ] || return 0
    tail -c "+$(($2 + 1))" "$1" | grep -aci 'operation not permitted' >/dev/null || return 0
    say "$3: в выводе «Operation not permitted» — контейнер идёт без повышения прав и возможностей ядра (cap-drop ALL)"
}

# Контейнер набора: сеть $3 (пусто — сеть по умолчанию, bridge). Живёт не дольше
# потолка безопасности набора ($5) плюс запас: брошенный обрывом двери, он умирает сам.
# Пределы — dchk_suite_limits; своп равен памяти — свопа нет.
# Стена $4 — только на сам `docker run -d` (запуск, не набор).
dchk_start() {  # $1 имя, $2 образ, $3 сеть, $4 стена на запуск, $5 потолок набора, $6 лог, $7 pull never|пусто
    local -a net=() pull=()
    [ -z "$3" ] || net=(--network "$3")
    [ -z "$7" ] || pull=(--pull never)
    dchk_box_args
    timeout -k 30 "$4" docker run -d --init --name "$1" \
        --memory "$DCHK_MEMORY" --memory-swap "$DCHK_MEMORY" --cpus "$DCHK_CPUS" \
        --pids-limit "$DCHK_PIDS" --user "$DCHK_UID" "${DCHK_BOX[@]}" \
        ${net[@]+"${net[@]}"} ${pull[@]+"${pull[@]}"} \
        -w /w "$2" sleep "$(($5 + 120))" >>"$6" 2>&1 </dev/null 6>&-
}

# Общее у контейнеров набора и частей. Права: образ выбирает ветка, и suid-файл в нём дал бы ей root
# вопреки --user. Каталоги: копия кода и — при повторе — плагин на чтение, а записи отдельной точкой
# монтирования: её, в отличие от подкаталога, изнутри не заменить ссылкой на каталог хоста.
# Уступчивость боевым службам: вес диска пуст — не ставится, на cgroup v2 без планировщика BFQ docker
# отвергает --blkio-weight.
dchk_box_args() {
    DCHK_BOX=(--security-opt no-new-privileges --cap-drop ALL --cpu-shares "$STACK_CHECK_CPU_SHARES" -v "$DCHK_COPY:/w")
    [ -z "${STACK_CHECK_IO_WEIGHT:-}" ] || DCHK_BOX+=(--blkio-weight "$STACK_CHECK_IO_WEIGHT")
    [ -z "$DCHK_RETRY_HOST" ] || DCHK_BOX+=(-v "$DCHK_RETRY_HOST:/dchk:ro" -v "$DCHK_RETRY_HOST/rec:/dchk/rec")
}

# Установка идёт С сетью (ей нужны пакеты) и исполняет install из ветки — поэтому
# только здесь, внутри этапа проверки, под потолком процессов контейнера.
dchk_install() {  # $1 = JSON набора, $2 = лог
    local rc=0 before
    before=$(stat -c %s "$2")
    dchk_exec . "$(jq -r .install <<<"$1")" "$2" || rc=$?
    ! dchk_denied "$2" "$before" || return 1
    [ "$rc" = 0 ] || { dchk_denied_hint "$2" "$before" установка; DCHK_REASON="${DCHK_REASON:-установка не прошла (код $rc)}"; }
    return "$rc"
}

# Плагин повтора и каталог записей — одна временная папка (монтирует dchk_box_args). Порога нет (0) — плагин не подключается, шаг идёт как раньше.
dchk_retry_setup() {  # $1 = JSON набора
    DCHK_RETRY_MAX=$(jq -r ".retry_failed // ${STACK_CHECK_RETRY_FAILED:-0}" <<<"$1")
    DCHK_RETRY_HOST=""
    [ "$DCHK_RETRY_MAX" -gt 0 ] || return 0
    DCHK_RETRY_HOST=$(mktemp -d "${TMPDIR:-/tmp}/dchk-retry.XXXXXX") || { DCHK_RETRY_MAX=0; DCHK_RETRY_HOST=""; return 0; }
    mkdir "$DCHK_RETRY_HOST/rec"
    cp "$DCHK_DIR/door_checks_retry.py" "$DCHK_RETRY_HOST/"
    chmod 755 "$DCHK_RETRY_HOST"
    chmod 777 "$DCHK_RETRY_HOST/rec"  # не-уязвимость: пишет пользователь контейнера, хосту чужой; чтение записей ссылкам не верит
}

# Окружение шага для плагина; значения из env шага дополняются, не теряются. Но
# PYTHONPATH/PYTEST_ADDOPTS из ENV образа перезаписываются, а шаг, ставящий
# PYTHONPATH внутри cmd (`PYTHONPATH=x pytest`), теряет плагин: повтора тогда нет,
# а `-p door_checks_retry` в таком cmd надо подключать вручную.
dchk_retry_env() {  # $1 = JSON шага → строки KEY=VAL
    [ -n "$DCHK_RETRY_HOST" ] || return 0
    printf '%s\n' "PYTHONPATH=/dchk$(jq -r '.env.PYTHONPATH // empty | ":" + .' <<<"$1")" \
        "PYTEST_ADDOPTS=-p door_checks_retry $(jq -r '.env.PYTEST_ADDOPTS // empty' <<<"$1")" \
        "DCHK_RETRY_DIR=/dchk/rec" "DCHK_RETRY_MAX=$DCHK_RETRY_MAX"
}

# Записи повтора после шага: флейк — в записку набора, в лог выката и в карантин
# $DCHK_LOG_ROOT/flaky.jsonl для разбора. Только recovered: не прошедший повтор
# остаётся обычным красным шагом. Каталог пишет код ветки, поэтому читает и снимает записи только
# разборщик — через дескриптор каталога, без перехода по ссылкам; непринятая запись названа.
dchk_collect_flaky() {  # $1 = набор, $2 = номер шага
    local record names skipped
    [ -n "$DCHK_RETRY_HOST" ] || return 0
    while IFS= read -r record; do
        skipped=$(jq -r '.skipped // empty' <<<"$record")
        [ -z "$skipped" ] || say "запись повтора не принята (набор $1, шаг $2): $skipped"
        names=$(jq -r '[.tests[]?.name] | join(", ")' <<<"$record")
        [ -n "$names" ] || continue
        say "флейк: $names, повтор зелёный (набор $1, шаг $2)"
        DCHK_FLAKY=$(printf '%s\n' "$DCHK_FLAKY" "$record" \
            | jq -cs --argjson n "$2" '.[0] + [{step: $n, tests: [.[1].tests[] | {name, seconds}]}]')
        # Журналы флейков лежат рядом с логами проверки (door-checks), а не в LOG_DIR.
        HARNESS_TASK=- HARNESS_LOG_DIR="$DCHK_LOG_ROOT" harness_event flaky scripts/lib/door_checks.sh dchk.flaky ok \
            --json "$(jq -c --arg s "$1" --argjson n "$2" --arg sha "${DCHK_SHA:-}" \
            '{suite: $s, step: $n, sha: $sha, tests: .tests}' <<<"$record")"
    done < <(python3 "$DOOR_CHECKS_PY" записи-повтора "$DCHK_RETRY_HOST/rec" 2>&1 \
        | jq -Rc 'fromjson? // {skipped: .}')
}

# Есть ли у шага n поле parts. Строки «@@exec1 part|flaky» у прочих шагов — просто их вывод.
dchk_has_parts() {  # $1 = JSON набора, $2 = номер шага
    jq -e --argjson n "$2" '.steps[$n - 1].parts' <<<"$1" >/dev/null
}

# Флейки шага (плагина повтора и частей) в записку; хронический флейк красит шаг до записи в память:
# зелёное по нему не помнится.
dchk_step_flaky() {  # $1 = набор, $2 = номер шага, $3 = JSON набора, $4 = журнал набора
    dchk_collect_flaky "$1" "$2"
    ! dchk_has_parts "$3" "$2" || dchk_parts_flaky "$1" "$2" "$4"
    [ "$DCHK_RESULT" = passed ] && dchk_chronic_check "$1" "$3" || return 0
    say "набор $1: $DCHK_REASON"
    DCHK_RESULT=failed
}

# Хронический флейк: имена текущего запуска набора (DCHK_FLAKY) против последних
# запусков этого набора в flaky-runs.jsonl. Причина — в DCHK_REASON, итог набора failed.
dchk_chronic_check() {  # $1 = набор, $2 = JSON набора
    local n names runs=$DCHK_LOG_ROOT/flaky-runs.jsonl hit
    n=$(jq -r ".flaky_runs // $DOOR_CHECKS_FLAKY_RUNS" <<<"$2")
    [ "$n" -gt 0 ] && [ -f "$runs" ] || return 1
    names=$(jq -c '[.[].tests[].name] | unique' <<<"$DCHK_FLAKY")
    # Оборванная строка журнала пропускается: иначе она одна выключила бы суд.
    hit=$(jq -Rrn --arg s "$1" --argjson n "$n" --argjson cur "$names" \
        '[inputs | fromjson? | objects | (.data // .) | select(.suite == $s)] as $h
         | (if $n > 1 then $h[-($n - 1):] else [] end) as $prev
         | if ($prev | length) < ($n - 1) then empty
           else $cur | map(select(. as $x | all($prev[]; any(.names[]; . == $x)))) | .[0] // empty end' \
        "$runs" 2>/dev/null)
    [ -n "$hit" ] || return 1
    DCHK_REASON="хронический флейк $hit — разобрать (в $n запусках набора подряд)"
}

# Запуск набора — одна строка независимо от флейков: «подряд» судится по запускам,
# а не только по запускам с флейком. Набор из памяти (без запуска) сюда не попадает.
dchk_flaky_run_put() {  # $1 = набор
    [ -n "$DCHK_RETRY_HOST" ] || [ "$DCHK_SUITE_EXTRA" != "{}" ] || return 0
    HARNESS_TASK=- HARNESS_LOG_DIR="$DCHK_LOG_ROOT" harness_event flaky-runs scripts/lib/door_checks.sh dchk.flaky-runs ok \
        --json "$(jq -cn --arg s "$1" --arg run "$DCHK_ID" --argjson f "$DCHK_FLAKY" \
        '{run: $run, suite: $s, names: [$f[].tests[].name] | unique}')"
}

# Итог выката: сколько тестов прошло повтором и какие — владельцу видно, что зелёное не чистое.
dchk_flaky_summary() {
    local list count
    list=$(jq -r '[.[].flaky[]?.tests[].name] | unique | join(", ")' <<<"$DCHK_RESULTS")
    [ -n "$list" ] || return 0
    count=$(jq -r '[.[].flaky[]?.tests[].name] | unique | length' <<<"$DCHK_RESULTS")
    say "флейк $count: $list"
}

# Шаги идут без сети: сначала отключаем bridge, при стенде подключаем его сеть.
dchk_switch_net() {  # $1 = лог
    docker network disconnect bridge "$DCHK_CONT" >>"$1" 2>&1 </dev/null 6>&- \
        || { DCHK_REASON="сеть установки не отключена"; return 1; }
    [ -z "$DCHK_STAND_NET" ] || docker network connect "$DCHK_STAND_NET" "$DCHK_CONT" >>"$1" 2>&1 </dev/null 6>&- \
        || { DCHK_REASON="стенд не подключён к контейнеру набора"; return 1; }
}

# Память зелёных шагов: те же входы набора (DCHK_SUITE_KEY) и те же шаги не
# гоняются заново — зелёное по неизменному коду уже доказано, повтор тратит часы.
# Берётся она набором целиком: контейнер каждый раз новый, и шаг из памяти не оставил бы
# следующему своего следа (миграции, сборка). Пропуск отдельных шагов — только по полю набора
# independent_steps. Пустой ключ или DEPLOY_CHECK_MEMO=0 — памяти нет. Запись несёт ключ набора
# целиком: имя файла — лишь его начало. Помнится только passed; failed и error заново проверяются.
dchk_memo_file() {
    [ -n "$DCHK_SUITE_KEY" ] && [ "${DEPLOY_CHECK_MEMO:-1}" != 0 ] || return 1
    printf '%s/memo-%s.jsonl' "$DCHK_LOG_ROOT" "${DCHK_SUITE_KEY:0:12}"
}

# Ключ набора — его входы, а не всё дерево коммита: правка одного файла соседней службы
# не повод гнать зелёный тяжёлый набор заново. Входы —
# поле paths набора и его manifests в коммите DCHK_SHA; без paths — всё дерево
# (DCHK_MEMO_KEY). Образ — по id, не по имени: тег base переставляют, имя то же.
# DCHK_MEMO_KEY пуст, id образа не узнан, список входов пуст или не разобран, входа нет в коммите —
# ключа нет, памяти нет: иначе ключ не менялся бы с кодом, и зелёное стало бы вечным.
#
# Ссылки под входом: объект git у ссылки — её текст, а набор читает цель. В ключ идёт объект цели; цель вне
# дерева, оборванная или сама со ссылками внутри — ключа нет: её содержимое по коммиту не узнать одним
# объектом.
dchk_link_targets() {  # $1 = вход → «ссылка объект» построчно; код 1 — цель не узнана
    local link target
    while IFS= read -r -d '' link; do
        target=$(git -C "$PRODUCT_REPO" cat-file --batch-check='%(objectname)' --follow-symlinks <<<"$DCHK_SHA:$link" 2>/dev/null) || return 1
        [[ $target =~ ^[0-9a-f]+$ ]] || return 1
        ! grep -q '^120000' <<<"$(git -c core.quotepath=false -C "$PRODUCT_REPO" ls-tree -r "$target" 2>/dev/null)" || return 1
        printf '%s %s\n' "$link" "$target"
    done < <(git -C "$PRODUCT_REPO" ls-tree -r -z --full-tree "$DCHK_SHA" -- "$1" | sed -zn 's/^120000 [^\t]*\t//p')
}

dchk_suite_key() {  # $1 = JSON набора → ключ или пусто
    local id paths path object links inputs=""
    [ -n "${DCHK_MEMO_KEY:-}" ] || return 0
    id=$(docker image inspect -f '{{.Id}}' "$DCHK_IMG" 2>/dev/null </dev/null 6>&-) && [ -n "$id" ] || return 0
    if jq -e 'has("paths")' <<<"$1" >/dev/null; then
        paths=$(jq -r '.paths + .manifests | unique[]' <<<"$1" 2>/dev/null) && [ -n "$paths" ] || return 0
        while IFS= read -r path; do
            object=$(git -C "$PRODUCT_REPO" rev-parse -q --verify "$DCHK_SHA:$path" 2>/dev/null) || return 0
            links=$(dchk_link_targets "$path") || return 0
            inputs+="$path $object"$'\n'"$links"$'\n'
        done <<<"$paths"
    else
        inputs="дерево $DCHK_MEMO_KEY"$'\n'
    fi
    printf 'образ %s\n%s' "$id" "$inputs" | sha256sum | cut -c1-32
}

# Хэш шага n несёт все шаги набора с первого по n-й: зелёное n-го доказано после них. С ними —
# образ, установка, стенд, порог повтора (зелёное со второго раза — не зелёное без повтора), место
# исполнения и ключи харнеса, под которыми шаг шёл: любое отличие — другая проверка.
dchk_step_hash() {  # $1 = JSON набора, $2 = номер шага → хэш шага в образе DCHK_IMG
    local place=здесь
    ! dchk_api_wanted "$(jq -r .name <<<"$1")" || place=второй-сервер
    jq -cSn --argjson s "$1" --argjson n "$2" --arg i "$DCHK_IMG" --arg u "$DCHK_UID" --arg place "$place" \
        --arg retry "${STACK_CHECK_RETRY_FAILED:-0}" \
        --arg si "${STACK_STAND_IMAGES:-}" --arg sp "${STACK_STAND_PG:-}" --arg pf "${STACK_STAND_ENV_PREFIX:-}" \
        '[$i, $s.install, ($s.stand // "none"), $u, $si, $sp, $pf, $place, ($s.retry_failed // $retry | tostring),
          ($s.independent_steps // false), ($s.steps[:$n] | map([.dir, .cmd, (.env // {}), .parts]))]' \
        | sha256sum | cut -c1-32
}

# «ts<TAB>лог» зелёного шага из памяти или код 1.
dchk_memo_find() {  # $1 = набор, $2 = номер шага, $3 = хэш шага
    local f hit
    [ "$DCHK_MEMO_STEPS" = true ] || return 1
    f=$(dchk_memo_file) && [ -f "$f" ] || return 1
    hit=$(jq -r --arg k "$DCHK_SUITE_KEY" --arg s "$1" --argjson n "$2" --arg h "$3" \
        'select(.key == $k and .suite == $s and .step == $n and .step_hash == $h) | "\(.ts)\t\(.log)"' "$f" 2>/dev/null | tail -1)
    [ -n "$hit" ] && printf '%s' "$hit"
}

dchk_memo_all() {  # $1 = JSON набора: все шаги набора в памяти?
    local n name total
    name=$(jq -r .name <<<"$1"); total=$(jq '.steps | length' <<<"$1")
    for ((n = 1; n <= total; n++)); do
        dchk_memo_find "$name" "$n" "$(dchk_step_hash "$1" "$n")" >/dev/null || return 1
    done
}

# Запись сразу после зелёного шага: обрыв следующего шага её не теряет.
dchk_memo_put() {  # $1 = набор, $2 = номер шага, $3 = хэш шага, $4 = лог, $5 = секунд
    local f
    f=$(dchk_memo_file) || return 0
    jq -cn --arg k "$DCHK_SUITE_KEY" --arg s "$1" --argjson n "$2" --arg h "$3" --arg ts "$(date '+%F %T')" --arg l "$4" --argjson sec "$5" \
        '{key: $k, suite: $s, step: $n, step_hash: $h, ts: $ts, seconds: $sec, log: $l}' >> "$f"
}

# День последнего полного прогона. Продукт, который сам выбирает пробы, при полном прогоне печатает
# строку «@@dchk full»; день (UTC) последнего зелёного хранит дверь и подаёт шагам в DCHK_LAST_FULL, а
# срок следующего считает продукт. Шаги из памяти могли идти выбором: такой прогон дня не двигает.
# В хэш шага день не входит, иначе каждый новый полный прогон обесценивал бы память о том же коде.
# DEPLOY_CHECK_FULL_DIR — общее место дня для прогонов с разными каталогами журналов (выкат и ночь).
dchk_full_file() { printf '%s/last-full-%s' "${DEPLOY_CHECK_FULL_DIR:-$DCHK_LOG_ROOT}" "$1"; }

# День из будущего отложил бы полный прогон навсегда, поэтому он — такой же битый.
dchk_full_load() {  # $1 = набор → DCHK_LAST_FULL
    local file day=""
    DCHK_LAST_FULL=""
    file=$(dchk_full_file "$1")
    [ -e "$file" ] || return 0
    IFS= read -r -n 11 day 2>/dev/null < "$file" || true
    if [[ $day =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [ "$(date -ud "$day" +%F 2>/dev/null)" = "$day" ] \
        && [[ ! $day > $(date -u +%F) ]]; then
        DCHK_LAST_FULL=$day
    else
        say "набор $1: день последнего полного прогона не разобран ($file) — шагам не подан"
    fi
}

dchk_full_put() {  # $1 = набор, $2 = лог
    local file
    [ "$DCHK_RESULT" = passed ] && [ "$DCHK_REMEMBERED" = "[]" ] && grep -aqx '@@dchk full' "$2" || return 0
    file=$(dchk_full_file "$1")
    { mkdir -p "$(dirname "$file")" && date -u +%F > "$file"; } 2>/dev/null \
        || say "набор $1: день полного прогона не записан ($file)"
}

# ── Части шага (parts), флейк, память, диск ───────────────────────────────────
# Шаг с parts: collect (в контейнере набора) даёт список тест-файлов, N=ceil(файлов/chunk) частей
# идут параллельно (≤ max_parallel), каждая — свой контейнер из образа commit контейнера набора,
# без сети, со своим --memory. Красная часть, чей pytest дошёл до конца (dchk_failed_ids): упавшие тесты,
# если их не больше retry_max, гонятся соло в свежих контейнерах; все соло зелёные — флейк: часть зелёная,
# выкат не срывается, но событие и счёт за 7 дней остаются. OOM — не «код красный», а error.
# Итог частей — маркеры службы второго сервера («@@exec1 part|solo|flaky …»): местные части дают те же
# строки, поэтому разбор (dchk_parts_found, dchk_flaky_found) один для обоих режимов. Здесь они копятся в
# файле части и ложатся в журнал после последней: соседняя часть печатает точки pytest без перевода
# строки, и маркер, приклеенный к ним, пропал бы.
DCHK_PARTS_IMG=""       # временный образ набора, пока он есть; убирается при любом исходе
DCHK_PARTS_DIR=""       # рабочий каталог частей шага (вывод, пики, флаг halt)
DCHK_SUITE_EXTRA="{}"   # parts записки набора; {} — частей не было
DCHK_PART_FILES=()

# Предел памяти в виде docker → МиБ: «3g» → 3072; число без единицы — байты.
dchk_mem_mb() {
    case "$1" in
        *g) echo $((${1%g} * 1024)) ;;
        *m) echo "${1%m}" ;;
        *k) echo $((${1%k} / 1024)) ;;
        *) echo $(($1 / 1048576)) ;;
    esac
}

# Имена контейнеров частей и соло этого набора. Ровно их вид, а не любой хвост: рядом может идти
# набор, чьё имя начинается с имени этого (app и app-core).
dchk_part_conts() {
    [ -n "$DCHK_PARTS_IMG" ] || return 0
    docker ps -a --filter "name=^/?$DCHK_CONT-(p[0-9]+|s[0-9]+-[0-9]+)$" --format '{{.Names}}' 2>/dev/null </dev/null 6>&-
}

# Контейнер набора и всё с его именем-префиксом (части и соло), если шли части.
dchk_remove_conts() {
    local -a extra=()
    mapfile -t extra < <(dchk_part_conts)
    docker rm -f "$DCHK_CONT" ${extra[@]+"${extra[@]}"} >/dev/null 2>&1 || true
}

# Образ набора для частей: commit контейнера установки ОДИН раз, до первой части. Ref строчными:
# PROJECT_NAME бывает с заглавными, а docker их в имени образа не берёт.
dchk_parts_commit() {  # $1 = лог
    [ -z "$DCHK_PARTS_IMG" ] || return 0
    DCHK_PARTS_IMG="${DCHK_CONT,,}:parts"  # сразу: отказ на полпути убирается так же
    dchk_watched "$1" "$1" docker commit "$DCHK_CONT" "$DCHK_PARTS_IMG" \
        || { DCHK_REASON="${DCHK_REASON:-образ набора для частей не снят (commit)}"; return 1; }
}

# Список тест-файлов: stdout collect — по строке на файл, пустые строки мимо. rc≠0 или ноль файлов —
# частей нет и набор error: ноль частей не должен сойти за «всё зелено».
dchk_parts_collect() {  # $1 = JSON шага, $2 = лог, $3.. = -e пары шага
    local step=$1 log=$2 out="$DCHK_PARTS_DIR/collect.out" rc=0
    shift 2
    : > "$out"
    dchk_watched "$out" "$log" docker exec -w "/w/$(jq -r .dir <<<"$step")" "$@" "$DCHK_CONT" \
        sh -c "$(jq -r .parts.collect <<<"$step")" || rc=$?
    [ "$rc" = 0 ] || { DCHK_REASON="${DCHK_REASON:-collect не отработал (код $rc)}"; return 1; }
    mapfile -t DCHK_PART_FILES < <(grep -v '^[[:space:]]*$' "$out")
    [ "${#DCHK_PART_FILES[@]}" -gt 0 ] || { DCHK_REASON="collect не дал ни одного тест-файла"; return 1; }
}

# Пик памяти контейнера из memory.peak его cgroup (МиБ в файл). Читать надо, пока контейнер жив:
# scope systemd исчезает с его концом. Нет файла — файла пика нет (в записку уйдёт -1).
dchk_peak_sample() {  # $1 = имя контейнера, $2 = файл пика, $3 = pid хозяина (он ушёл — и мы)
    local id="" bytes max=-1 root=${DEPLOY_CHECK_CGROUP_ROOT:-/sys/fs/cgroup}
    while sleep 1 && kill -0 "$3" 2>/dev/null; do
        [ -n "$id" ] || id=$(docker inspect --format '{{.Id}}' "$1" 2>/dev/null </dev/null) || id=""
        [ -n "$id" ] || continue
        bytes=$(cat "$root/system.slice/docker-$id.scope/memory.peak" 2>/dev/null) || continue
        [ "$bytes" -le "$max" ] || { max=$bytes; echo $((max / 1048576)) > "$2"; }
    done
}

# docker run части или соло на переднем плане: вывод — в журнал набора и в файл (из него берутся id
# упавших). Код — docker run. Без --rm: после конца нужен inspect (OOMKilled). Предел процессов — тот же,
# что у контейнера набора (данные), и каталог плагина повтора тот же: env шага его уже называет.
dchk_part_run() {  # $1 = имя, $2 = файл вывода, $3 = лог, $4 = JSON parts, $5 = cmd, $6 = каталог, $7.. = -e пары
    local name=$1 out=$2 log=$3 mem dir=$6 cmd=$5
    mem=$(jq -r .memory <<<"$4")
    shift 6
    dchk_box_args
    docker run --init --name "$name" --network none --memory "$mem" --memory-swap "$mem" --cpus "$STACK_CHECK_CPUS" \
        --pids-limit "$DCHK_PIDS" --user "$DCHK_UID" "${DCHK_BOX[@]}" -w "/w/$dir" "$@" \
        "$DCHK_PARTS_IMG" sh -c "$cmd" 2>&1 </dev/null | tee "$out" >>"$log"
    return "${PIPESTATUS[0]}"
}

# id упавших — из краткой сводки pytest, если соло по ним докажет всю часть: сводка одна, прогон не
# прерван (строка «!!! … !!!»: ошибка сбора, -x, pytest.exit — остальное не исполнялось), порог покрытия из
# конфига не провален (порог и соседей в самой команде отсеял разбор: is_lone_pytest), и строк FAILED и
# ERROR столько, сколько упавших во всех итоговых строках «N failed, M errors in T s». Иначе — ничего:
# красное, которого нет в списке, соло закрасило бы.
dchk_failed_ids() {  # $1 = файл вывода части
    awk '/short test summary info/ {heads++; next}
         /^!+ .+ !+$/ || /^(FAIL |ERROR: )?(Required test coverage of .* not reached|Coverage failure:)/ {broken = 1}
         /^(=+ )?[0-9]+ [a-z]+.* in [0-9.]+s/ {
             for (i = 2; i <= NF; i++) if ($i ~ /^(failed|errors?),?$/) total += $(i - 1)
             next
         }
         heads && /^(FAILED|ERROR) [^ ]/ {lines++; if (!seen[$2]++) ids[n++] = $2}
         END {if (heads == 1 && !broken && lines == total) for (i = 0; i < n; i++) print ids[i]}' "$1"
}

# Соло-повтор упавших тестов части: каждый id в свежем контейнере; первый красный — часть красная.
dchk_part_solo() {  # $1 = лог, $2 = JSON parts, $3 = n, $4 = k, $5 = файл вывода части, $6 = каталог, $7.. = -e пары
    local log=$1 parts=$2 n=$3 k=$4 out=$5 dir=$6 id name rc i=0 marks="$DCHK_PARTS_DIR/$3.$4.marks"
    local -a ids
    shift 6
    mapfile -t ids < <(dchk_failed_ids "$out")
    [ "${#ids[@]}" -ge 1 ] && [ "${#ids[@]}" -le "$(jq -r .retry_max <<<"$parts")" ] || return 1
    for id in "${ids[@]}"; do
        i=$((i + 1)); name="$DCHK_CONT-s$k-$i"; rc=0
        [ ! -e "$DCHK_PARTS_DIR/halt" ] || return 1
        dchk_part_run "$name" "$out.solo" "$log" "$parts" "$(jq -r .solo <<<"$parts")" "$dir" -e "RETRY_ID=$id" "$@" || rc=$?
        [ "$rc" != 0 ] || ! dchk_oom_killed "$name" || rc=137
        docker rm -f "$name" >/dev/null 2>&1 </dev/null
        printf '@@exec1 solo %d.%d %s rc=%d\n' "$n" "$k" "$id" "$rc" >>"$marks"
        [ "$rc" = 0 ] || return 1
    done
    for id in "${ids[@]}"; do printf '@@exec1 flaky %s\n' "$id" >>"$marks"; done
}

# Ядро убило процесс контейнера по памяти: код команды об этом молчит, если убит её потомок.
dchk_oom_killed() {  # $1 = имя контейнера
    [ "$(docker inspect --format '{{.State.OOMKilled}}' "$1" 2>/dev/null </dev/null)" = true ]
}

# Жизнь части k в своей подоболочке: контейнер, пик, OOM, соло (только при коде 1 — «тесты упали»:
# при прочих прогон не дошёл до конца); итог — маркер в файл части.
dchk_part_life() {  # $1 = лог, $2 = JSON шага, $3 = n, $4 = k, $5 = N, $6 = файлы части, $7.. = -e пары шага
    local log=$1 step=$2 n=$3 k=$4 total=$5 files=$6 name="$DCHK_CONT-p$4" parts dir peak oom=0 rc=0 sampler began=$SECONDS
    local out="$DCHK_PARTS_DIR/$4.out"
    shift 6
    exec 6>&-  # лок проверок части не держать
    # Ловушки двери не наследуются: сигнал, снявший пробник пика, иначе запустил бы здесь уборку набора.
    trap - EXIT INT TERM
    parts=$(jq -c .parts <<<"$step"); dir=$(jq -r .dir <<<"$step")
    : > "$out"
    dchk_peak_sample "$name" "$DCHK_PARTS_DIR/$k.peak" "$BASHPID" &
    sampler=$!
    dchk_part_run "$name" "$out" "$log" "$parts" "$(jq -r .cmd <<<"$step")" "$dir" \
        -e "PART_FILES=$files" -e "PART_K=$k" -e "PART_N=$total" "$@" || rc=$?
    { kill "$sampler"; wait "$sampler"; } 2>/dev/null
    peak=$(cat "$DCHK_PARTS_DIR/$k.peak" 2>/dev/null) || peak=-1
    ! dchk_oom_killed "$name" || oom=1
    docker rm -f "$name" >/dev/null 2>&1 </dev/null
    if [ "$rc" = 1 ] && [ "$oom" = 0 ] && dchk_part_solo "$log" "$parts" "$n" "$k" "$out" "$dir" "$@"; then rc=0; fi
    printf '@@exec1 part %d.%d/%d rc=%d s=%d.0 peak_mb=%d limit_mb=%d oom=%d\n' "$n" "$k" "$total" "$rc" \
        "$((SECONDS - began))" "$peak" "$(dchk_mem_mb "$(jq -r .memory <<<"$parts")")" "$oom" >>"$DCHK_PARTS_DIR/$n.$k.marks"
}

# Остановка частей по причине присмотра: флаг (соло не стартуют), контейнеры уже сняты присмотром.
dchk_parts_halt() {  # $@ = pid жизней частей
    : > "$DCHK_PARTS_DIR/halt"
    [ "$#" -eq 0 ] || { kill "$@" 2>/dev/null; wait "$@" 2>/dev/null; } || true
}

# Части идут не больше max_parallel одновременно; присмотр — тот же, что у exec (потолок, тишина,
# память).
dchk_parts_pool() {  # $1 = JSON шага, $2 = n, $3 = N, $4 = chunk, $5 = лог, $6.. = -e пары шага
    local step=$1 n=$2 total=$3 size=$4 log=$5 next=1 ticks=0 limit k IFS=' '
    local -A pids=()
    shift 5
    limit=$(jq -r .parts.max_parallel <<<"$step")
    dchk_watch_start "$log"
    while [ "$next" -le "$total" ] || [ "${#pids[@]}" -gt 0 ]; do
        while [ "$next" -le "$total" ] && [ "${#pids[@]}" -lt "$limit" ]; do
            dchk_part_life "$log" "$step" "$n" "$next" "$total" "${DCHK_PART_FILES[*]:$(((next - 1) * size)):size}" "$@" &
            pids[$next]=$!
            next=$((next + 1))
        done
        sleep 1
        ticks=$((ticks + 1))
        for k in "${!pids[@]}"; do
            kill -0 "${pids[$k]}" 2>/dev/null && continue
            wait "${pids[$k]}" 2>/dev/null || true
            unset "pids[$k]"
        done
        dchk_guard "$log" "$ticks" || { dchk_parts_halt ${pids[@]+"${pids[@]}"}; return 0; }
    done
}

# OOM любой части шага — причина в DCHK_REASON и код 0, даже когда команда части вернула 0: о коде по
# такому прогону судить нельзя. Судится до записи шага в память.
dchk_parts_oom() {  # $1 = журнал, $2 = n
    local oom
    oom=$(dchk_parts_found "$1" | jq -r --argjson n "$2" \
        'map(select(.step == $n and .oom)) | first // empty | "OOM части \(.k) (пик \(.peak_mb) из \(.limit_mb) МБ)"')
    [ -n "$oom" ] || return 1
    DCHK_REASON=$oom
}

# Итог шага — первый ненулевой код частей. Часть без маркера (жизнь оборвалась) — не зелёная по
# умолчанию: 125 и причина.
dchk_parts_rc() {  # $1 = лог, $2 = n, $3 = N
    local found
    [ -z "$DCHK_REASON" ] || return 125
    ! dchk_parts_oom "$1" "$2" || return 125
    found=$(dchk_parts_found "$1" | jq -c --argjson n "$2" 'map(select(.step == $n))')
    [ "$(jq length <<<"$found")" = "$3" ] \
        || { DCHK_REASON="части шага $2: маркеров $(jq length <<<"$found") из $3"; return 125; }
    return "$(jq -r '[.[] | select(.rc != 0) | .rc] | first // 0' <<<"$found")"
}

dchk_parts_step() {  # $1 = JSON шага, $2 = n, $3 = лог, $4.. = -e пары шага → код шага
    local step=$1 n=$2 log=$3 size total
    shift 3
    DCHK_PARTS_DIR="$DCHK_COPY.parts-${DCHK_CONT##*/}"
    mkdir -p "$DCHK_PARTS_DIR"
    dchk_parts_commit "$log" && dchk_parts_collect "$step" "$log" "$@" || return 125
    size=$(jq -r .parts.chunk <<<"$step")
    total=$(((${#DCHK_PART_FILES[@]} + size - 1) / size))
    dchk_parts_pool "$step" "$n" "$total" "$size" "$log" "$@"
    { echo; cat "$DCHK_PARTS_DIR/$n".*.marks; } >>"$log" 2>/dev/null
    dchk_parts_rc "$log" "$n" "$total"
}

# Маркеры частей из журнала набора → JSON [{step,k,peak_mb,limit_mb,s,rc,oom}] в порядке журнала.
dchk_parts_found() {  # $1 = журнал
    sed -nE 's/^@@exec1 part ([0-9]+)\.([0-9]+)\/[0-9]+ rc=(-?[0-9]+) s=([0-9.]+) peak_mb=(-?[0-9]+) limit_mb=([0-9]+) oom=([01])$/\1\t\2\t\3\t\4\t\5\t\6\t\7/p' "$1" \
        | jq -Rsc '[split("\n")[] | select(length > 0) | split("\t") | {step: (.[0] | tonumber), k: (.[1] | tonumber),
            peak_mb: (.[4] | tonumber), limit_mb: (.[5] | tonumber), s: (.[3] | tonumber), rc: (.[2] | tonumber), oom: (.[6] == "1")}]'
}

# Флейки: «flaky <id>» не несёт части, её даёт соло-маркер того же id перед ним.
dchk_flaky_found() {  # $1 = журнал → [{step,k,nodeid}]
    sed -nE 's/^@@exec1 solo ([0-9]+)\.([0-9]+) (\S+) rc=-?[0-9]+$/solo\t\1\t\2\t\3/p; s/^@@exec1 flaky (\S+)$/flaky\t\1/p' "$1" \
        | jq -Rsc 'reduce (split("\n")[] | select(length > 0) | split("\t")) as $w ({at: {}, out: []};
            if $w[0] == "solo" then .at[$w[3]] = {step: ($w[1] | tonumber), k: ($w[2] | tonumber)}
            else .out += [(.at[$w[1]] // {step: null, k: null}) + {nodeid: $w[1]}] end) | .out'
}

dchk_emit_part() {  # $1 = событие, $2 = data JSON
    HARNESS_TASK=- HARNESS_LOG_DIR="${HARNESS_LOG_DIR:-$LOG_DIR}" \
        harness_event deploy-parts scripts/lib/door_checks.sh "$1" ok --json "$2"
}

# Реестр флейков выката — сам журнал deploy-parts: строк deploy.flake того же набора и теста за 7
# дней плюс запись, что идёт сейчас. Второго файла-счётчика нет: счёт и событие — одна строка.
dchk_flake_count() {  # $1 = набор, $2 = id теста
    local file="${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-parts.jsonl"
    [ -f "$file" ] || { echo 1; return 0; }
    jq -Rn --arg s "$1" --arg n "$2" --arg since "$(date -d '7 days ago' '+%Y-%m-%dT%H:%M:%S%:z')" \
        '[inputs | fromjson? | select(.event == "deploy.flake" and .data.suite == $s and .data.nodeid == $n and .ts >= $since)]
         | length + 1' "$file"
}

# Флейки частей шага: событие и запись в тот же список DCHK_FLAKY, что и флейк плагина повтора
# (tests[].name — его общая форма), чтобы итог выката, суд о хроническом и журнал запусков видели оба.
dchk_parts_flaky() {  # $1 = набор, $2 = n, $3 = журнал
    local item count
    while IFS= read -r item; do
        count=$(dchk_flake_count "$1" "$(jq -r .nodeid <<<"$item")")
        item=$(jq -c --argjson c "$count" '. + {count_7d: $c}' <<<"$item")
        dchk_emit_part deploy.flake "$(jq -c --arg s "$1" --arg sha "$DCHK_SHA" '. + {suite: $s, sha: $sha}' <<<"$item")"
        DCHK_FLAKY=$(jq -c --argjson i "$item" '. + [$i + {tests: [{name: $i.nodeid}]}]' <<<"$DCHK_FLAKY")
    done < <(dchk_flaky_found "$3" | jq -c --argjson n "$2" '.[] | select((.step // $n) == $n)')
}

# Записка набора по маркерам журнала: parts и события близкой к пределу памяти.
dchk_parts_note() {  # $1 = имя набора, $2 = журнал, $3 = JSON набора
    local parts item
    DCHK_SUITE_EXTRA="{}"
    parts=$(dchk_parts_found "$2" | jq -c --argjson steps "$(jq -c '[.steps[] | has("parts")]' <<<"$3")" 'map(select($steps[.step - 1]))')
    [ "$parts" != "[]" ] || return 0
    while IFS= read -r item; do
        dchk_emit_part deploy.mem-near-limit "$(jq -c --arg s "$1" '{suite: $s, step, k, peak_mb, limit_mb}' <<<"$item")"
    done < <(jq -c --argjson share "${DEPLOY_CHECK_MEM_NEAR_SHARE:-0.85}" '.[] | select(.peak_mb >= 0 and .peak_mb >= $share * .limit_mb)' <<<"$parts")
    DCHK_SUITE_EXTRA=$(jq -cn --argjson p "$parts" '{parts: $p}')
}

# Диск до старта набора: свободно на корне docker (4-й столбец df -Pk) не меньше STACK_CHECK_MIN_FREE_GB.
# Мало — docker builder prune -f (только кэш сборки, И-1; ни -a, ни иных prune), перемер, и мало —
# отказ до первого docker run. Пустой ключ — диск не мерим.
dchk_disk_free_kb() {
    local root
    root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null </dev/null 6>&-) || return 1
    df -Pk "$root" 2>/dev/null | awk 'NR == 2 {print $4}'
}

dchk_disk_gate() {  # $1 = лог
    local need=${STACK_CHECK_MIN_FREE_GB:-} kb
    [ -n "$need" ] || return 0
    kb=$(dchk_disk_free_kb)
    if awk -v kb="${kb:-0}" -v need="$need" 'BEGIN {exit !(kb < need * 1048576)}'; then
        docker builder prune -f >>"$1" 2>&1 </dev/null 6>&-
        kb=$(dchk_disk_free_kb)
    fi
    awk -v kb="${kb:-0}" -v need="$need" 'BEGIN {exit !(kb >= need * 1048576)}' && return 0
    DCHK_REASON="диск: свободно $(awk -v kb="${kb:-0}" 'BEGIN {printf "%.1f", kb / 1048576}') ГБ, нужно $need"
    return 1
}

# Очередь: при STACK_CHECK_HOLD_SLOTS=1 дверь на время местных наборов держит метку выпуска —
# heavy-slot.sh придерживает новые заявки, идущие дослуживают. Чужую живую метку (выпуск харнеса)
# не трогаем и не снимаем.
DCHK_MARK_OURS=0
dchk_mark_take() {
    [ "${STACK_CHECK_HOLD_SLOTS:-}" = 1 ] || return 0
    release_mark_owner >/dev/null 2>&1 && return 0
    release_mark_take && DCHK_MARK_OURS=1
    return 0
}

dchk_mark_drop() {
    [ "$DCHK_MARK_OURS" = 1 ] || return 0
    release_mark_drop
    DCHK_MARK_OURS=0
}

# Прогон шагов набора; результат — DCHK_RESULT, DCHK_PASSED, DCHK_SKIPPED.
# Потолок безопасности — на набор целиком (DCHK_DEADLINE), шагу достаётся остаток.
dchk_steps() {  # $1 = JSON набора, $2 = лог
    local step rc ran pair n=0 name hash hit t0 before
    local -a stand_env=() envs
    name=$(jq -r .name <<<"$1")
    if [ -n "$DCHK_STAND_NET" ]; then
        local pfx=${STACK_STAND_ENV_PREFIX:-STAND_}
        stand_env=(-e "${pfx}PG_HOST=pg" -e "${pfx}PG_PORT=5432" -e "${pfx}PG_USER=$DCHK_PG_USER" -e "${pfx}PG_DB=$DCHK_PG_DB"
                   -e "${pfx}PG_PASSWORD=$DCHK_PG_PASSWORD" -e "${pfx}REDIS_HOST=stand-kv" -e "${pfx}REDIS_PORT=6379")
    fi
    while IFS= read -r step; do
        n=$((n + 1))
        hash=$(dchk_step_hash "$1" "$n")
        if hit=$(dchk_memo_find "$name" "$n" "$hash"); then
            say "шаг $n: из кэша ${DCHK_SUITE_KEY:0:12} (зелёный ${hit%%$'\t'*}, лог ${hit#*$'\t'})"
            DCHK_REMEMBERED=$(jq -c --argjson n "$n" --arg ts "${hit%%$'\t'*}" '. + [{step: $n, ts: $ts}]' <<<"$DCHK_REMEMBERED")
            DCHK_RESULT=passed; DCHK_PASSED=$((DCHK_PASSED + 1))
            continue
        fi
        envs=(${stand_env[@]+"${stand_env[@]}"})
        while IFS= read -r pair; do envs+=(-e "$pair"); done < <(jq -r '.env | to_entries[] | "\(.key)=\(.value)"' <<<"$step")
        while IFS= read -r pair; do [ -z "$pair" ] || envs+=(-e "$pair"); done < <(dchk_retry_env "$step")
        [ -z "$DCHK_LAST_FULL" ] || envs+=(-e "DCHK_LAST_FULL=$DCHK_LAST_FULL")
        rc=0; t0=$SECONDS; before=$(stat -c %s "$2")
        if jq -e .parts >/dev/null 2>&1 <<<"$step"; then
            dchk_parts_step "$step" "$n" "$2" ${envs[@]+"${envs[@]}"} || rc=$?
        else
            dchk_exec "$(jq -r .dir <<<"$step")" "$(jq -r .cmd <<<"$step")" "$2" ${envs[@]+"${envs[@]}"} || rc=$?
        fi
        DCHK_RESULT=$(dchk_step_word "$rc")
        ! dchk_denied "$2" "$before" || DCHK_RESULT=error
        [ "$DCHK_RESULT" = passed ] || dchk_denied_hint "$2" "$before" "шаг $n"
        dchk_step_flaky "$name" "$n" "$1" "$2"
        [ "$DCHK_RESULT" = passed ] || break
        DCHK_PASSED=$((DCHK_PASSED + 1))
        dchk_memo_put "$name" "$n" "$hash" "$2" "$((SECONDS - t0))"
    done < <(jq -c '.steps[]' <<<"$1")
    ran=$DCHK_PASSED
    [ "$DCHK_RESULT" = passed ] || ran=$((ran + 1))
    DCHK_SKIPPED=$(( $(jq '.steps | length' <<<"$1") - ran ))
}

# ── Удалённый набор через служебный API второго сервера ────────────────────────────────
# Ключи: STACK_REMOTE_API_SUITES («<набор> …»; пусто — все наборы идут локально, как
# прежде) и STACK_REMOTE_API_CLIENT (путь клиента; службы и клиента в харнесе нет, их ставит
# копия). Транспорт — только клиент API: ни docker против чужого сокета, ни входов по
# сети. Копия кода уходит на второй сервер одним work-put, набор идёт одним заданием suite, вывод
# задания течёт в тот же локальный журнал набора, по которому здесь судят тишину и
# потолок. Конец задания — по его записи на втором сервере; итог шага — по маркерам задания
# «@@exec1 install|step <n> rc=<rc> s=<сек>» (слово exec1 — часть протокола службы). Память шагов живёт здесь: в спеку уходят
# только не помнящиеся шаги с исходным n.
DCHK_API_WORK=""   # work_id загруженной копии, пока она не убрана
DCHK_API_JOB=""    # job_id, пока задание идёт и его надо снимать при обрыве двери
DCHK_API_PID=""    # клиент `job --follow`, пока он жив
DCHK_API_STATE=""  # чем кончилось задание: done | failed
DCHK_API_STATUS="{}"  # последний ответ status второго сервера (память, бюджет заданий)
DCHK_API_CPUS=0       # ядра набора на втором сервере по живому бюджету; уходят шагам как DCHK_WORKERS
DCHK_API_MEM_MB=0     # память набора на втором сервере по живому бюджету (МиБ)

dchk_api_wanted() {  # $1 = имя набора
    case " ${STACK_REMOTE_API_SUITES:-} " in *" $1 "*) return 0 ;; *) return 1 ;; esac
}

# Наборы названы, а клиента нет — отказ сразу: молча пойти здесь значило бы гнать тяжёлый набор на
# хосте выката, а узнать об этом по таймауту.
dchk_remote_keys_ok() {
    [ -n "${STACK_REMOTE_API_SUITES:-}" ] || return 0
    [ -f "${STACK_REMOTE_API_CLIENT:-}" ] && return 0
    say "ОШИБКА: проверки: STACK_REMOTE_API_SUITES задан, а клиента по STACK_REMOTE_API_CLIENT «${STACK_REMOTE_API_CLIENT:-}» нет; отказ до docker"
    return 1
}

# Имя, которого нет в файле проверок, — отказ: с опечаткой в ключе тяжёлый набор молча пошёл бы здесь.
dchk_remote_names_ok() {  # $1 = JSON всех наборов файла; код 1 — имена в DCHK_REASON
    local unknown
    # shellcheck disable=SC2016,SC2086
    unknown=$(jq -r '$ARGS.positional - map(.name | tostring) | map("«\(.)»") | join(" ")' --args ${STACK_REMOTE_API_SUITES:-} <<<"$1")
    [ -n "$unknown" ] || return 0
    DCHK_REASON="STACK_REMOTE_API_SUITES называет $unknown — таких наборов в $STACK_CHECKS_FILE нет; отказ до запуска наборов"
    return 1
}

# STACK_REMOTE_API_CONCURRENT=1 — наборы второго сервера идут сразу, рядом с местными; 0 (умолчание) —
# прежний порядок: в общей очереди по одному.
dchk_concurrent() {
    [ "${STACK_REMOTE_API_CONCURRENT:-0}" = 1 ]
}

# Клиент зовётся как исполняемый файл, иначе через python3. fd 6 (лок) ему закрыт, как docker. Предел
# времени — у каждого вызова: замолчавшая связь держала бы дверь и замок проверок без конца. За журналом
# задания (--follow) следит присмотр, его предел — страховка, как в dchk_watched. exec: pid
# подоболочки — это сам timeout, и снявший его снимает и клиента.
dchk_api_exec() {
    local client=$STACK_REMOTE_API_CLIENT limit=${DEPLOY_CHECK_API_SEC:-60}
    local -a run=(python3 "$client")
    [ ! -x "$client" ] || run=("$client")
    case "$*" in
        work-put\ *) limit=${DEPLOY_CHECK_API_PUT_SEC:-900} ;;
        *\ --follow) limit=$((DCHK_DEADLINE > SECONDS ? DCHK_DEADLINE - SECONDS + 30 : 30)) ;;
    esac
    exec timeout -k 5 "$limit" "${run[@]}" "$@" </dev/null 6>&-
}
dchk_api() { ( dchk_api_exec "$@" ); }

# Отказ связи — error, не failed: о коде ветки судить нельзя, и гнать набор здесь не повод.
dchk_api_down() {  # $1 = подкоманда, $2 = код
    local why="вернул код $2"
    case "$2" in 124|137) why="не ответил за отведённое время (код $2)" ;; esac
    DCHK_REASON="второй сервер недоступен: $1 $why (подробности в журнале набора)"
}

# Память — второго сервера, где пойдёт набор, а не этого сервера. Срок ожидания — как у локальных наборов.
dchk_api_wait_mem() {  # $1 = лог
    local deadline=$((SECONDS + ${DEPLOY_CHECK_MEM_WAIT_SEC:-600})) out rc
    while :; do
        rc=0; out=$(dchk_api status 2>>"$1") || rc=$?
        [ "$rc" = 0 ] || { dchk_api_down status "$rc"; return 1; }
        DCHK_API_STATUS=$out
        DCHK_MEM_NOW=$(jq -r '.mem_available_kb / 1024 | floor' <<<"$out" 2>>"$1")
        [[ $DCHK_MEM_NOW =~ ^[0-9]+$ ]] || { DCHK_MEM_NOW=0; DCHK_REASON="второй сервер не назвал свою память (status без mem_available_kb)"; return 1; }
        if [ -z "$DCHK_MEM_MIN" ] || [ "$DCHK_MEM_NOW" -lt "$DCHK_MEM_MIN" ]; then DCHK_MEM_MIN=$DCHK_MEM_NOW; fi
        [ "$DCHK_MEM_NOW" -lt "$STACK_CHECK_MIN_FREE_MB" ] || return 0
        [ "$SECONDS" -lt "$deadline" ] || break
        sleep 1
    done
    DCHK_REASON="доступно $DCHK_MEM_NOW МБ на втором сервере, нужно $STACK_CHECK_MIN_FREE_MB"
    return 1
}

# Пределы набора на втором сервере по живому бюджету памяти заданий (status.memory_budget.free).
# memory_g/cpus набора — потолок и доля памяти на ядро; влезает меньше — меньше ядер, а не очередь.
# Число ядер шаги получают в DCHK_WORKERS и делят по нему себя на потоки. Урезать можно лишь набор,
# чьи шаги DCHK_WORKERS читают: набор с числом частей из данных при урезанной памяти упал бы по
# OOM — ему данные как есть, нехватку ждёт очередь памяти службы. Бюджета в ответе нет (прежняя
# служба) — тоже данные набора.
dchk_api_live_limits() {  # $1 = лог, $2 = JSON набора
    local mem cpus per budget
    mem=$(dchk_mem_mb "$DCHK_MEMORY")
    cpus=$(awk -v c="$DCHK_CPUS" 'BEGIN {n = int(c); if (n < c) n++; print n}')
    per=$((mem / cpus))
    budget=$(jq -r '.memory_budget.free // empty | . / 1048576 | floor' <<<"$DCHK_API_STATUS")
    jq -e '[.steps[] | .cmd, (.env // {} | tostring)] | any(test("DCHK_WORKERS"))' <<<"$2" >/dev/null \
        || budget="не судится: шаги DCHK_WORKERS не читают"
    DCHK_API_CPUS=$cpus
    if [ "$budget" -ge 0 ] 2>/dev/null; then
        DCHK_API_CPUS=$((budget / per))
        [ "$DCHK_API_CPUS" -le "$cpus" ] || DCHK_API_CPUS=$cpus
        [ "$DCHK_API_CPUS" -ge 1 ] || DCHK_API_CPUS=1
    fi
    # Доля памяти от ядер одним счётом: при неурезанном наборе — ровно его предел, без потери округления.
    DCHK_API_MEM_MB=$((mem * DCHK_API_CPUS / cpus))
    printf 'второй сервер: потоков %d (ядер %d, память %d МиБ; бюджет заданий %s МиБ, потолок набора %s ядер)\n' \
        "$DCHK_API_CPUS" "$DCHK_API_CPUS" "$DCHK_API_MEM_MB" "${budget:-нет в status}" "$cpus" >>"$1"
}

# Спека задания: установка (у готового образа пуста), только шаги не из памяти (n — исходный) и
# пределы контейнера из данных набора, как у местного (memory_g, cpus, pids): тяжёлому набору нужна
# параллель и там. Память — в МиБ, ядра — целыми вверх: служба принимает только такие.
dchk_api_spec() {  # $1 = JSON набора, $2 = образ-имя набора (пусто — установка нужна)
    local step n=0 name steps=() install
    name=$(jq -r .name <<<"$1")
    install=$(jq -r .install <<<"$1")
    [ -z "$2" ] || install=""
    while IFS= read -r step; do
        n=$((n + 1))
        dchk_memo_find "$name" "$n" "$(dchk_step_hash "$1" "$n")" >/dev/null && continue
        steps+=("$(dchk_api_step "$step" "$n")")
    done < <(jq -c '.steps[]' <<<"$1")
    printf '%s\n' "${steps[@]}" | jq -sc --arg i "$install" --argjson c "$DCHK_CEILING" \
        --argjson m "$DCHK_API_MEM_MB" --argjson cpu "$DCHK_API_CPUS" --arg p "$DCHK_PIDS" \
        '{install: $i, steps: ., ceiling_s: $c,
          limits: {memory: "\($m)m", cpus: $cpu, pids: ($p | tonumber)}}'
}

# Шаг спеки. С плагином повтора (DCHK_RETRY_HOST) шаг на втором сервере подключает его копию из work (/w/.dchk-retry)
# и после команды печатает записи повтора строками «@@dchk retry <n> <json>»: файлов со второго сервера сюда не
# забрать, а записи нужны записке и журналу запусков. Код шага — код команды, печать его не меняет.
dchk_api_step() {  # $1 = JSON шага, $2 = n
    local step rec="/tmp/dchk-retry-$2" tail
    step=$(jq -c --arg w "$DCHK_API_CPUS" --arg full "$DCHK_LAST_FULL" '.env = ((.env // {}) + {DCHK_WORKERS: $w}
        + (if $full == "" then {} else {DCHK_LAST_FULL: $full} end))' <<<"$1")
    if [ -n "$DCHK_RETRY_HOST" ]; then
        tail=$(cat <<'SH'
; dchk_rc=$?; for f in @REC@/*.json; do [ -f "$f" ] && printf '@@dchk retry @N@ %s\n' "$(tr -d '\n' < "$f")"; done; exit $dchk_rc
SH
)
        tail=${tail//@REC@/$rec}; tail=${tail//@N@/$2}
        step=$(jq -c --arg rec "$rec" --arg max "$DCHK_RETRY_MAX" --arg tail "$tail" '
            .env = ((.env // {}) + {
                PYTHONPATH: ("/w/.dchk-retry" + (if .env.PYTHONPATH then ":" + .env.PYTHONPATH else "" end)),
                PYTEST_ADDOPTS: ("-p door_checks_retry " + (.env.PYTEST_ADDOPTS // "")),
                DCHK_RETRY_DIR: $rec, DCHK_RETRY_MAX: $max})
            | .cmd = "(\n" + .cmd + "\n)" + $tail' <<<"$step")
    fi
    jq -c --argjson n "$2" '{n: $n, dir: .dir, cmd: .cmd, env: (.env // {})} + (if .parts then {parts: .parts} else {} end)' <<<"$step"
}

# Записи повтора шага n из журнала задания — в каталог записей, откуда их берёт dchk_collect_flaky.
# Строку может напечатать и код ветки: она лишь добавит имя в записку или покрасит набор хроническим
# флейком — зелёным красное она не сделает (код шага — маркер службы).
dchk_api_retry_records() {  # $1 = журнал, $2 = n
    local rec i=0
    [ -n "$DCHK_RETRY_HOST" ] || return 0
    while IFS= read -r rec; do
        i=$((i + 1))
        printf '%s' "$rec" > "$DCHK_RETRY_HOST/rec/api-$2-$i.json"
    done < <(sed -nE "s/^@@dchk retry $2 (\{.*\})\$/\1/p" "$1")
}

dchk_api_follow() {  # $1 = job_id, $2 = лог набора
    DCHK_API_JOB=$1
    dchk_api_exec job "$1" --follow >>"$2" 2>&1 &
    DCHK_API_PID=$!
    dchk_supervise "$DCHK_API_PID" "$2"
    if [ -n "$DCHK_REASON" ]; then
        dchk_api_stop
        return 1
    fi
    # Код клиента не судит: он ненулевой и у failed задания, и у оборванной связи.
    wait "$DCHK_API_PID" || true
    DCHK_API_PID=""
}

# Кончилось ли задание само (done|failed) — по его записи на втором сервере. Обрыв follow оставляет
# задание running: тогда маркеры неполны, а job остаётся снимать уборке.
dchk_api_ended() {  # $1 = job_id, $2 = лог
    local rec state
    rec=$(dchk_api job "$1" 2>>"$2") || { dchk_api_down job "$?"; return 1; }
    state=$(jq -r .state <<<"$rec")
    case "$state" in
        done|failed) DCHK_API_JOB=""; DCHK_API_STATE=$state ;;
        *) DCHK_REASON="задание на втором сервере не кончилось само (state $state)"; return 1 ;;
    esac
}

# Снять задание на втором сервере и отпустить клиента: брошенное там считало бы часы зря.
dchk_api_stop() {
    [ -z "$DCHK_API_JOB" ] || dchk_api cancel "$DCHK_API_JOB" >/dev/null 2>&1 || true
    if [ -n "$DCHK_API_PID" ]; then
        kill "$DCHK_API_PID" 2>/dev/null || true
        wait "$DCHK_API_PID" 2>/dev/null || true
    fi
    DCHK_API_PID=""; DCHK_API_JOB=""
}

# Уборка на любом исходе (зовётся из dchk_cleanup_suite): задание, потом загруженная работа.
dchk_api_cleanup() {
    dchk_api_stop
    [ -z "$DCHK_API_WORK" ] || dchk_api work-rm "$DCHK_API_WORK" >/dev/null 2>&1 || true
    DCHK_API_WORK=""
}

# Маркер стадии после строки $3: «строка rc секунд», пусто — нет, «спор» — их несколько с разным rc.
# s у службы дробное (%.1f).
dchk_api_marker() {  # $1 = лог, $2 = «install» или «step <n>», $3 = строка маркера прошлой стадии
    grep -nE "^@@exec1 $2 rc=[0-9]+ s=[0-9]+(\.[0-9]+)?\$" "$1" \
        | sed -E 's/^([0-9]+):.* rc=([0-9]+) s=([0-9.]+)$/\1 \2 \3/' \
        | awk -v at="$3" '$1 > at {if (n++ && $2 != rc) clash = 1; rc = $2; last = $0}
                          END {if (clash) print "спор"; else if (n) print last}'
}

# Итог по маркерам. Маркер — строка журнала, и код ветки может напечатать её сам. Служба
# пишет настоящий ПОСЛЕ стадии: подделка из вывода стадии стоит до него, а маркер раньше
# маркера предыдущей стадии напечатан её кодом — он не в счёт. Процесс, отпущенный шагом в фон,
# пишет и после настоящего: два маркера шага с разным rc — error. Шаг без маркера — error. Задание
# failed без единого ненулевого маркера служба сняла сама (потолок), и зелёный маркер в нём мог дописать
# тот же фоновый процесс: error, и в память не идёт ничего — потому записи копятся до конца разбора.
dchk_api_verdict() {  # $1 = JSON набора, $2 = лог, $3 = нужна ли установка (да|нет)
    local step n=0 name hash hit ran line rc sec at=0 free need red="" put
    local -a puts=()
    name=$(jq -r .name <<<"$1")
    # Отказ службы по диску — до старта набора: о коде ветки сказать нечего, это error.
    read -r free need < <(sed -nE 's/^@@exec1 refused disk free_gb=([0-9.]+) need_gb=([0-9.]+)$/\1 \2/p' "$2" | tail -1)
    [ -z "${need:-}" ] || { DCHK_REASON="диск на втором сервере: свободно $free ГБ, нужно $need"; return 1; }
    if [ "$3" = да ]; then
        read -r line rc sec <<<"$(dchk_api_marker "$2" install 0)"
        [ "$line" != спор ] || { DCHK_REASON="маркеры установки на втором сервере спорят: разный rc"; return 1; }
        [ -n "$line" ] || { DCHK_REASON="задание на втором сервере оборвано до итога установки"; return 1; }
        [ "$rc" = 0 ] || { DCHK_REASON="установка не прошла (код $rc)"; return 1; }
        at=$line
    fi
    while IFS= read -r step; do
        n=$((n + 1))
        hash=$(dchk_step_hash "$1" "$n")
        if hit=$(dchk_memo_find "$name" "$n" "$hash"); then
            say "шаг $n: из кэша ${DCHK_SUITE_KEY:0:12} (зелёный ${hit%%$'\t'*}, лог ${hit#*$'\t'})"
            DCHK_REMEMBERED=$(jq -c --argjson n "$n" --arg ts "${hit%%$'\t'*}" '. + [{step: $n, ts: $ts}]' <<<"$DCHK_REMEMBERED")
            DCHK_RESULT=passed; DCHK_PASSED=$((DCHK_PASSED + 1))
            continue
        fi
        read -r line rc sec <<<"$(dchk_api_marker "$2" "step $n" "$at")"
        if [ "$line" = спор ]; then
            DCHK_RESULT=error; DCHK_REASON="маркеры шага $n на втором сервере спорят: разный rc"
            break
        fi
        if [ -z "$line" ]; then
            DCHK_RESULT=error; DCHK_REASON="задание на втором сервере оборвано без итога шага $n"
            break
        fi
        at=$line
        [ "$rc" = 0 ] || red=1
        DCHK_RESULT=$(dchk_step_word "$rc")
        ! { dchk_has_parts "$1" "$n" && dchk_parts_oom "$2" "$n"; } || DCHK_RESULT=error
        dchk_api_retry_records "$2" "$n"
        dchk_step_flaky "$name" "$n" "$1" "$2"
        [ "$DCHK_RESULT" = passed ] || break
        DCHK_PASSED=$((DCHK_PASSED + 1))
        puts+=("$n $hash $sec")
    done < <(jq -c '.steps[]' <<<"$1")
    if [ "$DCHK_API_STATE" = failed ] && [ -z "$red" ]; then
        # Зелёным назван и последний шаг, а задание до конца не дошло: он не пройден.
        [ "$DCHK_RESULT" != passed ] || DCHK_PASSED=$((DCHK_PASSED - 1))
        DCHK_RESULT=error
        DCHK_REASON=${DCHK_REASON:-задание на втором сервере failed, а ненулевого маркера шага нет: зелёным маркерам веры нет}
        puts=()
    fi
    for put in ${puts[@]+"${puts[@]}"}; do
        read -r n hash sec <<<"$put"
        dchk_memo_put "$name" "$n" "$hash" "$2" "$sec"
    done
    ran=$DCHK_PASSED
    [ "$DCHK_RESULT" = passed ] || ran=$((ran + 1))
    DCHK_SKIPPED=$(( $(jq '.steps | length' <<<"$1") - ran ))
}

# Копия кода — на второй сервер, work_id в stdout. Плагин повтора едет в work рядом с кодом и сразу уходит
# из копии: набору без повтора он не нужен. Замок: наборы, идущие разом, делят одну копию.
dchk_api_upload() {
    local rc=0
    {
        flock 7
        # Имя в копии ветка могла занять ссылкой наружу: сперва снять его, каталог — только новый.
        rm -rf "$DCHK_UPLOAD/.dchk-retry"
        [ -z "$DCHK_RETRY_HOST" ] || { mkdir "$DCHK_UPLOAD/.dchk-retry" && cp "$DCHK_DIR/door_checks_retry.py" "$DCHK_UPLOAD/.dchk-retry/"; }
        dchk_api work-put "$DCHK_UPLOAD" 7>&- || rc=$?
        rm -rf "$DCHK_UPLOAD/.dchk-retry"
    } 7>"$DCHK_COPY.upload.lock"
    return "$rc"
}

# Тело набора на втором сервере: стенд не поддержан — отказ до любого вызова клиента, чтобы не
# получить ложно зелёное без стенда.
dchk_api_body() {  # $1 = JSON набора, $2 = лог, $3 = образ задания, $4 = поле image набора
    local spec job need=да rc=0
    [ "$(jq -r '.stand // "none"' <<<"$1")" != pg-redis ] \
        || { DCHK_REASON="стенд на втором сервере не поддержан (stand: pg-redis)"; return 1; }
    dchk_api_wait_mem "$2" || return 1
    dchk_api_live_limits "$2" "$1"
    DCHK_API_WORK=$(dchk_api_upload 2>>"$2") || { dchk_api_down work-put "$?"; DCHK_API_WORK=""; }
    [ -n "$DCHK_API_WORK" ] || return 1
    [ -z "$4" ] || need=нет
    # Клиент читает спеку из файла (--spec — путь), рядом с копией кода, не внутри неё.
    spec="$DCHK_COPY.$(jq -r .name <<<"$1").spec.json"
    dchk_api_spec "$1" "$4" > "$spec"
    job=$(dchk_api suite --image "$3" --work-id "$DCHK_API_WORK" --spec "$spec" 2>>"$2") || rc=$?
    rm -f "$spec"
    [ "$rc" = 0 ] || { dchk_api_down suite "$rc"; return 1; }
    dchk_api_follow "$job" "$2" || return 1
    dchk_api_ended "$job" "$2" || return 1
    dchk_api_verdict "$1" "$2" "$need"
}

# Образ набора: image — артефакт этапа B (переданный довод) или готовый образ; сети
# нет с самого run. Без image — база набора, сеть у установки.
dchk_suite_body() {  # $1 = JSON набора, $2 = лог, $3 = образ-артефакт, $4 = начало
    local name image img net pull_mode=""
    name=$(jq -r .name <<<"$1"); image=$(jq -r '.image // empty' <<<"$1")
    dchk_suite_limits "$1" "$4"
    dchk_ceiling_ok "$1" || return 1
    case "$image" in
        "") img=$(jq -r .base <<<"$1"); net="" ;;
        артефакт)
            img=$3; net=none; pull_mode=never
            [ -n "$img" ] || { DCHK_REASON="набор $name: образ артефакта не передан"; return 1; }
            ;;
        *) img=$image; net=none; pull_mode=never ;;
    esac
    DCHK_IMG=$img
    DCHK_SUITE_KEY=$(dchk_suite_key "$1")
    # Все шаги уже зелёны по этим входам — контейнер и установка не нужны.
    DCHK_MEMO_STEPS=true
    if dchk_memo_all "$1"; then
        say "набор $name: из кэша ${DCHK_SUITE_KEY:0:12} — не гоняется"
        DCHK_RESULT=passed
        dchk_steps "$1" "$2"
        return 0
    fi
    DCHK_MEMO_STEPS=$(jq -r '.independent_steps // false' <<<"$1")
    ! dchk_api_wanted "$name" || { dchk_retry_setup "$1"; dchk_api_body "$1" "$2" "$img" "$image"; return; }
    dchk_wait_host || return 1
    dchk_disk_gate "$2" || return 1
    dchk_retry_setup "$1"
    DCHK_CONT="$DCHK_PREFIX$DCHK_ID-$name"
    if [ "$(jq -r '.stand // "none"' <<<"$1")" = pg-redis ]; then
        dchk_stand_up "$2" || return 1
        # Готовый образ без установки встаёт сразу в сеть стенда; прочим сеть стенда
        # подключается после установки.
        [ -z "$image" ] || net=$DCHK_STAND_NET
    fi
    # Запуску — стена набора, не его timeout_s: образ base ещё тянется, а хост бывает занят.
    dchk_start "$DCHK_CONT" "$img" "$net" "$DCHK_CEILING" "$DCHK_CEILING" "$2" "$pull_mode" \
        || { DCHK_REASON="контейнер набора не запущен"; return 1; }
    if [ -z "$image" ]; then
        dchk_install "$1" "$2" || return 1
        dchk_switch_net "$2" || return 1
    fi
    dchk_steps "$1" "$2"
}

# Итог набора — файл в DCHK_RESULTS_DIR (через mv: родитель читает его, пока соседи идут).
dchk_suite() {  # $1 = JSON набора, $2 = sha8, $3 = образ-артефакт
    local name log started=$SECONDS
    name=$(jq -r .name <<<"$1")
    log="$DCHK_LOG_ROOT/$2-$name.log"
    : > "$log"
    DCHK_RESULT=error; DCHK_PASSED=0; DCHK_SKIPPED=$(jq '.steps | length' <<<"$1"); DCHK_REASON=""; DCHK_REMEMBERED="[]"; DCHK_FLAKY="[]"; DCHK_SUITE_KEY=""
    DCHK_SUITE_EXTRA="{}"; DCHK_HALTED=0
    dchk_full_load "$name"
    dchk_suite_body "$1" "$log" "$3" "$started" || true
    # Снят по красному соседу: о коде этого набора сказать нечего — в записку он не идёт, как не начатый.
    if [ "$DCHK_HALTED" = 1 ]; then
        dchk_cleanup_suite
        say "набор $name: остановлен — красный соседний набор (лог $log)"
        return 1
    fi
    # До журнала запусков: без плагина повтора он пишется, только если у набора шли части.
    dchk_parts_note "$name" "$log" "$1"
    dchk_flaky_run_put "$name"
    dchk_full_put "$name" "$log"
    dchk_cleanup_suite
    jq -cn --arg n "$name" --arg r "$DCHK_RESULT" --argjson p "$DCHK_PASSED" \
        --argjson s "$DCHK_SKIPPED" --argjson t "$((SECONDS - started))" --arg l "$log" --argjson m "$DCHK_REMEMBERED" --argjson fl "$DCHK_FLAKY" \
        --argjson x "$DCHK_SUITE_EXTRA" --argjson mem "${DCHK_MEM_MIN:-null}" --argjson load "$DCHK_LOAD_MAX" \
        '{name: $n, result: $r, passed: $p, skipped: $s, seconds: $t, log: $l, remembered: $m, flaky: $fl,
          mem_min_mb: $mem, load_max: $load} + $x' > "$DCHK_RESULTS_DIR/$name.tmp"
    mv "$DCHK_RESULTS_DIR/$name.tmp" "$DCHK_RESULTS_DIR/$name.json"
    case "$DCHK_RESULT" in
        passed) say "набор $name: passed" ;;
        failed)
            say "набор $name: failed — лог $log"
            # Красный шаг — первый непройденный: на нём прогон набора встал.
            [ "$(jq ".steps[$DCHK_PASSED].retry_off" <<<"$1")" != true ] \
                || say "набор $name, шаг $((DCHK_PASSED + 1)): повтора упавших тестов не было — cmd не один pytest без порога покрытия"
            ;;
        *) say "ОШИБКА: набор $name: ${DCHK_REASON:-не отработал (отказ docker)} — лог $log" ;;
    esac
    [ "$DCHK_RESULT" = passed ] || { [ -z "$DCHK_HALT" ] || : > "$DCHK_HALT"; return 1; }
}

# Контейнер и стенд убираются на любом исходе набора; копия кода живёт до конца прогона.
dchk_cleanup_suite() {
    dchk_api_cleanup
    if [ -n "$DCHK_CONT" ]; then
        dchk_remove_conts
        [ -z "$DCHK_PARTS_IMG" ] || docker rmi -f "$DCHK_PARTS_IMG" >/dev/null 2>&1 || true
        [ -z "$DCHK_PARTS_DIR" ] || rm -rf "$DCHK_PARTS_DIR"
    fi
    DCHK_CONT=""; DCHK_PARTS_IMG=""; DCHK_PARTS_DIR=""
    [ -z "$DCHK_RETRY_HOST" ] || rm -rf "$DCHK_RETRY_HOST"
    DCHK_RETRY_HOST=""
    dchk_stand_down
}

# Файл проверок — из коммита, а не из распакованной копии: ссылка ветки увела бы чтение на файл хоста.
# Ссылку внутри дерева разрешает сам git, ссылка наружу — отказ.
dchk_checks_file() {  # $1 = sha, $2 = куда
    local object
    object=$(git -C "$PRODUCT_REPO" cat-file --batch-check='%(objecttype) %(objectname)' --follow-symlinks \
        <<<"$1:$STACK_CHECKS_FILE" 2>/dev/null) || return 1
    case "$object" in "blob "*) git -C "$PRODUCT_REPO" cat-file blob "${object#blob }" > "$2" ;; *) return 1 ;; esac
}

dchk_file_sha() {  # $1 = sha → хэш файла проверок в этом коммите
    local tmp rc=0
    tmp=$(mktemp)
    dchk_checks_file "$1" "$tmp" \
        && python3 "$DOOR_CHECKS_PY" хэш-файла "$tmp" || rc=$?
    rm -f "$tmp"
    return "$rc"
}

dchk_copy() {  # $1 = sha; копия ровно из sha, без неотслеживаемого из клона
    local tarball tree rc=0
    mkdir -p "$DCHK_WORK_ROOT" "$DCHK_LOG_ROOT"
    # Файлы копии пишет и пользователь контейнера: прочим на хосте в неё хода нет. Каталог чужой — остаётся как был.
    chmod 700 "$DCHK_WORK_ROOT" 2>/dev/null || true
    DCHK_COPY="$DCHK_WORK_ROOT/${1:0:8}-$DCHK_ID"
    DCHK_UPLOAD="$DCHK_COPY.upload"
    DCHK_RESULTS_DIR="$DCHK_COPY.results"
    tarball="$DCHK_COPY.tar"
    mkdir "$DCHK_COPY" "$DCHK_RESULTS_DIR"
    # Через файл: конвейер скрыл бы отказ git archive за успехом tar. Уступчиво к
    # процессору и диску: копия большого продукта не должна тормозить боевые службы.
    nice -n "$STACK_CHECK_NICE" ionice -c2 -n7 git -C "$PRODUCT_REPO" archive -o "$tarball" "$1" || rc=$?
    for tree in "$DCHK_COPY" ${STACK_REMOTE_API_SUITES:+"$DCHK_UPLOAD"}; do
        [ "$rc" != 0 ] || { mkdir -p "$tree" && nice -n "$STACK_CHECK_NICE" ionice -c2 -n7 tar -x -C "$tree" -f "$tarball"; } || rc=$?
    done
    rm -f "$tarball"
    return "$rc"
}

# Записка пишется всегда: и когда наборы не отработали вовсе (reason вместо suites).
dchk_emit() {  # $1 = исход, $2 = data JSON
    HARNESS_TASK=- HARNESS_LOG_DIR="${HARNESS_LOG_DIR:-$LOG_DIR}" \
        harness_event deploy-checks scripts/lib/door_checks.sh deploy.checks "$1" --json "$2"
}

dchk_note_broken() {  # $1 = sha, $2 = ветка, $3 = причина
    dchk_emit error "$(jq -cn --arg sha "$1" --arg branch "$2" --arg reason "$3" \
        '{sha: $sha, branch: $branch, tests: "error", reason: $reason}')"
    DCHK_TESTS=error
    say "ОШИБКА: тесты ветки $2 по ${1:0:8}: error — $3"
}

dchk_note() {  # $1 sha, $2 ветка, $3 хэш файла, $4 JSON выбранных имён, $5 секунд
    local only payload data
    # Без кавычек: пустой ключ — ни одного слова, а не одно пустое.
    # shellcheck disable=SC2086
    only=$(jq -cn '$ARGS.positional' --args ${STACK_CHECKS_ONLY:-})
    payload=$(jq -cn --arg sha "$1" --arg branch "$2" --arg fsha "$3" --argjson only "$only" \
        --argjson selected "$4" --argjson suites "$DCHK_RESULTS" --argjson mem "${DCHK_MEM_MIN:-0}" \
        --argjson load "$DCHK_LOAD_MAX" --argjson sec "$5" \
        '{sha: $sha, branch: $branch, checks_file_sha: $fsha, selected: $selected, only: $only,
          suites: $suites, mem_min_mb: $mem, load_max: $load, seconds: $sec}')
    data=$(python3 "$DOOR_CHECKS_PY" записка-собрать <<<"$payload") \
        || { dchk_note_broken "$1" "$2" "записка не собрана"; return; }
    DCHK_TESTS=$(jq -r .tests <<<"$data")
    dchk_emit "$([ "$DCHK_TESTS" = success ] && echo ok || echo error)" "$data"
}

dchk_any_failed() {
    cat "$DCHK_RESULTS_DIR"/*.json 2>/dev/null | jq -se 'any(.result != "passed")' >/dev/null
}

# Наборы один за другим в своей подоболочке, до первого красного. TERM (обрыв двери) убирает
# начатое: контейнер, стенд, образ частей, задание на втором сервере.
dchk_chain() {  # $1 = sha8, $2 = образ-артефакт, $3.. = JSON наборов
    local sha8=$1 artifact=$2 suite
    shift 2
    trap - EXIT
    trap 'dchk_cleanup_suite; exit 143' INT TERM
    for suite in "$@"; do
        ! dchk_any_failed || return 0
        dchk_suite "$suite" "$sha8" "$artifact" || return 0
    done
}

# Идущие местные наборы — в DCHK_LOCAL; ни одного — метка выпуска снята: набор на втором сервере здешних
# мест не ест.
dchk_local_refresh() {
    local pid
    local -a alive=()
    for pid in ${DCHK_LOCAL[@]+"${DCHK_LOCAL[@]}"}; do ! kill -0 "$pid" 2>/dev/null || alive+=("$pid"); done
    DCHK_LOCAL=(${alive[@]+"${alive[@]}"})
    [ "${#DCHK_LOCAL[@]}" -gt 0 ] || dchk_mark_drop
}

# Ждать, пока в очереди идёт не меньше $1 наборов. wait -n отзывается и на соседнюю цепочку
# второго сервера, поэтому счёт — по живым pid, а не по числу отзывов.
dchk_queue_wait() {  # $1 = сколько мест занято — ждать
    local pid
    local -a alive
    while :; do
        dchk_local_refresh
        alive=()
        for pid in ${DCHK_QUEUE[@]+"${DCHK_QUEUE[@]}"}; do ! kill -0 "$pid" 2>/dev/null || alive+=("$pid"); done
        DCHK_QUEUE=(${alive[@]+"${alive[@]}"})
        [ "${#DCHK_QUEUE[@]}" -ge "$1" ] || return 0
        wait -n || true
    done
}

# Очередь — до STACK_CHECK_PARALLEL наборов разом; память и нагрузку каждый ждёт сам до старта
# (dchk_wait_host). Первый не passed — новые не стартуют, идущие доживают: их итог нужен записке.
# При dchk_concurrent наборы второго сервера в очередь не встают: идут своей цепочкой СРАЗУ, рядом с местными, и
# первый красный любого вида снимает идущие (DCHK_HALT, его видит присмотр).
dchk_run_suites() {  # $1 = JSON выбранных, $2 = sha8, $3 = образ-артефакт
    local suite is_remote
    local -a suites remote=()
    DCHK_QUEUE=(); DCHK_LOCAL=()
    mapfile -t suites < <(jq -c '.[]' <<<"$1")
    if dchk_concurrent; then
        DCHK_HALT="$DCHK_COPY.halt"
        for suite in "${suites[@]}"; do ! dchk_api_wanted "$(jq -r .name <<<"$suite")" || remote+=("$suite"); done
        if [ "${#remote[@]}" -gt 0 ]; then
            dchk_chain "$2" "$3" "${remote[@]}" &
            DCHK_JOBS+=("$!")
        fi
    fi
    for suite in "${suites[@]}"; do
        is_remote=""
        ! dchk_api_wanted "$(jq -r .name <<<"$suite")" || is_remote=1
        [ -z "$is_remote" ] || ! dchk_concurrent || continue
        dchk_queue_wait "$STACK_CHECK_PARALLEL"
        ! dchk_any_failed || break
        [ -n "$is_remote" ] || dchk_mark_take
        dchk_chain "$2" "$3" "$suite" &
        DCHK_JOBS+=("$!"); DCHK_QUEUE+=("$!")
        [ -n "$is_remote" ] || DCHK_LOCAL+=("$!")
    done
    dchk_queue_wait 1
    wait
    DCHK_JOBS=()
}

# Итоги файлами — в записку, в порядке выбранных; память — минимум, нагрузка — максимум.
dchk_collect() {  # $1 = JSON имён выбранных
    local all name
    all=$(while IFS= read -r name; do
              cat "$DCHK_RESULTS_DIR/$name.json" 2>/dev/null
          done < <(jq -r '.[]' <<<"$1") | jq -cs '.')
    DCHK_RESULTS=$(jq -c 'map(del(.mem_min_mb, .load_max))' <<<"$all")
    DCHK_MEM_MIN=$(jq '[.[].mem_min_mb // empty] | min // 0' <<<"$all")
    DCHK_LOAD_MAX=$(jq '[.[].load_max // 0] | max // 0' <<<"$all")
}

# Лок общий для проверок: две сразу — двойная нагрузка на сервер. Держится на fd 6
# до конца прогона (подоболочка двери его и отпускает).
dchk_lock() {
    local lock="$LOG_DIR/locks/checks.lock"
    mkdir -p "$LOG_DIR/locks"
    exec 6>>"$lock"
    flock -n 6 || { say "занято: идёт проверка $(cat "$lock" 2>/dev/null)"; return 1; }
    printf 'pid %s с %s\n' "$$" "$(date '+%H:%M:%S')" > "$lock"
}

# STACK_CHECK_FAST_FIRST=1 — быстрые первыми, по истории записок; иначе порядок файла проверок.
dchk_order() {
    [ "${STACK_CHECK_FAST_FIRST:-}" = 1 ] || { cat; return; }
    python3 "$DOOR_CHECKS_PY" по-длительности "${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-checks.jsonl"
}

dchk_run() {  # $1 = sha, $2 = ветка, $3 = образ-артефакт
    local sha=$1 started=$SECONDS fsha all names total chosen checks
    dchk_keys_ok || return 1
    dchk_lock || return 1
    DCHK_SHA=$sha
    DCHK_ID="${DEPLOY_CHECK_RUN_ID:-$$-$(date +%s)}"
    DCHK_WORK_ROOT="${DEPLOY_CHECK_WORK_ROOT:-/var/tmp/door-checks}"
    DCHK_LOG_ROOT="${DEPLOY_CHECK_LOG_ROOT:-$LOG_DIR/door-checks}"
    DCHK_RESULTS="[]"; DCHK_MEM_MIN=""; DCHK_LOAD_MAX=0
    DCHK_PREFIX=$(dchk_prefix)
    trap dchk_cleanup EXIT
    trap 'dchk_cleanup; exit 143' INT TERM
    # Дерево коммита — ключ набора без paths (dchk_suite_key); пусто — памяти нет.
    DCHK_MEMO_KEY=$(git -C "$PRODUCT_REPO" rev-parse "$sha^{tree}" 2>/dev/null) || DCHK_MEMO_KEY=""
    # Файлы памяти — сотни байт; старше недели код уже не повторится.
    find "$DCHK_LOG_ROOT" -maxdepth 1 -name 'memo-*.jsonl' -mtime +7 -delete 2>/dev/null || true
    dchk_sweep_orphans
    fsha=$(dchk_file_sha "$sha") || { dchk_note_broken "$sha" "$2" "файла $STACK_CHECKS_FILE в коммите нет (или это ссылка за пределы дерева)"; return 1; }
    dchk_copy "$sha" || { dchk_note_broken "$sha" "$2" "копия кода не снята"; return 1; }
    checks="$DCHK_COPY.checks.yaml"
    # shellcheck disable=SC2015
    dchk_checks_file "$sha" "$checks" \
        && all=$(python3 "$DOOR_CHECKS_PY" наборы "$checks") \
        && chosen=$(python3 "$DOOR_CHECKS_PY" наборы "$checks" ${STACK_CHECKS_ONLY:+--только "$STACK_CHECKS_ONLY"}) \
        && chosen=$(dchk_order <<<"$chosen") \
        || { dchk_note_broken "$sha" "$2" "файл проверок не разобран"; return 1; }
    dchk_remote_names_ok "$all" || { dchk_note_broken "$sha" "$2" "$DCHK_REASON"; return 1; }
    names=$(jq -c '[.[].name]' <<<"$chosen"); total=$(jq length <<<"$all")
    say "порядок наборов$(! dchk_concurrent || echo " (второй сервер — сразу и рядом)"): $(jq -r 'join(" ")' <<<"$names")"
    dchk_run_suites "$chosen" "${sha:0:8}" "${3:-}"
    dchk_collect "$names"
    dchk_note "$sha" "$2" "$fsha" "$names" "$((SECONDS - started))"
    say "тесты ветки $2 по ${sha:0:8}: $DCHK_TESTS (наборов $(jq length <<<"$names") из $total)"
    dchk_flaky_summary
    [ "$DCHK_TESTS" = success ]
}

# Этап тестов: код 0 только при success. Своя подоболочка: лок, trap и состояние
# прогона не протекают в зовущего.
door_checks_run() {  # $1 = sha, $2 = ветка, $3 = образ-артефакт <образ>:<sha12> (необязательно)
    ( dchk_run "$@" )
}

# Записка success по тройке (sha, хэш файла проверок, только): «путь<TAB>ts» или пусто.
dchk_note_for() {  # $1 = sha
    local fsha
    fsha=$(dchk_file_sha "$1") || return 0
    python3 "$DOOR_CHECKS_PY" записка "${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-checks.jsonl" "$1" "$fsha" "${STACK_CHECKS_ONLY:-}"
}

# Записка success избавляет от повторного прогона: наборы не гоняются, код 0.
door_checks_cached() {  # $1 = sha, $2 = ветка, $3 = образ-артефакт
    local found
    found=$(dchk_note_for "$1")
    if [ -n "$found" ]; then
        say "по записке: тесты ветки $2 по ${1:0:8} уже success (${found//$'\t'/ от }) — наборы не гоняются заново"
        return 0
    fi
    door_checks_run "$@"
}

# Есть ли записка success на этот sha: выкат тогда не собирает и не гоняет наборы заново.
door_checks_noted() {  # $1 = sha
    [ -n "$(dchk_note_for "$1")" ]
}
