# shellcheck shell=bash
# door_stages_run.sh — часть этапов выката (door_stages.sh): исполнитель шагов под потолком и шаги прода: pull, сборка, тесты, скан, миграции, службы, смоук.
# Сама не запускается: её подключает door_stages.sh.

# Шаг под потолком: timeout снимает и зависший шаг, и его детей; дескрипторы локов (6, 7, 8)
# закрыты, чтобы пережившая нас служба не держала лок. Вывод идёт в файл, а не в конвейер:
# потомок с открытым концом конвейера подвесил бы дверь. Шаг идёт фоном и дверь его ждёт `wait`:
# сигнал (TERM, HUP, INT) прерывает `wait` сразу, а не после шага, и door_on_exit снимает шаг.
DOOR_STEP_PID=""   # шаг, идущий сейчас; его снимает door_on_exit
DOOR_STEP_OUT=""   # файл вывода этого шага
door_run_limited() {  # $1 имя шага, $2 каталог, $3 пользователь|пусто, $4 команда → код шага
    local limit rc=0 runner=() started=$SECONDS
    limit=$(door_limit_of "$1")
    DOOR_STEP_OUT=$(mktemp)
    [ -z "$3" ] || runner=(sudo -n -u "$3")
    timeout -k 30 "$limit" ${runner[@]+"${runner[@]}"} bash -c "cd $(printf '%q' "$2") && $4" \
        >"$DOOR_STEP_OUT" 2>&1 </dev/null 6>&- 7>&- 8>&- &
    DOOR_STEP_PID=$!
    wait "$DOOR_STEP_PID" || rc=$?
    DOOR_STEP_PID=""
    cat "$DOOR_STEP_OUT" >> "$DEPLOY_LOG"
    DOOR_OUT=$(tail -n 20 "$DOOR_STEP_OUT")
    rm -f "$DOOR_STEP_OUT"
    # 137 — KILL чей угодно: потолком он назван, только если шаг до потолка дожил.
    [ "$rc" != 137 ] || [ "$((SECONDS - started))" -lt "$limit" ] || rc=124
    case "$rc" in
        0) DOOR_WHY="" ;;
        124) DOOR_WHY="потолок $limit с" ;;
        137) DOOR_WHY="снят KILL до потолка $limit с (нехватка памяти или чужой сигнал)" ;;
        *) DOOR_WHY="код $rc: $(tail -n 1 <<<"$DOOR_OUT" | cut -c1-200)" ;;
    esac
    return "$rc"
}

door_show_out() { [ -z "$DOOR_OUT" ] || printf '%s\n' "$DOOR_OUT" | sed 's/^/    | /'; }

# Дерево прода отдельное от клона двери (случай CF) — только тогда pull и грязь прода имеют смысл;
# иначе шаги идут в дереве двери, как шли.
separate_prod_tree() {
    [ -n "${PRODUCT_PATH:-}" ] && [ "$(readlink -f -- "$PRODUCT_PATH")" != "$(readlink -f -- "$PRODUCT_TREE")" ]
}
prod_dir() { if separate_prod_tree; then printf '%s' "$PRODUCT_PATH"; else printf '%s' "$PRODUCT_TREE"; fi; }

door_step() { door_run_limited "$1" "$(prod_dir)" "${STACK_RUN_AS:-}" "$2"; }
door_build() { IMAGE_TAG="$IMAGE_SHA12" door_run_limited build "$PRODUCT_TREE" "" "$1"; }

# Репозиторий дерева прода читается от того же пользователя, что и шаги: права и «чужое
# владение» у них одни.
prod_git() {
    if [ -n "${STACK_RUN_AS:-}" ]; then
        sudo -n -u "$STACK_RUN_AS" git -C "$PRODUCT_PATH" --no-optional-locks "$@"
    else
        git -C "$PRODUCT_PATH" --no-optional-locks "$@"
    fi
}

