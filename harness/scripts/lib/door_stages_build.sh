# shellcheck shell=bash
# door_stages_build.sh — часть этапов выката (door_stages.sh): база сверки секретов, сборка образов, их теги и продвижение в :latest.
# Сама не запускается: её подключает door_stages.sh.

# Этап X: от какого коммита судить секреты. Базой служит sha прошлого ЖИВОГО выката (его уже
# судили тогда), а не последний тег deploy-*: тег ставится и проваленному выкату, а main может
# нести непроверенное. Ставит RANGE_BASE; пусто — живого выката нет или его sha не предок
# выкатываемого (force-push продукта): диапазон не построить, судится весь репозиторий.
secrets_base() {
    local base
    base=$(last_live_release | cut -d' ' -f2)
    RANGE_BASE=""
    [ -n "$base" ] && [ -n "${DEPLOY_SHA:-}" ] || return 0
    if git -C "$PRODUCT_TREE" merge-base --is-ancestor "$base" "$DEPLOY_SHA" 2>/dev/null; then
        RANGE_BASE=$base
    fi
}

# Снимок образов: точка отката ДО сборки. STACK_IMAGES — имена образов через пробел
# (данные). Пусто — отката не будет, и это говорится вслух, а не выясняется в момент аварии.
snapshot_images() {
    local img
    ROLLBACK_READY=0
    if [ -n "${STACK_IMAGES:-}" ]; then
        for img in $STACK_IMAGES; do
            if docker image inspect "$img:latest" >/dev/null 2>&1; then
                docker tag "$img:latest" "$img:previous"
                ROLLBACK_READY=1
            fi
        done
        [ "$ROLLBACK_READY" = 1 ] && say "снимок: образы помечены :previous" \
            || say "снимок: образов :latest ещё нет (первый выкат) — откатываться не на что"
    else
        say "STACK_IMAGES пуст — снимка для отката нет; заполни при первом продукте"
    fi
}

# Смена манифестов зависимостей → --no-cache. CLAUDE.md §9: после изменения
# зависимостей — только --no-cache. Сравниваем манифесты с прошлым тегом выката; нет
# прошлого тега — считаем смену была (ошибиться в сторону --no-cache дешевле, чем
# собрать со старым кэшем). Ставит NOCACHE и NOCACHE_SERVICES: службы, чей манифест сменился по
# карте STACK_MANIFESTS_BY_SERVICE; пусто — без кэша все (карты нет или сменился манифест вне неё).
need_nocache() {
    local manifests="${STACK_MANIFESTS:-requirements.txt package.json package-lock.json Dockerfile docker-compose.yml}"
    local prev_tag m changed
    local -a specs=()
    NOCACHE=0
    NOCACHE_SERVICES=""
    if git rev-parse --git-dir >/dev/null 2>&1; then
        # -refname, не -creatordate: у lightweight-тегов creatordate — дата КОММИТА,
        # не выката, и порядок врал; имена deploy-ГГГГММДД-ЧЧММСС датированы —
        # лексикографика надёжна (К-3). Сборка идёт до тега этого выката: первая строка — прошлый.
        prev_tag=$(git tag -l 'deploy-*' --sort=-refname | sed -n 1p)
        if [ -z "$prev_tag" ]; then
            NOCACHE=1
            say "прошлого тега выката нет — сборка с --no-cache (первый выкат)"
        else
            for m in $manifests; do specs+=("*$m"); done
            for m in ${STACK_MANIFESTS_BY_SERVICE:-}; do specs+=("${m#*=}"); done
            changed=$(git -c core.quotepath=false diff --name-only "$prev_tag" HEAD -- "${specs[@]}" 2>/dev/null) || changed="?"
            [ -z "$changed" ] || nocache_services_of "$prev_tag" $changed
        fi
    else
        NOCACHE=1
    fi
}

