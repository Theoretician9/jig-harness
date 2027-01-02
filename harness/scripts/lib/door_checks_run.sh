# shellcheck shell=bash
# door_checks_run.sh — часть тестового этапа двери (door_checks.sh): набор целиком, копия кода, порядок и одновременность наборов, записка; двери door_checks_run, door_checks_cached.
# Сама не запускается: её подключает door_checks.sh.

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
    [ -z "${STACK_CHECK_ENV:-}" ] || set -- "$(dchk_env_apply "$1")" "$2" "$3"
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

# С переменными машины хэш другой: записка прогона без них не избавляет от прогона с ними.
dchk_file_sha() {  # $1 = sha → хэш файла проверок в этом коммите
    local tmp sum rc=0
    tmp=$(mktemp)
    dchk_checks_file "$1" "$tmp" \
        && sum=$(python3 "$DOOR_CHECKS_PY" хэш-файла "$tmp") || rc=$?
    rm -f "$tmp"
    [ "$rc" = 0 ] || return "$rc"
    [ -z "${STACK_CHECK_ENV:-}" ] || sum=$(printf '%s\n%s' "$sum" "$STACK_CHECK_ENV" | sha256sum | cut -c1-64)
    printf '%s\n' "$sum"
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

DOOR_PARTS_READ+=" checks_run"   # последняя строка части: её ждёт door_parts_whole