# Файлы, которые правили на проде руками и которые меняет входящий sha: pull упал бы на
# них ПОСЛЕ пуша, и main ушёл бы вперёд прода. Код ≠ 0 — репозиторий не ответил: молчание
# упавшей команды прочлось бы как «чисто».
prod_dirt() {
    local own head incoming
    head=$(prod_git rev-parse HEAD 2>/dev/null) || return 1
    own=$(prod_git -c core.quotepath=false status --porcelain --untracked-files=all 2>/dev/null) || return 1
    incoming=$(git -C "$PRODUCT_TREE" -c core.quotepath=false diff --name-only "$head" "$DEPLOY_SHA" 2>/dev/null) || return 1
    comm -12 <(cut -c4- <<<"$own" | sort -u) <(sort -u <<<"$incoming")
}

# Отказ до пуша, когда у выката уже есть тег (под локом): прод не тронут, и итог называется
# «отказ», а не «ВЫКАТ ПРОВАЛЕН» — тем словом ловушка выхода помечает выкат, уже трогавший прод.
refuse_after_tag() {  # $1 = причина
    [ "$RESULT_ARMED" = 0 ] || record_result error "отказ: $1, прод не тронут"
    exit 1
}

# Дважды: до дампа (отказ ничего не оставляет) и под локом после тега (дамп снимался минуты,
# и за это время на проде могли править). После дампа дамп остаётся, в хранилище пуша нет.
prod_dirt_gate() {
    local dirt
    separate_prod_tree && [ -n "${DEPLOY_SHA:-}" ] && [ -e "$PRODUCT_PATH/.git" ] || return 0
    dirt=$(prod_dirt) || { say "ОШИБКА: не выкачено: репозиторий прода $PRODUCT_PATH не ответил при сверке правок — выкат отменён до пуша"; refuse_after_tag "репозиторий прода не ответил"; }
    [ -n "$dirt" ] || return 0
    say "ОШИБКА: не выкачено: на проде правки в $(paste -sd' ' <<<"$dirt") — ветка меняет те же файлы, pull упал бы после пуша; убери правки на проде"
    [ -z "${DB_DUMPS[*]:-}" ] || say "пуша и тега в хранилище нет, дамп остаётся: ${DB_DUMPS[*]}"
    refuse_after_tag "на проде правки в файлах выката"
}

# Прод принимает выкат: дерево прода до sha по тегу из хранилища (конфиги, compose). Падение —
# прод не тронут: образы и службы старые.
prod_pull() {
    separate_prod_tree && [ -n "${STACK_REMOTE:-}" ] && [ -n "${DEPLOY_SHA:-}" ] && [ -e "$PRODUCT_PATH/.git" ] || return 0
    door_step pull "git fetch -q origin 'refs/tags/$TAG' && git merge --ff-only '$DEPLOY_SHA'" \
        || { door_show_out; say "ОШИБКА: прод не принял ${DEPLOY_SHA:0:8} (шаг pull: $DOOR_WHY) — прод не тронут, выкат остановлен"; exit 1; }
}

# ── Этапы B и T ──

# Образ артефакта этапа B: первый из STACK_IMAGES под тегом :sha12. Наборы с `image: артефакт`
# идут на нём, и тестируется именно то, что поедет в прод; пусто — образа нет, наборы на своей базе.
artifact_ref() {
    local first=${STACK_IMAGES:-}; first=${first%% *}
    [ -n "$first" ] && [ -n "${IMAGE_SHA12:-}" ] || return 0
    printf '%s:%s' "$first" "$IMAGE_SHA12"
}

