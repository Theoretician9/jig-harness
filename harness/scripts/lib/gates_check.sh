# shellcheck shell=bash
# Обёртка одной проверки ворот (подключается через source из scripts/gates.sh).
# Своим файлом — чтобы пробу можно было вести через ЭТОТ вход на стенде из
# двух-трёх фиктивных проверок, не запуская полные ворота.
#
# Секунды каждой проверки — строкой gate.check в $LOG_DIR/gates-timing.jsonl
# (читалка — scripts/gates-timing.py). Отдельный журнал, а не поле в
# ворота-итог.jsonl или gates.jsonl: те — одна строка на ПРОГОН, и их читатели
# (панель, сводка событий, evolution-collector) считали бы строку проверки
# прогоном. Ждёт в окружении: LOG_DIR; GATES_TIMING_DIR — каталог журнала
# секунд для самотеста ворот (свой LOG_DIR ему подменять нельзя: от LOG_DIR
# считается путь ворота-итог.jsonl).
#
# Две меры скорости (спека в .tasks/):
#   • пул: при GATES_JOBS>1 проверки копятся до барьера и идут фоном: сперва короткие, затем
#     остальные от долгих к быстрым (секунды — из задания runner или журнала); печатает и считает ТОЛЬКО родитель, в порядке объявления (_gates_flush). Умолчание обёртки — 1:
#     самотест ворот и пробы-стенды читают счётчики сразу после вызова.
#     Пул включает gates_join_or_lead (его зовёт только gates.sh).
#   • кэш: зелёный итог проверки запоминается по хешу её входов (поле `входы:`
#     механизма в mechanisms.yaml) в $LOG_DIR/gates-cache.tsv. Красное и жёлтое
#     не запоминаются, а пишутся строкой-гашением. GATES_NO_CACHE=1 — не читать.
#     Без `входы:` при GATES_AUTO_INPUTS=1 (умолчание) ключ строят автовходы
#     (gates_cache.py auto: код, вызываемые, читаемые файлы, судья, окружение среза)
#     и среда прогона. Кэш один на LOG_DIR: очередь, поезд и постоянный прогон
#     берут зелёное друг друга, если ключ совпал. Вердикт старше GATES_AUTO_TTL_H
#     часов (умолчание 24) не берётся: зависимость от времени и машины разбор не видит.
# После последней проверки gates.sh зовёт gates_wait_all: до него счёт неполон.

# shellcheck disable=SC1091
. "$(dirname "${BASH_SOURCE[0]}")/events.sh"

# Настройки ЭТОГО прогона, и проверкам их не отдают: окружение старше файла настроек, и стенд пробы
# писал бы секунды мимо своего журнала и ждал бы чужой предел вместо своего.
export -n GATES_TIMING_DIR GATES_RUN_TIMEOUT_SEC
# HARNESS_GATES_SECONDS («имя=секунды|…») — секунды прошлых ходов, их шлёт с заданием remote-run.py: у коробки
# runner свой журнал секунд пуст. У каждого задания они свои, и в ключ кэша (выгрузка среды) им нельзя.
export -n HARNESS_GATES_SECONDS

GATES_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Метка прогона: читалка отделяет по ней последний прогон от прежних. PID —
# в метке, потому что два прогона в одну секунду иначе слились бы в один.
GATES_RUN="$(date -Is) $$"

GREEN=0
RED=0
YELLOW=0
FLAKES=0

# Перепрогон соло (GATES_RECHECK=1, ставит gates.sh): красная общего прогона не
# считается сразу, а копится в GATES_RECHECK_DIR; gates_recheck_reds после барьера
# гонит её один раз отдельно. Три полных прогона 14.11.2026 дали по одному новому
# красному, каждый соло 3/3 зелёный: гонка стенда под нагрузкой пула, не код.
# Умолчание — 0: самотест ворот и стенды проб читают счёт сразу после вызова.
# HARNESS_GATES_NO_RECHECK — имена через «|» (проверки или одного её шарда), чья красная соло не повторяется: очередь слияния
# знает, что они красны на самом master, поезд — что они красны и соло в прошлом ходе того же
# выпуска. Среда, а не довод: унаследованная переменная только строже (флейк названной
# проверки — красный), красного она не прячет. Приставка HARNESS_ — чтобы ехать на runner:
# коробка принимает из задания только среду по белому списку runner.yaml.
# GATES_HELD_CHECK — команда «имя под действующим карантином?» (ставит gates.sh, код 0 — да): такая
# красная ворот не держит, и соло ничего не решает — 23.12 оно стоило поезду 8 мин.
GATES_RECHECK_DIR=""
GATES_HELD_CHECK=false

# Третье состояние гейта — ЖЁЛТОЕ: находки есть, но гейт ещё обкатывается и
# коммит не валит. Носитель состояния — код возврата 77, а не догадка о тексте:
# без него обкатываемый гейт обязан был выходить нулём, попадал в зелёные, и
# его находки срезались до последних 90 знаков последней строки — владелец
# видел «все зелёные» при живых нарушениях (находка ревью I-2).
YELLOW_CODE=77

# Состояние пула и кэша. Заполняется ленивым _gates_init при первой проверке.
declare -A GATES_INPUTS=()      # файл механизма → хеш входов | NOINPUTS | MISSING <шаблон>
declare -A GATES_CACHED=()      # ключ → код ПОСЛЕДНЕЙ строки кэша
declare -A GATES_CACHE_LAST=()  # ключ → последняя строка вывода из кэша
declare -A GATES_CACHE_TS=()    # ключ → секунды эпохи последней строки кэша
declare -A GATES_AUTO=()        # имя проверки → AUTO <хеш> | NOAUTO <причина>
declare -A GATES_AUTO_FILE=()   # имя проверки → файл проверки, по которому строился хеш
declare -A GATES_SERIAL=()      # имя проверки → группа последовательных
declare -A GATES_PIDS=()        # номер проверки → pid фоновой работы
GATES_QUEUE=()                  # номера блоков пула, ждущих запуска у барьера
declare -A GATES_EST=()         # имя проверки → секунды прошлых прогонов (порядок пула)
GATES_DURATIONS_LOADED=""
GATES_SHORT_SEC=30              # короче — «короткая»: идёт раньше долгих, её красная видна сразу
GATES_INIT_DONE=""
GATES_OUT_DIR=""                # база блоков вывода; живёт, пока есть непропечатанные
GATES_N=0                       # сколько проверок объявлено в текущей базе
GATES_NEXT_PRINT=1              # номер проверки, чей блок печатать следующим
GATES_STAT_HIT=0
GATES_STAT_RUN=0
GATES_STAT_NONE=0
GATES_RUN_VARS=""               # переменные хода из harness.conf (GATES_RUN_VARS)
GATES_KEY=""                    # результат _gates_cache_key
GATES_NOTE=""

# Имя шарда «проверка i/N» → базовое «проверка» в GATES_BASE. Данные установки (карантин,
# серийные группы, автовходы, пределы, выборка) названы по проверке, а не по шарду.
_gates_base() {  # имя
    GATES_BASE=$1
    [[ $1 =~ ^(.+)\ [0-9]+/[0-9]+$ ]] && GATES_BASE=${BASH_REMATCH[1]}
    return 0
}

