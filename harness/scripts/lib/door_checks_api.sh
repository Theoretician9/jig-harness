# shellcheck shell=bash
# door_checks_api.sh — часть тестового этапа двери (door_checks.sh): набор на втором сервере через клиент служебного API.
# Сама не запускается: её подключает door_checks.sh.

# ── Удалённый набор через служебный API второго сервера ────────────────────────────────
# Ключи: STACK_REMOTE_API_SUITES («<набор> …»; пусто — все наборы идут
# локально) и STACK_REMOTE_API_CLIENT (путь клиента; службы и клиента в харнесе нет, их ставит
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

DOOR_PARTS_READ+=" checks_api"   # последняя строка части: её ждёт door_parts_whole