# Этап B: сборка :sha12. Записка success на этот sha (с тем же хэшем файла проверок) и готовый
# образ делают её лишней: наборы шли на нём же, второй раз собирать и гонять нечего.
stage_build() {
    local first=${STACK_IMAGES:-}; first=${first%% *}
    set_image_sha12
    if [ -n "$first" ] && [ -n "$IMAGE_SHA12" ] && images_present $(tagged_refs) && door_checks_noted "$DEPLOY_SHA"; then
        say "по записке: тесты по ${DEPLOY_SHA:0:8} уже success, образ :$IMAGE_SHA12 есть — сборка и наборы не повторяются"
        TESTS_NOTE="тесты: по записке"
    else
        need_nocache
        remember_prebuild
        build_product
        label_built_images
    fi
    capture_image_ids
}

# Слово итога тестов берётся из записки: прогон шёл в подоболочке, и его переменные не дошли.
# Записка — СВОЕГО sha: последняя строка журнала могла писаться чужим прогоном, а прогон, что не
# дошёл до наборов (занятый checks.lock), записки не оставляет — тогда «error», то есть «не отработали».
checks_verdict() {
    local verdict
    verdict=$(jq -r --arg sha "${DEPLOY_SHA:-}" 'select(.data.sha == $sha) | .data.tests // "error"' \
        "${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-checks.jsonl" 2>/dev/null | tail -n 1) || verdict=""
    printf '%s\n' "${verdict:-error}"
}

# Этап T: наборы продукта на образе этапа B. «Красные» (код судить можно) и «не отработали»
# (установка, потолок, память, docker — судить нельзя) — разные слова: чинят их по-разному.
stage_tests() {
    local rc=0
    [ -z "$TESTS_NOTE" ] || return 0
    if [ -z "${STACK_CHECKS_FILE:-}" ]; then
        say "тесты: STACK_CHECKS_FILE пуст — этап тестов пропущен: не задано (выкат идёт без наборов продукта)"
        TESTS_NOTE="тесты: пропущены, не задано STACK_CHECKS_FILE"
        return 0
    fi
    [ -n "${DEPLOY_SHA:-}" ] || { say "ОШИБКА: тесты: у выката нет sha — выкат отменён до ворот"; exit 1; }
    door_checks_cached "$DEPLOY_SHA" "${BRANCH:-${STACK_BRANCH:-HEAD}}" "$(artifact_ref)" || rc=$?
    if [ "$rc" = 0 ]; then
        TESTS_NOTE="тесты: success"
        SUITES_NOTE=$(suites_note)
        return 0
    fi
    if [ "$(checks_verdict)" = failure ]; then
        say "ОШИБКА: тесты красные — код ветки не прошёл наборы; выкат отменён до ворот, прод не тронут"
    else
        say "ОШИБКА: тесты не отработали (установка, потолок времени, память или docker) — о коде судить нельзя; выкат отменён до ворот, прод не тронут"
    fi
    exit 1
}

# «Наборы N из M»: прошло наборов по записке success этого sha (запись несёт прошедшие, не выбранные) из всех в файле проверок на нём. Не узнано — «?»,
# а не нуль: нуль читался бы как «наборов нет».
suites_note() {
    local picked total
    picked=$(jq -r --arg sha "$DEPLOY_SHA" 'select(.data.sha == $sha and .data.tests == "success") | .data.suites | length' \
        "${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-checks.jsonl" 2>/dev/null | tail -n 1) || picked=""
    total=$(git -C "$PRODUCT_TREE" show "$DEPLOY_SHA:$STACK_CHECKS_FILE" 2>/dev/null \
        | python3 "$DOOR_CHECKS_PY" наборы /dev/stdin 2>/dev/null | jq length 2>/dev/null) || total=""
    printf '%s из %s' "${picked:-?}" "${total:-?}"
}

# ── Этап D/I: скан собранных образов ──

# Один образ: сканер получает «<образ>:<sha12>» последним доводом, его stdout разбирает scan_verdict.py.
# Сканер без вывода и битый вывод — одно: «не прочитан». Код сканера не судится: Trivy с --exit-code
# выходит 1 именно на находках и всё равно отдаёт JSON; судит только разобранный вывод.
# Печатает вердикт словами в stdout (названные уязвимости), код — как у scan_verdict.py.
scan_one() {  # $1 = образ:sha12
    local out rc=0
    out=$(timeout "$(door_limit_of scan)" bash -c "$STACK_SCAN_CMD $(sh_quote "$1")" 2>/dev/null) || true
    printf '%s' "$out" | python3 -I "$SCAN_VERDICT_PY" || rc=$?
    return "$rc"
}