# Шарды проверок — данные check-shards.yaml (HARNESS_CHECK_SHARDS — путь стенда):
# GATES_SHARDS[проверка]=число, GATES_SHARD_PATTERN — образец имени. Нет файла — шардов нет.
GATES_SHARD_PATTERN=""
declare -A GATES_SHARDS=()
GATES_SHARDS_LOADED=""
_gates_shards_load() {
    [ -n "$GATES_SHARDS_LOADED" ] && return 0
    GATES_SHARDS_LOADED=1
    local file="${HARNESS_CHECK_SHARDS:-${GATES_ROOT:-${ROOT:-$PWD}}/harness/config/check-shards.yaml}" c n
    [ -f "$file" ] || return 0
    while IFS=$'\t' read -r c n; do
        [ -n "$c" ] || continue
        if [ "$c" = "@имя" ]; then GATES_SHARD_PATTERN=$n; else GATES_SHARDS[$c]=$n; fi
    done < <(python3 -c 'import sys, yaml
d = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
print("@имя\t" + str(d.get("имя", "")))
for s in d.get("шарды") or []:
    print("%s\t%s" % (s["проверка"], s.get("число", 1)))' "$file")
}

# ── ленивая инициализация ────────────────────────────────────────────────────

_gates_helper() {
    local p
    for p in "$GATES_LIB_DIR/../gates_cache.py" "$GATES_ROOT/scripts/gates_cache.py"; do
        [ -f "$p" ] && { printf '%s' "$p"; return; }
    done
}

_gates_load_inputs() {
    local py=$1 f v
    [ -f "$GATES_MECHANISMS" ] && [ -n "$py" ] || return 0
    while IFS=$'\t' read -r f v; do
        GATES_INPUTS[$f]=$v
    done < <(python3 -I "$py" inputs --mechanisms "$GATES_MECHANISMS" --root "$GATES_ROOT")
}

_gates_load_auto() {
    local py=$1 n f v
    [ "${GATES_AUTO_INPUTS:-1}" = 1 ] && [ -n "$py" ] || return 0
    while IFS=$'\t' read -r n f v; do
        GATES_AUTO[$n]=$v
        GATES_AUTO_FILE[$n]=$f
    done < <(python3 -I "$py" auto --root "$GATES_ROOT")
}

_gates_load_serial() {
    local py=$1 c g
    [ -f "$GATES_SERIAL_FILE" ] && [ -n "$py" ] || return 0
    while IFS=$'\t' read -r c g; do
        GATES_SERIAL[$c]=$g
    done < <(python3 -I "$py" serial --file "$GATES_SERIAL_FILE")
}

# Кэш читается всегда, кроме GATES_NO_CACHE=1: ночной прогон без кэша ничего не
# берёт из него, но дописывает свежее — его свежий зелёный и есть сверка.
_gates_load_cache() {
    local py=$1 k t n rc last
    [ -z "${GATES_NO_CACHE:-}" ] && [ -f "$GATES_CACHE_FILE" ] || return 0
    if [ -n "$py" ] && [ "$(wc -l < "$GATES_CACHE_FILE")" -gt 20000 ]; then
        python3 -I "$py" compact "$GATES_CACHE_FILE"
    fi
    while IFS=$'\t' read -r k t n rc last; do
        [ -n "$k" ] || continue
        GATES_CACHED[$k]=$rc
        GATES_CACHE_LAST[$k]=$last
        GATES_CACHE_TS[$k]=$t
    done < "$GATES_CACHE_FILE"
}

_gates_init() {
    [ -n "$GATES_INIT_DONE" ] && return 0
    GATES_INIT_DONE=1
    GATES_ROOT="${GATES_ROOT:-${ROOT:-$PWD}}"
    GATES_MECHANISMS="${GATES_MECHANISMS:-$GATES_ROOT/harness/config/mechanisms.yaml}"
    GATES_SERIAL_FILE="${GATES_SERIAL_FILE:-$GATES_ROOT/harness/config/gates-serial.yaml}"
    GATES_CACHE_FILE="${GATES_CACHE_FILE:-$LOG_DIR/gates-cache.tsv}"
    GATES_DEV_FILE="${GATES_DEV_FILE:-$GATES_ROOT/harness/config/gates-harness-dev.yaml}"
    local py; py=$(_gates_helper)
    if [ -n "$py" ]; then GATES_RUN_VARS=$(python3 -I "$py" run-vars | tr '\n' ' '); fi
    _gates_load_inputs "$py"
    _gates_load_auto "$py"
    _gates_load_serial "$py"
    _gates_load_cache "$py"
    _gates_load_dev_only
    _gates_load_project
}

# Проверки разработки самого харнеса — данные gates-harness-dev.yaml: на установке без
# HARNESS_DEV_GATES=1 они не идут (копии судить там нечего, а её красная откатывала
# каждое обновление — копия сети, 14.11.2026). Пропуск считается и печатается в итоге.
declare -A GATES_DEV_ONLY=()
GATES_DEV_SKIPPED=()
_gates_load_dev_only() {
    local name
    [ -f "$GATES_DEV_FILE" ] || return 0
    while IFS= read -r -d '' name; do
        GATES_DEV_ONLY[$name]=1
    done < <(python3 -c 'import sys, yaml
for item in (yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("проверки") or []:
    sys.stdout.write(item["имя"] + "\0")' "$GATES_DEV_FILE")
}

# Строка итога о пропущенных: без неё «зелёных N» скрывало бы, что части проверок не было.
gates_dev_skipped_line() {
    [ "${#GATES_DEV_SKIPPED[@]}" -gt 0 ] || return 0
    local names
    names=$(printf '%s, ' "${GATES_DEV_SKIPPED[@]}")
    printf '  не идут: проверки разработки харнеса (%d: %s) — ключ HARNESS_DEV_GATES не 1, gates-harness-dev.yaml\n' \
        "${#GATES_DEV_SKIPPED[@]}" "${names%, }"
}

# Код харнеса прошёл ворота до выпуска и у копии только для чтения: пробы харнеса у неё не идут ни в
# обновлении, ни ночью, ни в --всё — только проверки её проекта и машины (gates-project.yaml). Правку
# файла харнеса копией называет «обновление встало». Список не прочитан или пуст — идут все: «красных 0»
# без единой проверки хуже лишних проб. GATES_COPY ставит gates.sh по
# ключу HARNESS_DEV_GATES; GATES_JUDGE_ALL=1 — строитель судит раскладку копии на стенде.
declare -A GATES_PROJECT=()     # имя проверки → 1; пусто — отбора нет
GATES_PROJECT_OWN=()            # свои проверки копии: имя, команда, имя, команда…
GATES_INTERNAL_SKIPPED=0
_gates_load_project() {
    [ "${GATES_COPY:-}" = 1 ] && [ "${GATES_JUDGE_ALL:-0}" != 1 ] || return 0
    local name command rows="$GATES_ROOT/harness/config/gates-project.yaml"
    [ -f "$rows" ] || return 0      # копия старше списка
    while IFS= read -r -d '' name && IFS= read -r -d '' command; do
        GATES_PROJECT[$name]=1
        [ -z "$command" ] || GATES_PROJECT_OWN+=("$name" "$command")
    done < <(python3 "$GATES_LIB_DIR/gates_project.py" "$rows")
    [ "${#GATES_PROJECT[@]}" -gt 0 ] \
        || echo "ВНИМАНИЕ: список проверок проекта $rows не прочитан — идут все проверки" >&2
}
gates_run_project_own() {
    _gates_init
    local i
    for ((i = 0; i < ${#GATES_PROJECT_OWN[@]}; i += 2)); do
        проверка "${GATES_PROJECT_OWN[i]}" bash -c "${GATES_PROJECT_OWN[i + 1]}"
    done
}
gates_internal_skipped_line() {
    [ "$GATES_INTERNAL_SKIPPED" -gt 0 ] || return 0
    printf '  не идут: пробы самого харнеса (%d) — харнес проверен до выпуска, gates-project.yaml\n' \
        "$GATES_INTERNAL_SKIPPED"
}

# Имена, исключённые доводом --кроме: судятся на машине, не здесь; строка итога называет их.
GATES_EXCEPT_SKIPPED=()
gates_except_skipped_line() {
    [ "${#GATES_EXCEPT_SKIPPED[@]}" -gt 0 ] || return 0
    local names
    names=$(printf '%s, ' "${GATES_EXCEPT_SKIPPED[@]}")
    printf '  не идут: судятся на машине (%d: %s)\n' "${#GATES_EXCEPT_SKIPPED[@]}" "${names%, }"
}

# Выборка (--только) называет имена, а не проверки: имя, которое ни разу не дошло до
# `проверка` (тяжёлая без --всё, опечатка, чужое имя), иначе давало бы «зелёных 0, красных 0»
# и код 0 — выбранное, но не прогнанное судилось бы зелёным.
# Отмечается каждое имя, прошедшее фильтр выборки, в том числе пропущенное как разработки:
# его пропуск уже назван строкой «не идут».
declare -A GATES_SEEN=()
GATES_UNRUN_N=0
# Проверка, которую данные установки выключают ключом (HOST_INDEPENDENCE_CHECK у копий), не
# идёт ПО ЗАМЫСЛУ: выборка, назвавшая её, не должна краснеть «не прогнано». Вызывается в ветке
# выключенного ключа; молчит — копия с ключом 0 не получает ни строки о проверке.
gates_skip_by_key() {  # имя
    GATES_SEEN[$1]=1
}
# Печатает «выбрано, не прогнано: N (<имена>)» при N > 0 и кладёт N в GATES_UNRUN_N.
# Зовётся на каждом выходе выборки; без выборки (пустой ONLY_CHECKS) молчит.
gates_unrun_report() {
    GATES_UNRUN_N=0
    [ -n "${ONLY_CHECKS:-}" ] || return 0
    local name unrun=() seen_here="|" _names
    local IFS_SAVE=$IFS
    IFS='|' read -r -a _names <<< "$ONLY_CHECKS"
    IFS=$IFS_SAVE
    for name in "${_names[@]}"; do
        [ -n "$name" ] || continue
        case "$seen_here" in *"|$name|"*) continue ;; esac
        seen_here+="$name|"
        [ -n "${GATES_SEEN[$name]+x}" ] || unrun+=("$name")
    done
    GATES_UNRUN_N=${#unrun[@]}
    [ "$GATES_UNRUN_N" -gt 0 ] || return 0
    local joined
    joined=$(printf '%s, ' "${unrun[@]}")
    printf '  выбрано, не прогнано: %d (%s)\n' "$GATES_UNRUN_N" "${joined%, }"
    # Тяжёлое имя без --всё и опечатка дают одну строку; HEAVY_T0 ставит вход в раздел --всё.
    [ -n "${HEAVY_T0:-}" ] || printf '  (проверки раздела --всё идут только с ключом --всё)\n'
}

# ── ключ кэша ────────────────────────────────────────────────────────────────

# Механизм проверки — тот, чей `файл` равен первому доводу команды. Нет такого
# (bash -c '…') — входы не описаны, и проверка не кэшируется.
_gates_cache_key() {  # имя, команда...
    local name=$1 arg digest=""; shift
    GATES_KEY=""
    GATES_NOTE=" · не кэш: входы не описаны"
    for arg in "$@"; do
        [ -n "$arg" ] && [ -n "${GATES_INPUTS[$arg]+x}" ] || continue
        digest=${GATES_INPUTS[$arg]}
        break
    done
    case "$digest" in
        ""|NOINPUTS) _gates_auto_key "$name" "$@"; return ;;
        MISSING\ *) GATES_NOTE=" · не кэш: вход не найден ${digest#MISSING }"; return ;;
    esac
    GATES_NOTE=""
    GATES_KEY=$({ printf 'v1\0%s\0' "$name"; _gates_args "$@"; printf '%s\0' "$digest"; _gates_env_dump; } \
        | sha256sum | cut -d' ' -f1)
}

# Хеш автовходов годен, только если команда зовёт тот самый файл, по которому он
# строился (первый довод после NAME=значение и исполнителя, как check_file выбора):
# одноимённая проверка другого раздела gates.sh иначе взяла бы чужие входы.
_gates_auto_key() {  # имя, команда...
    local name=$1 arg="" auto; shift
    [ "${GATES_AUTO_INPUTS:-1}" = 1 ] || return 0
    _gates_base "$name"; auto=${GATES_AUTO[$GATES_BASE]:-}
    case "$auto" in
        "") return ;;
        NOAUTO\ *) GATES_NOTE=" · не кэш: ${auto#NOAUTO }"; return ;;
    esac
    for arg in "$@"; do
        case "$arg" in
            -*) break ;;
            *=*|python3|python|bash|sh) continue ;;
        esac
        break
    done
    if [ "$arg" != "${GATES_AUTO_FILE[$GATES_BASE]}" ]; then
        GATES_NOTE=" · не кэш: команда зовёт не разобранный файл"
        return
    fi
    GATES_NOTE=""
    GATES_KEY=$({ printf 'auto1\0%s\0' "$name"; _gates_args "$@"; printf '%s\0' "$auto"; _gates_env_dump; } \
        | sha256sum | cut -d' ' -f1)
}

