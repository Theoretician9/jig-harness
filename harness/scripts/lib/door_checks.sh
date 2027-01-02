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
# STACK_CHECKS_FILE STACK_CHECKS_ONLY STACK_CHECK_ENV STACK_CHECK_MIN_FREE_MB STACK_CHECK_UID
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

# Функции — частями door_checks_*.sh, в порядке определения; здесь — ключи и состояние. Все части читаются разом:
# прочитанная посреди выката могла бы прийти уже из новой версии харнеса. Нет части — source роняет дверь (set -e).
SCRIPTS_REAL="$(dirname "$DCHK_DIR")"
DOOR_PARTS_READ=""
# Пустую или оборванную между функциями часть source принимает молча, а ненайденная функция внутри `if` и `||`
# читается как обычный отказ шага. Поэтому каждая часть отмечается последней строкой; нет отметки — выката нет.
door_parts_whole() {  # $@ = имена частей без door_ и .sh
    local part
    for part; do
        [[ "$DOOR_PARTS_READ " == *" $part "* ]] && continue
        echo "дверь выката: часть door_$part.sh пуста или оборвана — выкат отменён; переложи харнес заново" >&2
        return 1
    done
}
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_limits.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_stand.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_watch.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_flaky.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_memo.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_parts.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_api.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/door_checks_run.sh"
door_parts_whole checks_limits checks_stand checks_watch checks_flaky checks_memo checks_parts checks_api checks_run