# Вердикт по политике: critical-fixable — отказ до ворот; warn и «не прочитан» — оговорка в итоге,
# выкат идёт; названные уязвимости в любом случае попадают в вывод.
stage_scan() {
    local img ref verdict rc
    if [ -z "${STACK_SCAN_CMD:-}" ]; then
        say "STACK_SCAN_CMD пуст — скан пропущен: не задано (образ выкатывается без скана)"
        SCAN_NOTE="скан: пропущен, не задано STACK_SCAN_CMD"
        return 0
    fi
    if [ -z "${STACK_IMAGES:-}" ] || [ -z "${IMAGE_SHA12:-}" ]; then
        say "STACK_SCAN_CMD задан, а сканировать нечего (STACK_IMAGES пуст или sha не узнан) — скан пропущен"
        SCAN_NOTE="скан: пропущен, нечего сканировать (STACK_IMAGES пуст или sha не узнан)"
        return 0
    fi
    for img in $STACK_IMAGES; do
        ref="$img:$IMAGE_SHA12"
        rc=0
        verdict=$(scan_one "$ref") || rc=$?
        [ -z "$verdict" ] || printf '%s\n' "$verdict" | sed "s|^|    скан $ref: |" | tee -a "$DEPLOY_LOG"
        case "$rc" in
            0) say "скан $ref: блокирующих уязвимостей нет" ;;
            1) if [ "${STACK_SCAN_POLICY:-critical-fixable}" = critical-fixable ]; then
                   say "ОШИБКА: скан $ref: CRITICAL с исправлением (STACK_SCAN_POLICY=critical-fixable) — выкат отменён до ворот, прод не тронут"
                   exit 1
               fi
               say "скан $ref: CRITICAL с исправлением, политика warn — выкат идёт с оговоркой"
               DEPLOY_CAVEATS="${DEPLOY_CAVEATS:+$DEPLOY_CAVEATS, }скан: CRITICAL с исправлением в $ref" ;;
            *) say "скан $ref: скан не прочитан (сканер упал или вывод не разобран) — выкат идёт с оговоркой"
               DEPLOY_CAVEATS="${DEPLOY_CAVEATS:+$DEPLOY_CAVEATS, }скан не прочитан: $ref" ;;
        esac
    done
}

# ── Шаги прода ──

run_migrations() {
    if [ -z "${STACK_MIGRATE_CMD:-}" ]; then
        say "STACK_MIGRATE_CMD пуст — миграций у продукта пока нет (честно пропущено)"
        return 0
    fi
    say "миграции: $STACK_MIGRATE_CMD"
    door_step migrate "$STACK_MIGRATE_CMD" && return 0
    door_show_out
    # Службы не трогались, но :latest уже указывает на НОВЫЕ образы: любое
    # следующее пересоздание подняло бы новый код на полунакатанную схему.
    say "миграции упали — службы не пересоздавались, схема могла накатиться частично ($DOOR_WHY)"
    back_out_build
}

# Пересоздание служб ПОСЛЕ миграций: новый код встаёт на уже новую схему. Пусто — службы
# поднимает сама сборка (штатно). Отказ идёт в откат: старые контейнеры ответили бы на
# health 200, и выкат, которого не было, назвался бы успешным. Ставит RELEASE_OK.
release_services() {
    RELEASE_OK=1
    [ -n "${STACK_RELEASE_CMD:-}" ] || return 0
    say "пересоздание служб: $STACK_RELEASE_CMD"
    # С этой минуты службы могут стоять на новом образе: возврат :latest без подъёма их не вернёт.
    SERVICES_RELEASED=1
    if door_step release "$STACK_RELEASE_CMD"; then
        release_networks_ok || RELEASE_OK=0
        return 0
    fi
    door_show_out
    say "пересоздание служб упало ($DOOR_WHY) — выкат не состоялся, иду в откат"
    RELEASE_OK=0
}