# Среда прогона в ключ — вся, кроме меток самого прогона (каталог прогона, ведущий, сеанс
# терминала и службы): переменная, о которой разбор не знает, ключ только сужает.
# Корень ворот, PROJECT_DIR и пакет — заменой: их состояние уже в хеше автовходов, а путь
# среза свой у каждого хода и иначе не дал бы поезду ни одного попадания.
_gates_args() {
    local a
    for a in "$@"; do printf '%s\0' "${a//"$GATES_ROOT"/<ROOT>}"; done
}
# Переменные хода (GATES_RUN_VARS) из общей выгрузки убраны: в ключ их кладёт gates_cache.py
# только тем проверкам, чей код их называет.
_gates_is_run_var() {
    case " $GATES_RUN_VARS " in *" $1 "*) return 0 ;; esac
    return 1
}
_gates_env_dump() {
    local line var
    while IFS= read -r -d '' line; do
        var=${line%%=*}
        case "$var" in
            TMPDIR|OLDPWD|SHLVL|_|GATES_LEAD_PID|GATES_LEAD_ROOT|HARNESS_GATES_NO_RECHECK|GATES_NO_CACHE|INVOCATION_ID) continue ;;
            JOURNAL_STREAM|SYSTEMD_EXEC_PID|MANAGERPID|TERM|TERM_*|TMUX|TMUX_PANE|SSH_*|DISPLAY) continue ;;
            PROJECT_DIR|HARNESS_STARTER) printf '%s=<дерево>\0' "$var"; continue ;;
        esac
        _gates_is_run_var "$var" && continue
        printf '%s\0' "${line//"$GATES_ROOT"/<ROOT>}"
    done < <(env -0 | sort -z)
}