# Сменившиеся манифесты → NOCACHE=1 и службы по карте «служба=путь». Манифест вне карты (Dockerfile
# в корне, docker-compose.yml) рвёт кэш всем: ошибаться в сторону --no-cache дешевле (§9).
nocache_services_of() {  # $1 = прошлый тег выката, дальше — пути сменившихся манифестов
    local prev_tag=$1 path pair hit
    shift
    NOCACHE=1
    for path in "$@"; do
        hit=""
        for pair in ${STACK_MANIFESTS_BY_SERVICE:-}; do
            [ "${pair#*=}" != "$path" ] || hit="$hit ${pair%%=*}"
        done
        if [ -z "$hit" ]; then
            NOCACHE_SERVICES=""
            say "манифест зависимостей изменился с $prev_tag ($path) — сборка с --no-cache всех служб"
            return 0
        fi
        NOCACHE_SERVICES="$NOCACHE_SERVICES$hit"
    done
    NOCACHE_SERVICES=$(printf '%s\n' $NOCACHE_SERVICES | awk '!seen[$0]++' | paste -sd' ')
    say "манифесты зависимостей изменились с $prev_tag ($*) — --no-cache службам: $NOCACHE_SERVICES"
}

# Образ выката адресуется sha12: сборка, тесты, продвижение в :latest говорят об одном образе.
# Ставит IMAGE_SHA12 (пуст, когда у выката нет sha). IMAGE_TAG видит только команда сборки
# (door_build): остальные шаги, откат и подъём откатанного стека его не видят — IMAGE_TAG
# проваленного выката поднял бы в откате ту самую сборку, от которой откат уходит.
set_image_sha12() {
    IMAGE_SHA12=""
    [ -z "${DEPLOY_SHA:-}" ] || IMAGE_SHA12="${DEPLOY_SHA:0:12}"
}

image_id() { docker image inspect --format '{{.Id}}' "$1" 2>/dev/null || true; }

# Что лежало под :<sha12> и :latest до сборки: повторный выкат того же sha находит свой :<sha12>
# уже занятым, и только сравнение id скажет, положила ли сборка свежий образ под этот тег.
declare -A PREBUILD_TAGGED=() PREBUILD_LATEST=()
remember_prebuild() {
    local img
    for img in ${STACK_IMAGES:-}; do
        PREBUILD_TAGGED[$img]=$(image_id "$img:$IMAGE_SHA12")
        PREBUILD_LATEST[$img]=$(image_id "$img:latest")
    done
}

# Одна сборка на выкат. IMAGE_TAG=<sha12> уходит в команду сборки: compose продукта кладёт
# образ под этим тегом, и тот же образ потом проверяется тестами, продвигается в :latest и
# служит адресом отката (promote_images). Сборка идёт ДО «Да» (§5.1): прод она не трогает —
# службы поднимает STACK_RELEASE_CMD после миграций (door_preflight отказывает иначе).
# Службы без кэша получают NOCACHE_SERVICES (пусто — все), затем при частичном списке обычная
# сборка собирает всё: только что собранные службы берут слои из кэша, а списка «прочих» не нужно.
build_product() {
    build_disk_ok
    if [ "$NOCACHE" = 1 ] && [ -n "${STACK_BUILD_NOCACHE_CMD:-}" ]; then
        say "сборка (--no-cache${NOCACHE_SERVICES:+: $NOCACHE_SERVICES}): $STACK_BUILD_NOCACHE_CMD"
        NOCACHE_SERVICES="$NOCACHE_SERVICES" door_build "$STACK_BUILD_NOCACHE_CMD" || build_failed
        [ -n "$NOCACHE_SERVICES" ] || return 0
    else
        [ "$NOCACHE" = 1 ] && say "STACK_BUILD_NOCACHE_CMD пуст — иду обычной сборкой (заполни в harness.conf)"
    fi
    say "сборка: $STACK_BUILD_CMD"
    door_build "$STACK_BUILD_CMD" || build_failed
}

