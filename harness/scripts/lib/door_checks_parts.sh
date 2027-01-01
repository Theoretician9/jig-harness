# shellcheck shell=bash
# door_checks_parts.sh — часть тестового этапа двери (door_checks.sh): шаг, разделённый на части по контейнерам, свободный диск, метка придержанной очереди, шаги набора.
# Сама не запускается: её подключает door_checks.sh.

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
    release_local release_mark_take "$$" || true  # и при чужом выпуске: наборы двери идут здесь мимо пула
    release_mark_owner >/dev/null 2>&1 && return 0
    release_mark_take && DCHK_MARK_OURS=1
    return 0
}

dchk_mark_drop() {
    [ "${STACK_CHECK_HOLD_SLOTS:-}" != 1 ] || release_local release_mark_drop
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

DOOR_PARTS_READ+=" checks_parts"   # последняя строка части: её ждёт door_parts_whole