# Дописывание — под замком: параллельные работы пишут в один файл. Табы в
# последней строке заменены пробелом, иначе строка развалилась бы на поля.
_gates_cache_append() {  # ключ, имя, код, последняя строка
    local last=${4//$'\t'/ }
    {
        flock 9
        printf '%s\t%s\t%s\t%s\t%s\n' "$1" "$(date +%s)" "$2" "$3" "$last" >> "$GATES_CACHE_FILE"
    } 9> "$GATES_CACHE_FILE.lock"
}

# ── работа одной проверки: вердикт → файлы блока ─────────────────────────────

_gates_check_limit() {  # имя → секунды (0 — без предела)
    local pair pairs
    IFS='|' read -ra pairs <<< "${GATES_CHECK_TIMEOUT_LONG:-}"
    _gates_base "$1"
    for pair in "${pairs[@]}"; do
        [ "${pair%%=*}" = "$GATES_BASE" ] && { printf '%s' "${pair#*=}"; return; }
    done
    printf '%s' "${GATES_CHECK_TIMEOUT_SEC:-3600}"
}

# Гейт, глухой к TERM, timeout добивает KILL через 5 с и выходит 137, а не 124;
# 137 до предела — гейт убит не нами, строка о пределе была бы ложью.
_gates_bounded() {  # предел, команда...
    local limit=$1 rc started=$SECONDS; shift
    if [ "$limit" -le 0 ]; then "$@"; return; fi
    timeout -k 5 "$limit" "$@"; rc=$?
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ $((SECONDS - started)) -ge "$limit" ]; }; then
        printf 'превысил предел %s с — дерево процессов убито\n' "$limit"
    fi
    return "$rc"
}

# Команда идёт без дескриптора замка группы (8): иначе демон, поднятый пробой,
# держал бы замок группы дольше самой проверки.
_gates_run_command() {  # группа, предел, команда...
    local group=$1 limit=$2; shift 2
    if [ -z "$group" ]; then
        _gates_bounded "$limit" "$@" 2>&1
        return
    fi
    exec 8> "$GATES_OUT_DIR/group-$group.lock"
    flock 8
    _gates_bounded "$limit" "$@" 2>&1 8>&-
}

_gates_journal() {  # имя, исход, секунды(мкс), код, из кэша | solo, ключ кэша (пусто — не кэшируется)
    local cached=""
    [ "$5" = hit ] && cached=',"cached":true'
    [ "$5" = solo ] && cached=',"solo":true'
    # По ключу видно, какой ход взял бы вердикт другого, в том числе с другой машины. Поле — sha256: под
    # другим именем писатель событий принял бы хеш за секрет и скрыл его (DIGEST_KEYS в events.py).
    [ -n "${6:-}" ] && cached+=",\"sha256\":\"$6\""
    HARNESS_LOG_DIR="${GATES_TIMING_DIR:-$LOG_DIR}" harness_event gates-timing scripts/gates.sh gate.check "$2" \
        name="$1" run="$GATES_RUN" \
        --json "$(printf '{"secs":%d.%03d,"rc":%d%s}' $(($3 / 1000000)) $(($3 / 1000 % 1000)) "$4" "$cached")"
}

# Файл rc кладётся ПОСЛЕДНИМ и переименованием: по нему родитель решает, что блок готов.
_gates_job() {  # каталог блока, имя, группа, команда...
    local dir=$1 name=$2 group=$3; shift 3
    local kind=none out="" rc us=0 last started outcome=ok
    _gates_cache_key "$name" "$@"
    local key=$GATES_KEY note=$GATES_NOTE
    printf '%s\0' "$@" > "$dir/cmd"
    if [ -n "$key" ] && [ "${GATES_CACHED[$key]:-x}" = 0 ] \
       && [ $(( $(date +%s) - ${GATES_CACHE_TS[$key]:-0} )) -lt $(( ${GATES_AUTO_TTL_H:-24} * 3600 )) ]; then
        kind=hit; rc=0; last=${GATES_CACHE_LAST[$key]}; note=" · из кэша"
    else
        [ -n "$key" ] && kind=run
        # Микросекунды целым числом: EPOCHREALTIME без точки, арифметика bash
        # дробей не знает, а внешний `date` на сотнях проверок — лишние процессы.
        started=${EPOCHREALTIME/./}
        out=$(_gates_run_command "$group" "$(_gates_check_limit "$name")" "$@"); rc=$?
        us=$(( ${EPOCHREALTIME/./} - started ))
        last=$(printf '%s' "$out" | tail -1)
        [ -n "$key" ] && _gates_cache_append "$key" "$name" "$rc" "$last"
    fi
    [ "$rc" -eq 0 ] || [ "$rc" -eq "$YELLOW_CODE" ] || outcome=refused
    [ "$outcome" = refused ] && _gates_save_red_out "$name" "$rc" "$out" > "$dir/redlog"
    printf '%s\n' "$out" > "$dir/out"
    printf '%s' "$last" > "$dir/last"
    printf '%s' "$note" > "$dir/note"
    printf '%s' "$kind" > "$dir/kind"
    printf '%s' "$name" > "$dir/name"
    _gates_journal "$name" "$outcome" "$us" "$rc" "$kind" "$key"
    printf '%s' "$rc" > "$dir/rc.tmp" && mv "$dir/rc.tmp" "$dir/rc"
}

# ── печать и счёт: только в родителе, по порядку объявления ──────────────────

_gates_print_block() {  # каталог блока
    local dir=$1 name rc last note
    name=$(< "$dir/name"); rc=$(< "$dir/rc"); last=$(< "$dir/last"); note=$(< "$dir/note")
    case "$(< "$dir/kind")" in
        hit) GATES_STAT_HIT=$((GATES_STAT_HIT + 1)) ;;
        run) GATES_STAT_RUN=$((GATES_STAT_RUN + 1)) ;;
        *) GATES_STAT_NONE=$((GATES_STAT_NONE + 1)) ;;
    esac
    if [ "$rc" -eq "$YELLOW_CODE" ]; then
        YELLOW=$((YELLOW + 1))
        printf '  жёлтый · %s (обкатка, коммит не валит)\n' "$name"
        sed 's/^/       /' "$dir/out"
    elif [ "$rc" -eq 0 ]; then
        GREEN=$((GREEN + 1))
        # Резка ПОДСТРОКОЙ, а не `cut -c`: cut считает байты и рвёт кириллицу
        # посреди буквы (тот же больной случай, что в tg_send.sh 08.08.2026).
        # Выравнивания колонок нет по той же причине — printf %-22s тоже
        # байтовый, и русские имена разъезжали бы вместо ровного столбца.
        printf '  ок · %s — %s%s\n' "$name" "${last:0:90}" "$note"
    elif [ "${GATES_RECHECK:-0}" = 1 ] && [ -f "$dir/cmd" ] && _gates_base "$name" && ! "$GATES_HELD_CHECK" "$GATES_BASE" && [[ "|${HARNESS_GATES_NO_RECHECK:-}|" != *"|$GATES_BASE|"* && "|${HARNESS_GATES_NO_RECHECK:-}|" != *"|$name|"* ]]; then
        _gates_defer_red "$dir"
        printf '  красная в общем прогоне · %s (код %d) — перепрогон соло в конце\n' "$name" "$rc"
        sed 's/^/       /' "$dir/out"
        _gates_red_out_line "$dir"
    else
        RED=$((RED + 1))
        printf '  ПЛОХО · %s (код %d)\n' "$name" "$rc"
        sed 's/^/       /' "$dir/out"
        _gates_red_out_line "$dir"
        _gates_note_red "$name" "$rc" < "$dir/out"
    fi
}

# Вывод красного хода целиком — файлом в $LOG_DIR/gates-red: вывод ворот зовущий часто не
# хранит, и флейк (соло зелёная) иначе не оставлял причины. Печатает путь файла (пусто — не записан).
_gates_save_red_out() {  # имя, код, вывод
    local dir="${GATES_TIMING_DIR:-$LOG_DIR}/gates-red" file
    mkdir -p "$dir" 2>/dev/null || return 0
    # Срок жизни — две недели: каталог свой, без него он рос бы каждой красной очереди слияния.
    find "$dir" -maxdepth 1 -name '*.log' -mtime +14 -delete 2>/dev/null
    file="$dir/$(date +%Y%m%d-%H%M%S)-$BASHPID-${1//[\/ ]/_}.log"
    { printf 'проверка: %s\nкод: %s\nпрогон: %s\n---\n' "$1" "$2" "${GATES_RUN:-}"
      printf '%s\n' "$3"; } > "$file" 2>/dev/null && printf '%s' "$file"
    return 0
}

