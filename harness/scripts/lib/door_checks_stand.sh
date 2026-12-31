# shellcheck shell=bash
# door_checks_stand.sh — часть тестового этапа двери (door_checks.sh): уборка прогона и сирот, стенд Postgres и Redis во внутренней сети.
# Сама не запускается: её подключает door_checks.sh.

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

DOOR_PARTS_READ+=" checks_stand"   # последняя строка части: её ждёт door_parts_whole