# Упавшая сборка могла успеть сдвинуть :latest (compose без ${IMAGE_TAG}): непроверенный образ не
# должен остаться тем, что поднимет следующий подъём служб.
build_failed() {
    local img
    say "сборка упала ($DOOR_WHY)"
    door_show_out
    for img in ${STACK_IMAGES:-}; do
        if latest_moved "$img"; then
            say "сборка сдвинула $img:latest — возвращаю прежний"
            restore_latest "$img"
        fi
    done
    exit 1
}

# Порог свободного места каталога docker до сборки: сборка, упавшая на ENOSPC посреди слоя,
# оставляет диск забитым и называет причиной чужую строку.
build_disk_ok() {
    local dir free
    [ -n "${STACK_BUILD_MIN_FREE_MB:-}" ] || return 0
    dir=$(docker info -f '{{.DockerRootDir}}' 2>/dev/null) || dir=""
    free=$(df -Pm -- "${dir:-/var/lib/docker}" 2>/dev/null | awk 'NR == 2 { print $4 }') || free=""
    [[ $free =~ ^[0-9]+$ ]] && [ "$free" -ge "$STACK_BUILD_MIN_FREE_MB" ] && return 0
    say "ОШИБКА: свободно в ${dir:-/var/lib/docker} ${free:-?} МБ, порог STACK_BUILD_MIN_FREE_MB $STACK_BUILD_MIN_FREE_MB — сборка упала бы на ENOSPC, выкат отменён до сборки"
    exit 1
}

# :latest сдвинут сборкой: id сейчас не тот, что был до неё (PREBUILD_LATEST).
latest_moved() {  # $1 = образ
    local latest
    latest=$(image_id "$1:latest")
    [ -n "$latest" ] && [ "$latest" != "${PREBUILD_LATEST[$1]}" ]
}

# Сверка после сборки: под каждым $img:$sha12 из STACK_IMAGES — образ ЭТОЙ сборки. Compose без
# ${IMAGE_TAG} кладёт образ прямо в :latest — тогда он помечается :sha12 ретегом (без метки
# откату не на что вернуться), и это говорится вслух: такая сборка уже сдвинула :latest до «Да».
# Тег, не тронутый сборкой, и :latest, сдвинутый ею, — именно этот случай, даже если тег занят
# образом прошлой сборки того же sha. Нет ни того, ни другого — выкат отменён: службы не трогались.
label_built_images() {
    local img tagged
    [ -n "${STACK_IMAGES:-}" ] && [ -n "$IMAGE_SHA12" ] || return 0
    for img in $STACK_IMAGES; do
        tagged=$(image_id "$img:$IMAGE_SHA12")
        if latest_moved "$img" && [ "$tagged" = "${PREBUILD_TAGGED[$img]}" ]; then
            say "ВНИМАНИЕ: compose не знает IMAGE_TAG — сборка положила $img прямо в :latest, помечаю :$IMAGE_SHA12 ретегом; положи образ под \${IMAGE_TAG} в compose продукта"
            docker tag "$img:latest" "$img:$IMAGE_SHA12"
            restore_latest "$img"
        elif [ -z "$tagged" ]; then
            say "ОШИБКА: сборка не дала образа $img:$IMAGE_SHA12 (и :latest не сдвинут) — выкат отменён, службы не трогались"
            exit 1
        fi
    done
}

# До «Да» :latest прода стоит на том, что было до сборки: образ выката живёт под :<sha12>,
# а в :latest его ставит только promote_images. Прежнего :latest не было (первый выкат) — метка
# снимается: иначе снимок следующего выката счёл бы неодобренную сборку откатом. Образ держит :sha12.
restore_latest() {  # $1 = образ
    if [ -n "${PREBUILD_LATEST[$1]}" ]; then
        docker tag "${PREBUILD_LATEST[$1]}" "$1:latest"
    else
        docker image rm "$1:latest" >/dev/null
    fi
}