_gates_red_out_line() {  # каталог блока
    [ -s "$1/redlog" ] && printf '       вывод целиком: %s\n' "$(< "$1/redlog")"
    return 0
}

# Итоговая красная — именем, кодом и первыми строками вывода в GATES_REDS_FILE (пусто — не пишется).
# Старый update.py копии держит вывод ворот в памяти и называет только имена (копия сети
# 16.11.2026): причину оставляют ворота сами, файлом в LOG_DIR (gates_save_reds).
GATES_REDS_LINES=5
# Причина — строки, которые проба сама назвала провалом, потом начало вывода: по пяти первым
# строкам sample-35 откатил 67fcc8b, а в них была шапка. Тот же отбор — update.py, ПРОВАЛ_В_СТРОКЕ.
GATES_FAIL_MARK='ПЛОХО|НЕУДАЧА|ПАДЕНИЕ|КРАСНАЯ|Traceback|Error:|FAIL|✗'
_gates_reason_lines() {  # вывод — stdin
    local out marked green='^[[:space:]]*(ок|ok)([^[:alnum:]_]|$)'
    # -a: строку с битым байтом (буква обрезана по байту) grep иначе считает двоичной и теряет.
    out=$(grep -av '^[[:space:]]*$')
    [ -n "$out" ] || return 0
    marked=$(grep -aE "$GATES_FAIL_MARK" <<< "$out" | grep -avE "$green")
    { [ -z "$marked" ] || printf '%s\n' "$marked"
      grep -avE "$GATES_FAIL_MARK" <<< "$out"; } | head -n "$GATES_REDS_LINES"
}
_gates_note_red() {  # имя, код; вывод — stdin
    if [ -z "${GATES_REDS_FILE:-}" ]; then cat > /dev/null; return 0; fi
    { printf 'ПЛОХО · %s (код %d)\n' "$1" "$2"; _gates_reason_lines | sed 's/^/    /'; } \
        >> "$GATES_REDS_FILE"
}

# Перед строкой итога: файл причин LOG_DIR переписывается целиком, без красных — «красных нет».
gates_save_reds() {
    [ -n "${GATES_REDS_FILE:-}" ] && [ -n "${LOG_DIR:-}" ] || return 0
    local target="$LOG_DIR/ворота-причины-красных.txt"
    {
        printf 'ворота %s, режим %s%s, корень %s\n' "$(date -Is)" "${REZHIM:-}" \
            "${ONLY_CHECKS:+, выборка $ONLY_CHECKS}" "${ROOT:-$PWD}"
        if [ -s "$GATES_REDS_FILE" ]; then cat "$GATES_REDS_FILE"; else echo "красных нет"; fi
    } > "$target.tmp" 2>/dev/null && mv "$target.tmp" "$target" 2>/dev/null
    return 0
}

# Блок красной — в отложенные: каталог базы стирается после печати, а перепрогону
# нужны имя и команда.
_gates_defer_red() {  # каталог блока
    [ -n "$GATES_RECHECK_DIR" ] || GATES_RECHECK_DIR=$(mktemp -d -t harness-run-gates-recheck-XXXXXX)
    local n
    n=$(find "$GATES_RECHECK_DIR" -mindepth 1 -maxdepth 1 | wc -l)
    cp -r "$1" "$GATES_RECHECK_DIR/$((n + 1))"
}

# Сколько раз проверка была флейком за 7 дней (вместе с только что записанным).
_gates_flake_count() {  # имя
    python3 -I -c 'import json, sys
from datetime import datetime, timedelta
edge = datetime.now().astimezone() - timedelta(days=7)
n = 0
try:
    lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
except OSError:
    lines = []
for line in lines:
    try:
        row = json.loads(line)
        if (row.get("event") == "gate.flake" and (row.get("data") or {}).get("name") == sys.argv[2]
                and datetime.fromisoformat(row["ts"]) >= edge):
            n += 1
    except (ValueError, KeyError, TypeError, AttributeError):
        continue
print(n)' "${GATES_TIMING_DIR:-$LOG_DIR}/gates-timing.jsonl" "$1"
}

# Красная ТОЛЬКО по сроку — «не дошла», а не вердикт кода (слово владельца 16.12: «Зачем когда
# падает под нагрузкой надо делать заново»): выбор поезда 16.12 отказан одной пробой, чей
# publish.sh --selftest упал TimeoutExpired при load 9–14 на 8 ядрах, и соло сразу под той же
# нагрузкой упало так же. Признак: код 124, либо в выводе есть срок и каждая строка «ПЛОХО» — о сроке.
_GATES_TIMEOUT_RE='TimeoutExpired|timed out|превысил предел'
_gates_timed_out() {  # каталог блока
    [ "$(< "$1/rc")" -eq 124 ] && return 0
    grep -Eq "$_GATES_TIMEOUT_RE" "$1/out" || return 1
    ! grep -E 'ПЛОХО|FAIL' "$1/out" | grep -Evq "$_GATES_TIMEOUT_RE"
}

# Соло «не дошедшей» ждёт, пока нагрузка за минуту опустится ниже числа ядер; предел
# GATES_SOLO_LOAD_WAIT_SEC (умолчание 1800: это меньше перезапуска выпуска, ~1 ч). Не спала —
# соло идёт всё равно, и красная после него — красная.
_gates_wait_load() {  # имя
    local file=${GATES_LOADAVG_FILE:-/proc/loadavg} limit=${GATES_SOLO_LOAD_WAIT_SEC:-1800} cores load started=$SECONDS
    cores=$(nproc)
    while read -r load _ < "$file" && awk -v l="$load" -v c="$cores" 'BEGIN { exit !(l >= c) }'; do
        [ $((SECONDS - started)) -ge "$limit" ] && break
        sleep "${GATES_SOLO_LOAD_POLL_SEC:-15}"
    done
    printf '  не дошла · %s — красная по сроку; соло после ожидания %d с, нагрузка %s на %d ядрах\n' \
        "$1" "$((SECONDS - started))" "$load" "$cores"
}

# Соло одной красной — в фоне, вердикт файлами блока (solo-*): печать и счёт — в родителе,
# _gates_recheck_report. Группа последовательных — под своим замком: соло идут разом.
_gates_recheck_run() {  # каталог отложенного блока, группа
    local dir=$1 group=$2 name out rc started
    local -a cmd
    name=$(< "$dir/name")
    mapfile -d '' cmd < "$dir/cmd"
    _gates_timed_out "$dir" && _gates_wait_load "$name" > "$dir/solo-wait"
    if [ -n "$group" ]; then exec 8> "$GATES_RECHECK_DIR/group-$group.lock"; flock 8; fi
    started=${EPOCHREALTIME/./}
    out=$(_gates_bounded "$(_gates_check_limit "$name")" "${cmd[@]}" 2>&1 8>&-); rc=$?
    printf '%s' "$(( ${EPOCHREALTIME/./} - started ))" > "$dir/solo-us"
    printf '%s' "$out" > "$dir/solo-out"
    printf '%s' "$rc" > "$dir/solo-rc"
}