# Пересозданная служба должна иметь адрес в каждой сети, объявленной для неё в compose: живость по
# порту хоста зелёная и у службы, потерявшей сеть, а соседи до неё не достучатся. compose так
# поднимает службу без адреса без видимой причины (sample-11, дважды за сутки), а
# подключение к сети заново лечит: сперва оно, под именем службы — по нему её ищут соседи.
# Адреса нет и после — отказ, сеть названа.
release_networks_ok() {
    local cfg svc net id ip ok=0
    cfg=$(prod_compose config --format json 2>/dev/null) \
        || { say "сверка сетей пропущена: docker compose config не ответил в $(prod_dir)"; return 0; }
    while read -r svc net; do
        id=$(prod_compose ps -q "$svc" 2>/dev/null | head -n 1)
        ip=$(service_ip "$id" "$net")
        if [ -z "$ip" ] && [ -n "$id" ]; then
            # Запись сети без адреса держит место: connect поверх неё docker отвергает.
            prod_docker network disconnect -f "$net" "$id" >/dev/null 2>&1
            prod_docker network connect --alias "$svc" "$net" "$id" >/dev/null 2>&1
            ip=$(service_ip "$id" "$net")
            [ -z "$ip" ] || say "служба $svc после пересоздания была без адреса — подключена к сети $net заново ($ip)"
        fi
        if [ -z "$ip" ]; then
            say "служба $svc после пересоздания без адреса в сети $net (объявлена в compose) — выкат не состоялся, иду в откат"
            ok=1
        fi
    done < <(door_compose_tool nets "$STACK_RELEASE_CMD" 3<<<"$cfg")
    return "$ok"
}

service_ip() {  # $1 id контейнера (пусто — адреса нет), $2 сеть
    [ -n "$1" ] || return 0
    prod_docker inspect --format '{{json .NetworkSettings.Networks}}' "$1" 2>/dev/null \
        | NET="$2" python3 -I -c 'import json,os,sys; print((json.load(sys.stdin).get(os.environ["NET"]) or {}).get("IPAddress", ""))'
}

# Необязательный шаг не блокирует живой выкат: падение называется в итоге словами (§5.3 п. 7).
# Упавший шаг мог убить стек: живость спрашивается заново, и мёртвый стек — откат (п. 5), а не оговорка.
optional_step() {  # $1 имя шага, $2 команда (пусто — шаг не задан), $3 слово оговорки
    [ -n "$2" ] || return 0
    door_step "$1" "$2" && return 0
    door_show_out
    if ! health_ok optional; then
        say "шаг $1 упал ($DOOR_WHY), и стек после него не отвечает — иду в откат"
        rollback_flow
    fi
    say "шаг $1 упал ($DOOR_WHY) — стек жив, выкат не блокируется; в итоге: выкачено с оговоркой: $3"
    PUBLIC_SIDE_OK=0
    DEPLOY_CAVEATS="${DEPLOY_CAVEATS:+$DEPLOY_CAVEATS, }$3"
}

# Фронт идёт после живости: мёртвый бэкенд не получает новой витрины.
prod_frontend() {
    optional_step frontend "${STACK_FRONTEND_CMD:-}" фронт
}

prod_smoke() {
    optional_step smoke "${STACK_SMOKE_CMD:-}" смоук
}

# Итог словами: оговорки и судьба тестового этапа названы, а не прикрыты «выкачено» (И-4).
final_words() {
    local words="выкачено: health 200"
    [ -z "$DEPLOY_CAVEATS" ] || words="выкачено с оговоркой: $DEPLOY_CAVEATS"
    printf '%s%s%s' "$words" "${TESTS_NOTE:+; $TESTS_NOTE}" "${SCAN_NOTE:+; $SCAN_NOTE}"
}