# id образов выката по порядку STACK_IMAGES: их пишет итог выката, по ним идёт откат.
capture_image_ids() {
    local img
    IMAGE_IDS=""
    [ -n "$IMAGE_SHA12" ] || return 0
    for img in ${STACK_IMAGES:-}; do IMAGE_IDS="$IMAGE_IDS $(image_id "$img:$IMAGE_SHA12")"; done
    IMAGE_IDS=${IMAGE_IDS# }
}

# Уборка тегов :<sha12> после зелёного выката: их копит каждая сборка, и `--проверка` тоже, а в журнал
# итогов проверки не попадают — поэтому предмет берётся из docker, а журнал говорит, что оставить:
# текущий выкат, STACK_KEEP_RELEASE_TAGS (пусто — 3, 0 — уборки нет) прошлых живых и «был живым».
# Прошлые считаются по разным sha: три выката одного коммита подряд — один выпуск, и счёт по
# строкам журнала оставил бы откат без прошлого выпуска. Снимается только тег; образ
# под :latest или :previous остаётся под ними. Журнал итогов пуст или не прочтён — судить нечем,
# не снимается ничего. Образ под DOCKER_SWEEP_PROTECT цел; не назвал уборщик защищённых — не
# снимается ничего. Сбой снятия выкат не валит: прод уже жив.
prune_release_tags() {
    local count=${STACK_KEEP_RELEASE_TAGS:-3} keep recent img tag protected
    [ "$count" != 0 ] && [ -n "${STACK_IMAGES:-}" ] && [ -n "$IMAGE_SHA12" ] || return 0
    recent=$(jq -nrR --arg now "$IMAGE_SHA12" --argjson count "$count" '
        [inputs | fromjson? | .data? | select(type == "object" and ((.["итог"] // "") | tostring | startswith("выкачено")))
         | .sha // empty | tostring | .[0:12]] | reverse
        | reduce .[] as $sha ([]; if $sha == $now or any(.[]; . == $sha) then . else . + [$sha] end)
        | .[:$count][]' "${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-results.jsonl" 2>/dev/null) || recent=""
    [ -n "$recent" ] || { say "уборка тегов: прошлых живых выкатов в журнале итогов нет — теги не тронуты"; return 0; }
    protected=$(protected_refs) \
        || { say "ВНИМАНИЕ: уборка тегов: образы под DOCKER_SWEEP_PROTECT не названы (${protected:-нет ответа}) — теги не тронуты"; return 0; }
    keep=" $IMAGE_SHA12 $(live_sha) $(printf '%s ' $recent)"
    for img in $STACK_IMAGES; do
        for tag in $(docker image ls "$img" --format '{{.Tag}}' 2>/dev/null | grep -xE '[0-9a-f]{12}' || true); do
            [[ $keep == *" $tag "* ]] && continue
            grep -qxF -- "$img:$tag" <<<"$protected" && continue
            docker image rm "$img:$tag" >/dev/null 2>&1 || say "ВНИМАНИЕ: уборка тегов: $img:$tag не снят"
        done
    done
}

# «образ:тег» под DOCKER_SWEEP_PROTECT. Судит уборщик docker: правило защиты у него и у двери одно.
protected_refs() {
    [ -n "${DOCKER_SWEEP_PROTECT:-}" ] || return 0
    python3 -I "$SCRIPT_DIR/docker-sweep.py" --защищённые --защита "$DOCKER_SWEEP_PROTECT"
}

# sha12 записи «был живым»; нет записи — пусто.
live_sha() {
    local file
    file=$(live_file) || return 0
    jq -r '.sha // empty' "$file" 2>/dev/null || true
}

# Продвижение в прод: образ выката становится :latest — после «Да», дампа и тега, до миграций.
promote_images() {
    local img
    [ -n "${STACK_IMAGES:-}" ] && [ -n "$IMAGE_SHA12" ] || return 0
    IMAGES_PROMOTED=1
    for img in $STACK_IMAGES; do
        docker tag "$img:$IMAGE_SHA12" "$img:latest"
    done
    say "образы :$IMAGE_SHA12 продвинуты в :latest"
}

DOOR_PARTS_READ+=" stages_build"   # последняя строка части: её ждёт door_parts_whole