# Соло-вердикт — тоже строкой gate.check того же прогона: суд карантина берёт
# последний вердикт имени, и флейк под карантином не расходится со счётом RED.
_gates_recheck_report() {  # каталог отложенного блока
    local dir=$1 name first out rc=255 us=0 count
    name=$(< "$dir/name"); first=$(< "$dir/rc")
    [ -f "$dir/solo-wait" ] && cat "$dir/solo-wait"
    # Соло, оборвавшееся до вердикта, — красное: пропавшее не бывает флейком.
    [ -f "$dir/solo-rc" ] && rc=$(< "$dir/solo-rc")
    [ -f "$dir/solo-us" ] && us=$(< "$dir/solo-us")
    out=$(cat "$dir/solo-out" 2>/dev/null)
    if [ "$rc" -eq 0 ] || [ "$rc" -eq "$YELLOW_CODE" ]; then
        _gates_journal "$name" ok "$us" "$rc" solo
        HARNESS_LOG_DIR="${GATES_TIMING_DIR:-$LOG_DIR}" harness_event gates-timing scripts/gates.sh gate.flake ok \
            name="$name" run="$GATES_RUN" --json "$(printf '{"rc_first":%d,"rc_solo":%d}' "$first" "$rc")"
        FLAKES=$((FLAKES + 1))
        count=$(_gates_flake_count "$name")
        local fix=""
        [ "${count:-0}" -ge 2 ] && fix=" — починить"
        printf '  флейк · %s — красная в общем прогоне (код %d), соло зелёная; флейк %s раз за 7 дней%s\n' \
            "$name" "$first" "${count:-?}" "$fix"
        _gates_red_out_line "$dir"
    else
        _gates_journal "$name" refused "$us" "$rc" solo
        RED=$((RED + 1))
        printf '  ПЛОХО · %s (код %d) — красная и соло\n' "$name" "$rc"
        printf '%s\n' "$out" | sed 's/^/       /'
        printf '       вывод соло целиком: %s\n' "$(_gates_save_red_out "$name" "$rc" "$out")"
        printf '%s\n' "$out" | _gates_note_red "$name" "$rc"
    fi
}

# Хвост строки итога: флейки не прячутся за «красных 0».
gates_flakes_tail() {
    [ "$FLAKES" -gt 0 ] && printf ', флейков %d (соло зелёные — починить пробу)' "$FLAKES"
    return 0
}

# После барьера: каждую отложенную красную — один раз вне общего пула. Соло идут РАЗОМ, не
# больше GATES_JOBS (Р4 разбора выкатов, замер 17.12: соло по одному держали хвост ворот
# 16–51 мин); красных единицы, их нагрузка — не нагрузка пула. Группа «одна» — после всех и
# одна. Вердикты печатаются и считаются по порядку объявления.
gates_recheck_reds() {
    [ -n "$GATES_RECHECK_DIR" ] || return 0
    local dir total n group
    local -a pids=() alone=()
    # Число блоков — до первого замка группы: замки лежат в том же каталоге.
    total=$(find "$GATES_RECHECK_DIR" -mindepth 1 -maxdepth 1 | wc -l)
    printf -- '--- перепрогон соло красных общего прогона: %d ---\n' "$total"
    for ((n = 1; n <= total; n++)); do
        dir="$GATES_RECHECK_DIR/$n"
        _gates_base "$(< "$dir/name")"; group=${GATES_SERIAL[$GATES_BASE]:-}
        if [ "$group" = "одна" ]; then alone+=("$dir"); continue; fi
        _gates_throttle
        _gates_recheck_run "$dir" "$group" &
        pids+=("$!")
    done
    for n in ${pids[@]+"${pids[@]}"}; do wait "$n" || true; done
    for dir in ${alone[@]+"${alone[@]}"}; do _gates_recheck_run "$dir" ""; done
    for ((n = 1; n <= total; n++)); do
        _gates_recheck_report "$GATES_RECHECK_DIR/$n"
    done
    rm -rf "$GATES_RECHECK_DIR"
    GATES_RECHECK_DIR=""
}

# Работа, умершая до файла rc (убита, кончилось место), при барьере считается
# красной: молча пропавшая проверка была бы зелёной «ни о чём».
_gates_orphan_block() {  # каталог блока
    local dir=$1
    [ -f "$dir/name" ] || printf 'проверка №%s' "${dir##*/}" > "$dir/name"
    printf 'работа проверки оборвалась до вердикта\n' > "$dir/out"
    : > "$dir/last"; : > "$dir/note"; printf none > "$dir/kind"; printf 255 > "$dir/rc"
}

# Когда напечатано всё объявленное, база сбрасывается: следующая серия проверок
# начнёт с чистого каталога, а синхронный режим не копит каталоги.
_gates_reset_base() {
    [ "$GATES_NEXT_PRINT" -gt "$GATES_N" ] || return 0
    [ -n "$GATES_OUT_DIR" ] && rm -rf "$GATES_OUT_DIR"
    GATES_OUT_DIR=""; GATES_N=0; GATES_NEXT_PRINT=1; GATES_PIDS=()
}

_gates_flush() {  # [force]
    local dir
    while [ "$GATES_NEXT_PRINT" -le "$GATES_N" ]; do
        dir="$GATES_OUT_DIR/$GATES_NEXT_PRINT"
        if [ ! -f "$dir/rc" ]; then
            [ "${1:-}" = force ] || break
            _gates_orphan_block "$dir"
        fi
        _gates_print_block "$dir"
        GATES_NEXT_PRINT=$((GATES_NEXT_PRINT + 1))
    done
    _gates_reset_base
}

# Барьер: ждёт все фоновые работы по их pid (не голый `wait`: у ведущего прогона
# есть процесс tee, который кончается только вместе с прогоном) и допечатывает.
# `wait` — без перенаправления: сигнал посреди него оставил бы сохранённую копию
# канала tee открытой, и ловушка выхода ведущего ждала бы tee до предела.
gates_wait_all() {
    local n pid pids=()
    _gates_drain
    # Готовое печатается по мере готовности: длинная проверка в хвосте иначе держала
    # весь вывод до конца прогона (журнал самопроверки копии сети пуст до итога, 14.11.2026).
    # Ждём в порядке блоков (ключи массива порядка не держат) и по снятому списку:
    # допечатка, дошедшая до конца, обнуляет GATES_PIDS.
    for n in $(printf '%s\n' "${!GATES_PIDS[@]}" | sort -n); do
        pids+=("${GATES_PIDS[$n]}")
    done
    for pid in ${pids[@]+"${pids[@]}"}; do
        wait "$pid" || true
        _gates_flush
    done
    _gates_flush force
    if [ $((GATES_STAT_HIT + GATES_STAT_RUN + GATES_STAT_NONE)) -gt 0 ]; then
        printf -- '--- кэш: из кэша %d, прогнано %d, не кэшируются %d ---\n' \
            "$GATES_STAT_HIT" "$GATES_STAT_RUN" "$GATES_STAT_NONE"
        GATES_STAT_HIT=0; GATES_STAT_RUN=0; GATES_STAT_NONE=0
    fi
}

# ── вход ─────────────────────────────────────────────────────────────────────

_gates_new_block() {  # → номер в GATES_N, каталог создан
    [ -n "$GATES_OUT_DIR" ] || GATES_OUT_DIR=$(mktemp -d -t harness-run-gates-XXXXXX)
    GATES_N=$((GATES_N + 1))
    mkdir -p "$GATES_OUT_DIR/$GATES_N"
}

_gates_throttle() {
    local -a running
    while running=($(jobs -rp)) && [ "${#running[@]}" -ge "${GATES_JOBS:-1}" ]; do
        wait -n || true
    done
}

# Пул не пускает проверку при объявлении, а копит до барьера: тогда виден весь список, и
# долгие идут первыми (Р5 разбора выкатов, 17.12: долгая, объявленная в хвосте, стартовала
# последней и держала ворота одна). Номер блока — по объявлению: печать прежняя.
_gates_launch() {  # имя, группа, команда...
    local name=$1 group=$2 dir; shift 2
    _gates_new_block
    dir="$GATES_OUT_DIR/$GATES_N"
    printf '%s' "$name" > "$dir/name"
    printf '%s' "$group" > "$dir/group"
    printf '%s\0' "$@" > "$dir/cmd"
    GATES_QUEUE+=("$GATES_N")
}