# Весть группе тестеров о зелёном выкате. Выкат уже записан живым: отказ этого шага кода не меняет.
# Диапазон — от прошлого живого выката; без него (первый выкат, возврат на старый коммит) уходит только
# отложенное: вся история продукта — не новость.
announce_release() {
    [ -n "${DEPLOY_ANNOUNCE_CHAT:-}" ] || return 0
    [ "$PUBLIC_SIDE_OK" = 1 ] || { say "объявления группе нет: выкачено с оговоркой ($DEPLOY_CAVEATS)"; return 0; }
    local words
    words=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPT_DIR/deploy-announce.py" --чат="$DEPLOY_ANNOUNCE_CHAT" \
        --продукт "$PRODUCT_TREE" --проект "$HARNESS_ROOT" --от "${RANGE_BASE:-}" --до "$DEPLOY_SHA" --тег "$TAG" \
        --пауза "${DEPLOY_ANNOUNCE_RETRY_SEC:-30}" 2>&1) || true
    printf '%s\n' "$words" >> "$DEPLOY_LOG"
    say "$(tail -n 1 <<<"$words")"
}

# ── Занятость продукта и нагрузка хоста ──

# Пересоздание служб поверх идущей работы продукта (воркер, пересчёт) рвёт её: свободен ли он,
# знает только сам продукт. Суд стоит до тега и дампа: отказ здесь не гасит «Да» (записи выката
# нет) и ничего не оставляет. Код не 0 и не 1 — «не ответил»: молчание сломанной команды
# прочлось бы как «свободен».
product_busy_gate() {
    local start=$SECONDS rc what=""
    [ -n "${STACK_BUSY_CMD:-}" ] || { say "STACK_BUSY_CMD пуст — занятость продукта не судится (шаг пропущен)"; return 0; }
    while :; do
        rc=0; door_step busy "$STACK_BUSY_CMD" || rc=$?
        case "$rc" in
            0) [ -z "$what" ] || say "продукт освободился: ждал $((SECONDS - start)) с: $what"; return 0 ;;
            1) what=$(paste -sd' ' <<<"$DOOR_OUT" | cut -c1-200) ;;
            *) door_show_out
               say "ОШИБКА: команда занятости продукта не ответила ($DOOR_WHY) — выкат отменён до тега и дампа, «Да» не погашено"
               exit 1 ;;
        esac
        if [ $((SECONDS - start)) -ge "${STACK_BUSY_WAIT_SEC:-900}" ]; then
            say "ОШИБКА: продукт занят, ждал $((SECONDS - start)) с: $what — не освободился за STACK_BUSY_WAIT_SEC=${STACK_BUSY_WAIT_SEC:-900}; выкат отменён до тега и дампа, «Да» не погашено"
            exit 1
        fi
        sleep "${DEPLOY_WAIT_POLL_SEC:-15}"
    done
}

# Сборка и выпуск на перегруженном хосте отнимают процессор у прода; порог и срок — те же, что у
# наборов (STACK_CHECK_LOAD_*). $1 — сколько ждать, с; не дождался — 1 и слова в HOST_WHY.
HOST_WHY=""
door_wait_host() {
    local start=$SECONDS
    until dchk_host_load_ok; do
        if [ $((SECONDS - start)) -ge "$1" ]; then
            HOST_WHY="хост перегружен: load5 $DCHK_LOAD_NOW на $(nproc) ядер при пороге STACK_CHECK_LOAD_MAX_PER_CPU=$STACK_CHECK_LOAD_MAX_PER_CPU на ядро, ждал $((SECONDS - start)) с"
            return 1
        fi
        sleep "${DEPLOY_WAIT_POLL_SEC:-15}"
    done
}

DOOR_PARTS_READ+=" stages_run"   # последняя строка части: её ждёт door_parts_whole
