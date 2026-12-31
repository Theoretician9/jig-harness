# shellcheck shell=bash
# door_checks_watch.sh — часть тестового этапа двери (door_checks.sh): присмотр за идущим набором: нагрузка и память хоста, тишина, OOM, запуск команды в контейнере.
# Сама не запускается: её подключает door_checks.sh.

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

DOOR_PARTS_READ+=" checks_watch"   # последняя строка части: её ждёт door_parts_whole