# Секунды прошлых прогонов по имени проверки — один раз за прогон: присланные с заданием, иначе
# из журнала секунд.
_gates_load_durations() {
    [ -n "$GATES_DURATIONS_LOADED" ] && return 0
    GATES_DURATIONS_LOADED=1
    local py name secs row
    local -a sent
    if [ -n "${HARNESS_GATES_SECONDS:-}" ]; then
        IFS='|' read -r -a sent <<< "$HARNESS_GATES_SECONDS"
        for row in "${sent[@]}"; do
            name=${row%=*}; secs=${row##*=}
            [ -n "$name" ] && [[ $secs =~ ^[0-9]+(\.[0-9]+)?$ ]] && GATES_EST[$name]=$secs
        done
        return 0
    fi
    py=$(_gates_helper)
    [ -n "$py" ] || return 0
    while IFS=$'\t' read -r name secs; do
        GATES_EST[$name]=$secs
    done < <(python3 -I "$py" durations --journal "${GATES_TIMING_DIR:-$LOG_DIR}/gates-timing.jsonl")
}

# Очередь — в пул: короткие по возрастанию прошлых секунд, затем остальные по убыванию; без истории —
# перед долгими (может быть долгой, а из кэша кончится сразу). Равные — по объявлению.
_gates_drain() {
    [ "${#GATES_QUEUE[@]}" -gt 0 ] || return 0
    _gates_load_durations
    local n dir order secs
    local -a cmd
    order=$(for n in "${GATES_QUEUE[@]}"; do
        secs=${GATES_EST[$(< "$GATES_OUT_DIR/$n/name")]:-1000000000}
        if [ "${secs%.*}" -lt "$GATES_SHORT_SEC" ]; then printf '0\t%s\t%s\n' "$secs" "$n"
        else printf '1\t-%s\t%s\n' "$secs" "$n"; fi
    done | sort -t$'\t' -k1,1n -k2,2g -k3,3n | cut -f3)
    GATES_QUEUE=()
    for n in $order; do
        dir="$GATES_OUT_DIR/$n"
        mapfile -d '' cmd < "$dir/cmd"
        _gates_throttle
        ( _gates_job "$dir" "$(< "$dir/name")" "$(< "$dir/group")" "${cmd[@]}" ) &
        GATES_PIDS[$n]=$!
        _gates_flush
    done
}

_gates_run_inline() {  # имя, группа, команда...
    local name=$1 group=$2; shift 2
    _gates_new_block
    _gates_job "$GATES_OUT_DIR/$GATES_N" "$name" "$group" "$@"
    _gates_flush
}

_gates_check_one() {  # имя (шарда), команда...
    local name="$1" base; shift
    _gates_base "$name"; base=$GATES_BASE
    # Выборка (gates.sh --только): проверка вне списка не идёт и не считается.
    # Целое имя берёт все шарды, имя шарда — один.
    case "|${ONLY_CHECKS:-}|" in "||"|*"|$name|"*|*"|$base|"*) ;; *) return ;; esac
    GATES_SEEN[$name]=1; GATES_SEEN[$base]=1
    case "|${EXCEPT_CHECKS:-}|" in *"|$name|"*|*"|$base|"*) GATES_EXCEPT_SKIPPED+=("$name"); return ;; esac
    _gates_init
    if [ -n "${GATES_DEV_ONLY[$base]+x}" ] && [ "${HARNESS_DEV_GATES:-0}" != 1 ]; then
        GATES_DEV_SKIPPED+=("$name")
        return
    fi
    if [ "${#GATES_PROJECT[@]}" -gt 0 ] && [ -z "${GATES_PROJECT[$base]+x}" ]; then
        GATES_INTERNAL_SKIPPED=$((GATES_INTERNAL_SKIPPED + 1))
        return
    fi
    # Гейт без команды — самый опасный: он всегда зелёный и всегда молчит.
    # 11.09.2026 правка ворот текстом разорвала строку «указания», команда
    # уехала в хвост соседней, и гейт полсмены отчитывался «ок» ни о чём.
    if [ "$#" -eq 0 ]; then
        gates_wait_all
        RED=$((RED + 1))
        printf '  ПЛОХО · %s — гейт объявлен БЕЗ КОМАНДЫ: он зелёный всегда\n' "$name"
        echo "гейт объявлен без команды" | _gates_note_red "$name" 0
        return
    fi
    local group=${GATES_SERIAL[$base]:-}
    if [ "${GATES_JOBS:-1}" -le 1 ]; then
        _gates_run_inline "$name" "" "$@"
    elif [ "$group" = "одна" ]; then
        # Особая группа: проверка идёт ОДНА — пул ждёт её до и после.
        gates_wait_all
        _gates_run_inline "$name" "" "$@"
    else
        _gates_launch "$name" "$group" "$@"
    fi
}

# Проверка с числом шардов N > 1 в check-shards.yaml идёт N запусками «<команда> --шард i/N»
# под именами по образцу из данных; без записи или при N = 1 — одна проверка под своим именем.
проверка() {  # имя, команда...
    local name="$1" count i shard; shift
    _gates_shards_load
    count=${GATES_SHARDS[$name]:-1}
    if [ "$count" -le 1 ] || [ "$#" -eq 0 ]; then
        _gates_check_one "$name" "$@"
        return
    fi
    for ((i = 1; i <= count; i++)); do
        shard=${GATES_SHARD_PATTERN//\{проверка\}/$name}; shard=${shard//\{i\}/$i}; shard=${shard//\{n\}/$count}
        _gates_check_one "$shard" "$@" --шард "$i/$count"
    done
}

# ── замок прогона: второй на том же состоянии дерева присоединяется к первому ──

# Ворота судят рабочее дерево, а не один HEAD: ключ — HEAD, правки, неотслеживаемые
# файлы и доводы. Git идёт без GIT_INDEX_FILE: личный индекс помощника иначе менял
# бы ключ у того же дерева.
_gates_tree_key() {  # доводы...
    {
        env -u GIT_INDEX_FILE git -C "$GATES_ROOT" rev-parse HEAD
        env -u GIT_INDEX_FILE git -C "$GATES_ROOT" diff HEAD --binary
        env -u GIT_INDEX_FILE git -C "$GATES_ROOT" ls-files -o --exclude-standard -z \
            | (cd "$GATES_ROOT" && xargs -0 -r sha256sum)
        printf '%s\0' "$@"
        printf '%s' "${ONLY_CHECKS:-}"
        printf '\0%s' "${EXCEPT_CHECKS:-}"
    } 2>/dev/null | sha256sum | cut -d' ' -f1
}

# Сигнал одному ведущему (kill <pid>), а не всей группе, как у timeout и Ctrl-C,
# работ пула не трогает: они доживали бы сиротами и держали бы канал tee открытым.
# Дерево — потому что у работы есть внуки (подстановка $(…) и сама команда).
# Родитель гасится раньше детей: иначе работа успела бы записать вердикт убитой команды.
_gates_kill_tree() {  # pid
    local children child
    children=$(pgrep -P "$1")
    kill -TERM "$1" 2>/dev/null
    for child in $children; do _gates_kill_tree "$child"; done
}

# Все дети ведущего, кроме tee, а не только `jobs -rp`: синхронная проверка идёт в
# подстановке $(…) и в `jobs` её нет.
_gates_stop_pool() {
    local pid
    for pid in $(pgrep -P "$$"); do
        [ "$pid" = "$GATES_TEE_PID" ] || _gates_kill_tree "$pid"
    done
}

# Закрывает вывод ведущего, ждёт tee (тот дописывает файл) и кладёт код выхода.
# Ждать tee по таймеру, а не `wait`: демон, унаследовавший канал, держал бы tee вечно.
_gates_lead_finish() {  # код выхода
    local rc=$1 i state
    trap '' USR1
    _gates_stop_pool
    exec >&- 2>&-
    for ((i = 0; i < 100; i++)); do
        state=$(awk '{print $3}' "/proc/$GATES_TEE_PID/stat" 2>/dev/null)
        [ -z "$state" ] || [ "$state" = Z ] && break
        sleep 0.1
    done
    printf '%s' "$rc" > "$GATES_JOIN_BASE.rc.tmp" && mv "$GATES_JOIN_BASE.rc.tmp" "$GATES_JOIN_BASE.rc"
}

_gates_overrun() {
    printf '=== ворота превысили общий предел %s с — пул погашен, итог красный ===\n' "$GATES_RUN_LIMIT"
    # Итог — тем же журналом, что и у обычного конца: без строки панель показала бы прежний прогон.
    if [ -n "${ITOG_LOG:-}" ]; then
        printf '{"ts":"%s","режим":"%s","зелёных":%s,"красных":%s,"предел":true}\n' \
            "$(date -Is)" "${REZHIM:-}" "${GREEN:-0}" "$(( ${RED:-0} > 0 ? RED : 1 ))" >> "$ITOG_LOG" 2>/dev/null || true
    fi
    exit 124
}

# Сторож только шлёт USR1: bash исполняет ловушку и посреди чтения $(…), а детей
# гасит ловушка выхода. Ведущий, убитый KILL, ловушки не исполнит, и сторож
# становится сиротой: через предел его PID может принадлежать чужому процессу,
# которого USR1 по умолчанию убьёт, — поэтому сигнал только своему родителю.
_gates_arm_watchdog() {
    GATES_RUN_LIMIT=${GATES_RUN_TIMEOUT_SEC:-5400}
    if [[ ! "$GATES_RUN_LIMIT" =~ ^[0-9]+$ ]]; then
        # Нечисловой предел не выключает сторожа молча: ворота без предела виснут на часы.
        printf 'предел GATES_RUN_TIMEOUT_SEC не число: %s — взят предел по умолчанию 5400 с\n' "$GATES_RUN_LIMIT"
        GATES_RUN_LIMIT=5400
    fi
    [ "$GATES_RUN_LIMIT" -gt 0 ] || return 0
    trap _gates_overrun USR1
    ( sleep "$GATES_RUN_LIMIT"
      read -r _ _ _ parent _ < "/proc/$BASHPID/stat"
      [ "$parent" = "$$" ] && kill -USR1 "$$" ) > /dev/null 2>&1 &
    GATES_WATCHDOG_PID=$!
    disown "$GATES_WATCHDOG_PID"
}

# Ловушка СЦЕПЛЯЕТСЯ с уже стоящей (gates.sh ставит уборку каталога прогона):
# обычный `trap … EXIT` затёр бы её.
_gates_lead_start() {
    local prev
    prev=$(trap -p EXIT)
    export GATES_LEAD_PID=$$ GATES_LEAD_ROOT=$GATES_ROOT
    exec > >(tee "$GATES_JOIN_BASE.out") 2>&1
    GATES_TEE_PID=$!
    _gates_arm_watchdog
    eval "set -- ${prev:-trap -- : EXIT}"
    trap '_gates_lead_finish "$?"; '"$3" EXIT
}

# Выбор под коротким замком: есть живой ведущий без итога — присоединиться;
# иначе записать себя ведущим и убрать следы прежнего прогона.
_gates_join_decide() {  # → 0 вести, 1 присоединиться
    local leader
    exec 9> "$GATES_JOIN_DIR/gates-run.lock"
    flock 9
    leader=$(cat "$GATES_JOIN_BASE.pid" 2>/dev/null)
    if [ -n "$leader" ] && kill -0 "$leader" 2>/dev/null && [ ! -f "$GATES_JOIN_BASE.rc" ]; then
        GATES_LEADER=$leader
        exec 9>&-
        return 1
    fi
    printf '%s' "$$" > "$GATES_JOIN_BASE.pid"
    rm -f "$GATES_JOIN_BASE.out" "$GATES_JOIN_BASE.rc"
    exec 9>&-
    return 0
}

_gates_join_show() {  # вывод ведущего с байта GATES_JOIN_SHOWN до нынешнего конца файла
    local size
    size=$(stat -c %s "$GATES_JOIN_BASE.out" 2>/dev/null) || return 0
    [ "$size" -gt "$GATES_JOIN_SHOWN" ] || return 0
    tail -c +"$((GATES_JOIN_SHOWN + 1))" "$GATES_JOIN_BASE.out" | head -c "$((size - GATES_JOIN_SHOWN))"
    GATES_JOIN_SHOWN=$size
}

# Опрос раз в секунду, не flock: замок, унаследованный фоновыми детьми проверок,
# держался бы дольше прогона. 0 — итог получен и напечатан (выходить), 1 — ведущий оборвался.
_gates_join_wait() {
    printf 'присоединяюсь к прогону %s (то же состояние дерева)\n' "$GATES_LEADER"
    # Вывод ведущего — по мере хода, с места, до которого уже показан: присоединившаяся
    # самопроверка обновления копии иначе молчала до итога (копия сети 14.11.2026).
    GATES_JOIN_SHOWN=0
    while [ ! -f "$GATES_JOIN_BASE.rc" ]; do
        if ! kill -0 "$GATES_LEADER" 2>/dev/null && [ ! -f "$GATES_JOIN_BASE.rc" ]; then
            echo "ведущий прогон оборвался без итога — веду сам"
            return 1
        fi
        _gates_join_show
        sleep 1
    done
    _gates_join_show
    GATES_JOIN_RC=$(< "$GATES_JOIN_BASE.rc")
    return 0
}

gates_join_or_lead() {  # доводы...
    GATES_ROOT="${GATES_ROOT:-${ROOT:-$PWD}}"
    if [ -n "${GATES_LEAD_PID:-}" ] && kill -0 "$GATES_LEAD_PID" 2>/dev/null; then
        if [ -n "${GATES_LEAD_ROOT:-}" ] && [ "$(readlink -f "$GATES_LEAD_ROOT")" = "$(readlink -f "$GATES_ROOT")" ]; then
            printf 'уже внутри ворот (ведущий %s, корень %s) — вложенный прогон не запускается\n' "$GATES_LEAD_PID" "$GATES_ROOT"
            exit 75
        fi
        GATES_JOBS=1
        return 0
    fi
    unset GATES_LEAD_PID GATES_LEAD_ROOT
    if [ -z "${GATES_JOBS:-}" ]; then
        # Коробка runner берёт из среды задания только HARNESS_*: так приходит доля потоков очереди.
        GATES_JOBS=${HARNESS_GATES_JOBS:-$(( $(nproc) - 2 ))}
        [ "$GATES_JOBS" -ge 1 ] || GATES_JOBS=1
    fi
    GATES_JOIN_DIR="${GATES_JOIN_DIR:-$LOG_DIR}"
    GATES_JOIN_BASE="$GATES_JOIN_DIR/gates-run-$(_gates_tree_key "$@")"
    mkdir -p "$GATES_JOIN_DIR"
    while ! _gates_join_decide; do
        if _gates_join_wait; then
            exit "$GATES_JOIN_RC"
        fi
    done
    _gates_lead_start
}
