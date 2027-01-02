#!/usr/bin/env bash
#
# test_door_checks_memo.sh — проба памяти зелёных шагов набора двери проверок
# (scripts/lib/door_checks.sh, dchk_suite/dchk_steps).
#
# Зачем. Три шага зелёные, четвёртый оборван потолком → запись error, и без памяти повтор того же
# кода гонит всё заново.
#
# Контракт, который проба ждёт от библиотеки:
#   DCHK_MEMO_KEY — ключ кода (dchk_run ставит sha дерева коммита); пусто — памяти нет;
#     у набора без paths ключ памяти — он же и id образа (входы судит
#     test_door_checks_inputs.sh);
#   шаг, прошедший passed, запоминается в $DCHK_LOG_ROOT по (ключ, набор, номер шага,
#     хэш образа, пользователя, порога повтора и всех шагов набора с первого по этот);
#   память берётся набором целиком; по одному шагу — только у набора с independent_steps: true
#     (им помечены все случаи, кроме з);
#   повтор с тем же ключом шаг из памяти не исполняет, в вывод — «шаг N: из кэша <ключ>»,
#     и считает его в DCHK_PASSED; итог passed — только если зелёны все шаги;
#   красный (failed) и неотработавший (error) шаг не запоминаются;
#   другой ключ или изменённые dir/cmd/env шага — шаг гонится заново;
#   STACK_CHECK_ENV — переменные машины: идут в env каждого шага, старше env шага, входят в хэш шага;
#   строка «@@dchk full» в журнале зелёного набора без шагов из памяти — день UTC в
#     last-full-<набор>; следующим прогонам он идёт шагам в DCHK_LAST_FULL, в хэш шага не входит.
#
# docker ПОДСТАВНОЙ (подход test_door_checks_stall.sh): `exec` исполняет команду шага
# здесь же через sh -c в каталоге состояния случая; каждый шаг пишет свой номер в
# файл calls — так видно, какие шаги действительно исполнились. Обрыв — потолок
# безопасности 3 × timeout_s (timeout_s 20 → 60 с: под нагрузкой хоста шаги до обрыва должны успеть).
#
#   bash scripts/test_door_checks_memo.sh        (фоном; ~1 мин)
#   HARNESS_DOOR_CHECKS_LIB=<копия> — испытуемая библиотека (мутация копии).
# Код: 0 — неудач нет, 1 — есть. Итог: «DOOR-CHECKS-MEMO: случаев N, неудач M».
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
source "$HERE/lib/selftest_cases.sh"

T=$(mktemp -d -t door-memo-proba.XXXXXX)
SIDS=()
cleanup() {
    local sid
    for sid in ${SIDS[@]+"${SIDS[@]}"}; do pkill -KILL -s "$sid" 2>/dev/null; done
    rm -rf "$T"
}
trap cleanup EXIT

mkdir -p "$T/bin"
cat > "$T/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_STATE/docker.log"
kill_tree() {
    local kid
    for kid in $(pgrep -P "$1"); do kill_tree "$kid"; done
    kill -TERM "$1" 2>/dev/null
}
case "$1" in
    exec)
        shift
        while [ $# -gt 0 ]; do case "$1" in -w|-e) shift 2 ;; *) break ;; esac; done
        cont=$1
        cmd=${*: -1}
        printf '%s\n' "$$" >> "$FAKE_STATE/$cont.pids"
        cd "$FAKE_STATE" && exec sh -c "$cmd"
        ;;
    rm)
        shift
        for c in "$@"; do
            [ -f "$FAKE_STATE/$c.pids" ] || continue
            while read -r p; do kill_tree "$p"; done < "$FAKE_STATE/$c.pids"
            : > "$FAKE_STATE/$c.pids"
        done
        ;;
    run) echo "подставной-контейнер" ;;
    image) [ "$2" = inspect ] && echo "sha256:proba" ;;
esac
exit 0
SH
chmod +x "$T/bin/docker"
printf 'MemTotal:       65536000 kB\nMemAvailable:   20480000 kB\n' > "$T/meminfo"

DRIVER='say() { printf "%s\n" "$*"; }
source "$1" || { say "ПРОБА: библиотека не подключилась"; exit 127; }
DCHK_ID=proba; DCHK_PREFIX=memo-check-; DCHK_UID=${PROBA_UID:-1:1}; DCHK_LOG_ROOT=$FAKE_STATE/door-checks
DCHK_MEMO_KEY=$3
DCHK_RESULTS_DIR=$FAKE_STATE/results
mkdir -p "$DCHK_LOG_ROOT" "$DCHK_RESULTS_DIR"
dchk_limits_ok || exit 1
dchk_suite "$2" "${3:0:8}" ""
say "ИСХОД=$DCHK_RESULT"
say "ПРОЙДЕНО=$DCHK_PASSED"
say "ИЗ-ПАМЯТИ=$(jq -c ".remembered // null | map(.step)?" "$DCHK_RESULTS_DIR/nabor.json")"'

# Шаги: каждый пишет свой номер в calls. Флаг-файл в каталоге случая (slow, red)
# решает исход, а команда шага от прогона к прогону та же.
step() {  # $1 номер, $2 хвост команды (необязательно), $3 env JSON (необязательно)
    local env=${3:-}
    jq -cn --arg c "echo $1 >> calls; echo шаг $1${2:+; $2}" --argjson e "${env:-null}" '{dir: ".", cmd: $c, env: ($e // {})}'
}
SLOW='if [ -f slow ]; then echo тянет; sleep 5000; fi'
RED='if [ -f red ]; then echo красный; exit 1; fi'
suite() { jq -cn --argjson s "$(jq -s -c . )" '{name: "nabor", base: "proba:base", image: "proba:img", install: "",
          manifests: [], stand: "none", timeout_s: 20, stall_s: 900, independent_steps: true, steps: $s}'; }
dependent() { suite | jq -c 'del(.independent_steps)'; }  # шаги опираются на след прежних

# run_case <случай> <ключ> <JSON набора>: прогон набора в каталоге случая (память живёт
# между прогонами одного случая). Вывод OUT, исполненные шаги CALLS («1 2»).
run_case() {
    local st="$T/$1" sid floor=800
    mkdir -p "$st"
    [ ! -f "$st/slow" ] || floor=1  # потолок рвёт только прогон, которому обрыв и нужен
    : > "$st/calls"
    setsid env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 HOME="$st" \
        HARNESS_LOG_DIR="$st" HARNESS_TASK=- FAKE_STATE="$st" \
        STACK_CHECK_MIN_FREE_MB=1024 DEPLOY_CHECK_MEMINFO="$T/meminfo" \
        DEPLOY_CHECK_STALL_POLL_SEC=1 DEPLOY_CHECK_CEILING_MIN_SEC="$floor" PROBA_UID="${PROBA_UID:-}" \
        STACK_CHECK_RETRY_FAILED="${RETRY:-}" STACK_CHECK_ENV="${MACHINE_ENV:-}" TMPDIR="$st" DEPLOY_CHECK_FULL_DIR="${FULL_DIR:-}" \
        timeout -k 2 900 bash -c "$DRIVER" memo-proba "$LIB" "$3" "$2" > "$st/out" 2>&1 &
    sid=$!
    SIDS+=("$sid")
    wait "$sid"
    pkill -KILL -s "$sid" 2>/dev/null
    OUT=$(cat "$st/out")
    CALLS=$(tr '\n' ' ' < "$st/calls" | sed 's/ $//')
    printf '    [%s/%s] исполнены шаги: «%s»; %s\n' "$1" "${2:0:6}" "$CALLS" "$(grep -E '^(ИСХОД|ПРОЙДЕНО)=' <<<"$OUT" | tr '\n' ' ')"
}
res() { grep '^ИСХОД=' <<<"$OUT" | tail -1; }
remembered() { grep '^ИЗ-ПАМЯТИ=' <<<"$OUT" | tail -1; }
passed_n() { grep '^ПРОЙДЕНО=' <<<"$OUT" | tail -1; }
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }
K1=aaaaaaaa11111111aaaaaaaa11111111aaaaaaaa
K2=bbbbbbbb22222222bbbbbbbb22222222bbbbbbbb
# Те же первые 12 знаков, что у K1: имя файла памяти совпадает, код — другой.
K1_TWIN=aaaaaaaa1111ffffffffffffffffffffffffffff

echo "--- память зелёных шагов набора ($LIB)"

# ── а. последний шаг оборван потолком ──────────────────────────────────────
# Почему: зелёные части pytest не должны гоняться снова из-за обрыва браузерного шага.
echo "── а. 1, 2 зелёные, 3-й оборван потолком → error; повтор того же кода гонит только 3-й"
J=$( { step 1; step 2; step 3 "$SLOW"; } | suite)
mkdir -p "$T/a"; touch "$T/a/slow"
run_case a "$K1" "$J"
case_check "а: первый прогон — error" "ИСХОД=error" "$(res)"
case_check "а: первый прогон исполнил все три" "1 2 3" "$CALLS"
rm -f "$T/a/slow"
run_case a "$K1" "$J"
case_check "а: повтор — passed" "ИСХОД=passed" "$(res)"
case_check "а: повтор исполнил только 3-й" "3" "$CALLS"
case_check "а: повтор считает зелёными все три" "ПРОЙДЕНО=3" "$(passed_n)"
case_check "а: в выводе — «из кэша»" да "$(has "$OUT" 'из кэша')"
# Почему: записка выката должна показывать, что зелёное — не из этого прогона (И-2).
case_check "а: в записке набора — шаги из памяти 1, 2" "ИЗ-ПАМЯТИ=[1,2]" "$(remembered)"
run_case a "$K1" "$J"
case_check "а: третий прогон, всё в памяти — passed" "ИСХОД=passed" "$(res)"
case_check "а: третий прогон ничего не исполнил" "" "$CALLS"
case_check "а: третий прогон — в записке все три из памяти" "ИЗ-ПАМЯТИ=[1,2,3]" "$(remembered)"

# ── а2. средний шаг оборван потолком ───────────────────────────────────────
# Почему: оборванный шаг не зелёный — его и непрошедшие за ним гонять, зелёный до него — нет.
echo "── а2. 2-й из трёх оборван потолком → error; повтор гонит 2-й и 3-й, не 1-й"
J=$( { step 1; step 2 "$SLOW"; step 3; } | suite)
mkdir -p "$T/a2"; touch "$T/a2/slow"
run_case a2 "$K1" "$J"
case_check "а2: первый прогон — error" "ИСХОД=error" "$(res)"
case_check "а2: первый прогон дошёл до 2-го" "1 2" "$CALLS"
rm -f "$T/a2/slow"
run_case a2 "$K1" "$J"
case_check "а2: повтор — passed" "ИСХОД=passed" "$(res)"
case_check "а2: повтор исполнил 2-й и 3-й" "2 3" "$CALLS"
case_check "а2: повтор считает зелёными все три" "ПРОЙДЕНО=3" "$(passed_n)"

# ── б. другой код ──────────────────────────────────────────────────────────
# Почему: зелёное по одному коду ничего не говорит о другом.
echo "── б. память по ключу K1, повтор по K2 → гонятся все три"
J=$( { step 1; step 2; step 3 "$SLOW"; } | suite)
mkdir -p "$T/b"; touch "$T/b/slow"
run_case b "$K1" "$J"
rm -f "$T/b/slow"
run_case b "$K2" "$J"
case_check "б: другой ключ — исполнены все три" "1 2 3" "$CALLS"
case_check "б: другой ключ — passed" "ИСХОД=passed" "$(res)"
case_check "б: другой ключ — в записке из памяти ничего" "ИЗ-ПАМЯТИ=[]" "$(remembered)"

# ── в. изменённый шаг при том же коде ─────────────────────────────────────
# Почему: шаг — это команда и среда; другая команда или env по тому же коду — другая проверка.
echo "── в. тот же K1: у 1-го изменена команда, у 2-го env → оба гонятся заново"
J=$( { step 1; step 2; step 3 "$SLOW"; } | suite)
mkdir -p "$T/v"; touch "$T/v/slow"
run_case v "$K1" "$J"
rm -f "$T/v/slow"
J=$( { step 1 "true"; step 2 "" '{"TEST_CHUNKS":"4"}'; step 3 "$SLOW"; } | suite)
run_case v "$K1" "$J"
case_check "в: изменённая команда — шаг 1 исполнен" да "$(has " $CALLS " ' 1 ')"
case_check "в: изменённый env — шаг 2 исполнен" да "$(has " $CALLS " ' 2 ')"
case_check "в: исход passed" "ИСХОД=passed" "$(res)"

# ── г. красный шаг ─────────────────────────────────────────────────────────
# Почему: память — только для зелёного; красный, записанный зелёным, пустил бы на прод сломанное.
echo "── г. 2-й красный (exit 1) → failed; повтор того же K1 гонит 2-й снова и снова failed"
J=$( { step 1; step 2 "$RED"; step 3; } | suite)
mkdir -p "$T/g"; touch "$T/g/red"
run_case g "$K1" "$J"
case_check "г: первый прогон — failed" "ИСХОД=failed" "$(res)"
run_case g "$K1" "$J"
case_check "г: повтор исполнил 2-й (красный не в памяти), 1-й — нет" "2" "$CALLS"
case_check "г: повтор — failed" "ИСХОД=failed" "$(res)"

# ── д. без ключа памяти нет ────────────────────────────────────────────────
# Почему: прогон без кода-ключа (самотесты, ручной вызов) не должен ни читать, ни писать память.
echo "── д. DCHK_MEMO_KEY пуст → дважды подряд исполнены все шаги"
J=$( { step 1; step 2; } | suite)
run_case d "" "$J"
run_case d "" "$J"
case_check "д: без ключа повтор исполнил всё" "1 2" "$CALLS"

# ── е. тот же код, другой пользователь набора ──────────────────────────────
# Почему: шаг исполняется под пользователем и стендом из ключей харнеса, а не из дерева;
# зелёное под одним из них не доказывает зелёное под другим.
echo "── е. тот же K1, другой STACK_CHECK_UID (DCHK_UID) → шаги гонятся заново"
J=$( { step 1; step 2; } | suite)
run_case e "$K1" "$J"
PROBA_UID=2:2 run_case e "$K1" "$J"
case_check "е: другой пользователь — исполнены оба" "1 2" "$CALLS"
case_check "е: другой пользователь — из памяти ничего" "ИЗ-ПАМЯТИ=[]" "$(remembered)"

# ── ж. два кода с общим началом ключа ──────────────────────────────────────
# Почему: файл памяти назван по 12 знакам ключа; запись должна сверяться с ключом целиком,
# иначе зелёное одного дерева засчитается другому.
echo "── ж. память по K1, повтор по K1_TWIN (те же 12 знаков) → гонятся оба"
J=$( { step 1; step 2; } | suite)
run_case zh "$K1" "$J"
run_case zh "$K1_TWIN" "$J"
case_check "ж: другое дерево с тем же началом — исполнены оба" "1 2" "$CALLS"
case_check "ж: другое дерево — из памяти ничего" "ИЗ-ПАМЯТИ=[]" "$(remembered)"

# ── ж2. запись памяти с чужим ключом в том же файле ───────────────────────
# Почему: ключ памяти теперь — хэш входов набора (dchk_suite_key), и два дерева в одно имя файла
# пробой не свести; поэтому совпадение имени ставим руками: запись с тем же началом ключа, но не
# тем ключом целиком, не должна засчитаться.
echo "── ж2. в файле памяти запись с ключом «то же начало, иной хвост» → шаги гонятся"
J=$( { step 1; step 2; } | suite)
run_case zh2 "$K1" "$J"
for f in "$T"/zh2/door-checks/memo-*.jsonl; do
    jq -c '.key |= (.[0:12] + "ffffffffffffffffffff")' "$f" > "$f.tmp" && mv "$f.tmp" "$f"
done
run_case zh2 "$K1" "$J"
case_check "ж2: чужой ключ в записи — исполнены оба" "1 2" "$CALLS"
case_check "ж2: чужой ключ — из памяти ничего" "ИЗ-ПАМЯТИ=[]" "$(remembered)"

# ── з. шаги опираются друг на друга ────────────────────────────────────────
# Почему: контейнер каждый раз новый. Шаг 2 читает след шага 1 (сборка, миграции): возьми дверь
# шаг 1 из памяти — повтор краснел бы там, где чистый прогон зелёный, и так на каждом повторе.
echo "── з. без independent_steps: 2-й красный → повтор с 1-го; зелёны все → из памяти целиком"
J=$( { step 1; step 2 "$RED"; } | dependent)
mkdir -p "$T/z"; touch "$T/z/red"
run_case z "$K1" "$J"
rm -f "$T/z/red"
run_case z "$K1" "$J"
case_check "з: повтор исполнил и 1-й" "1 2" "$CALLS"
case_check "з: повтор — из памяти ничего" "ИЗ-ПАМЯТИ=[]" "$(remembered)"
run_case z "$K1" "$J"
case_check "з: зелёный набор — из памяти целиком" " ИЗ-ПАМЯТИ=[1,2]" "$CALLS $(remembered)"

# ── и. сменилась команда раннего шага ─────────────────────────────────────
# Почему: зелёное шага 2 доказано после прежнего шага 1; после другого — ничего не доказано.
echo "── и. тот же K1, у 1-го другая команда → 2-й тоже гонится"
run_case i "$K1" "$( { step 1; step 2; } | suite)"
run_case i "$K1" "$( { step 1 true; step 2; } | suite)"
case_check "и: исполнены оба" "1 2" "$CALLS"

# ── к. порог повтора ───────────────────────────────────────────────────────
# Почему: зелёное со второго раза — не зелёное для двери, где повтор выключен.
echo "── к. зелёное при STACK_CHECK_RETRY_FAILED=5, затем ключ пуст → шаги гонятся заново"
J=$( { step 1; step 2; } | suite)
RETRY=5 run_case k "$K1" "$J"
run_case k "$K1" "$J"
case_check "к: исполнены оба" "1 2" "$CALLS"

# ── л. поле independent_steps сняли ───────────────────────────────────────
# Почему: шаги, зелёные каждый в своём контейнере, не доказывают набор в одном.
echo "── л. зелёное с independent_steps, затем поле снято → шаги гонятся заново"
run_case l "$K1" "$( { step 1; step 2; } | suite)"
run_case l "$K1" "$( { step 1; step 2; } | dependent)"
case_check "л: исполнены оба" "1 2" "$CALLS"

# ── м. день последнего полного прогона ────────────────────────────────────
# Почему: продукт гоняет полный набор раз в срок; день, который правят руками, забывают, и полный
# шёл бы на каждом выкате. День от красного или собранного из памяти прогона отложил бы полный зря.
echo "── м. зелёный с «@@dchk full» пишет день, следующий прогон получает его в DCHK_LAST_FULL"
FULL='echo "@@dchk full"'
day() { cat "$T/$1/door-checks/last-full-nabor" 2>/dev/null || echo нет; }
given() { grep -o 'DCHK_LAST_FULL=[^ ]*' "$T/$1/docker.log" | tail -1; }
put_day() { mkdir -p "$T/$1/door-checks"; printf "$2" > "$T/$1/door-checks/last-full-nabor"; }
TODAY=$(date -u +%F)
J=$( { step 1 "$FULL"; step 2; } | suite)
run_case m1 "$K1" "$J"
# Полночь UTC посреди прогона: верен и день, что наступил.
[ "$(day m1)" = "$TODAY" ] || TODAY=$(date -u +%F)
case_check "м: зелёный полный записал день" "$TODAY" "$(day m1)"
case_check "м: первому прогону день не подан" "" "$(given m1)"
run_case m1 "$K1" "$J"
case_check "м: тот же код после полного — из памяти целиком" " ИЗ-ПАМЯТИ=[1,2]" "$CALLS $(remembered)"
run_case m1 "$K2" "$(step 1 | suite)"
case_check "м: следующему прогону день подан" "DCHK_LAST_FULL=$TODAY" "$(given m1)"
run_case m2 "$K1" "$( { step 1; step 2 'echo "x @@dchk full"'; } | suite)"
case_check "м: без своей строки метки дня нет" нет "$(day m2)"
mkdir -p "$T/m3"; touch "$T/m3/red"
J=$( { step 1; step 2 "$FULL; $RED"; } | suite)
run_case m3 "$K1" "$J"
case_check "м: красный полный дня не ставит" "ИСХОД=failed/нет" "$(res)/$(day m3)"
rm -f "$T/m3/red"
run_case m3 "$K1" "$J"
case_check "м: зелёный с шагом из памяти дня не ставит" "ИСХОД=passed/[1]/нет" "$(res)/$(remembered | cut -d= -f2)/$(day m3)"
FULL_DIR="$T/m4-obshchij/dni" run_case m4 "$K1" "$(step 1 "$FULL" | suite)"
case_check "м: DEPLOY_CHECK_FULL_DIR — день там, а не в журналах" "$TODAY/нет" "$(cat "$T/m4-obshchij/dni/last-full-nabor" 2>/dev/null)/$(day m4)"

echo "── м5. битый день: шагам не подан, прогон идёт, зелёный полный его переписывает"
for bad in '' 'мусор\n' '2026-02-31\n' '2999-01-01\n' '2026-01-01 x\n' '2026-01-01\r\n' '$(touch pwned)\n' '\000\001\n'; do
    put_day m5 "$bad"
    rm -f "$T"/m5/door-checks/memo-*.jsonl
    run_case m5 "$K1" "$(step 1 | suite)"
    case_check "м5: «$bad» — зелёный, дня у шага нет, отказ назван" "ИСХОД=passed//да" "$(res)/$(given m5)/$(has "$OUT" 'не разобран')"
done
put_day m5 '2026-01-01'
run_case m5 "$K2" "$(step 1 "$FULL" | suite)"
case_check "м5: день без перевода строки годен" "DCHK_LAST_FULL=2026-01-01" "$(given m5)"
case_check "м5: полный переписал день" "$TODAY" "$(day m5)"

echo "── м6. день не записать и не прочесть (на его месте каталог) — выкат не краснеет"
mkdir -p "$T/m6/door-checks/last-full-nabor"
run_case m6 "$K1" "$(step 1 "$FULL" | suite)"
case_check "м6: зелёный, отказ записи назван" "ИСХОД=passed/да" "$(res)/$(has "$OUT" 'не записан')"

# Почему: спеку второго сервера собирает другой код, и день мог бы туда не доехать.
echo "── м7. шаг второго сервера несёт тот же день"
api_env() {
    HARNESS_LOG_DIR="$T" bash -c 'say() { :; }; source "$1"; DCHK_LAST_FULL=$2; dchk_api_step "$3" 1' _ "$LIB" "$1" "$(step 1 "" '{"A":"b"}')" \
        | jq -c '[.env.A, .env.DCHK_LAST_FULL]'
}
case_check "м7: день в env шага" '["b","2026-01-01"]' "$(api_env 2026-01-01)"
case_check "м7: дня нет — env прежний" '["b",null]' "$(api_env "")"

# Почему: полный набор включает машина, а не ветка; зелёное без переменной за такой прогон не сойдёт.
echo "── н. STACK_CHECK_ENV доходит до каждого шага и входит в память"
passed_env() { grep '^exec ' "$T/$1/docker.log" | grep -oE -- '-e (SUITE|KEEP)=[^ ]*' | tr '\n' ' ' | sed 's/ $//'; }
J=$( { step 1 "" '{"SUITE":"fast","KEEP":"1"}'; step 2; } | suite)
run_case n1 "$K1" "$J"
case_check "н: ключ пуст — env шага прежний" "1 2/-e SUITE=fast -e KEEP=1" "$CALLS/$(passed_env n1)"
: > "$T/n1/docker.log"
MACHINE_ENV="SUITE=full=a,b" run_case n1 "$K1" "$J"
case_check "н: тот же код с переменной — шаги идут заново, она старше env шага" \
    "1 2/-e SUITE=full=a,b -e KEEP=1 -e SUITE=full=a,b" "$CALLS/$(passed_env n1)"
env_ok() { bash -c 'say() { printf "%s\n" "$*"; }; source "$1"; STACK_CHECK_ENV=$2; dchk_env_ok' _ "$LIB" "$1" 2>&1; echo "код $?"; }
case_check "н: годные слова — без отказа" "код 0" "$(env_ok "A=1 B_2=")"
for bad in "BARE" "1A=x" "DCHK_WORKERS=9"; do
    out=$(env_ok "$bad")
    case_check "н: «$bad» — отказ с именем ключа" "да да" "$(has "$out" "код 1") $(has "$out" STACK_CHECK_ENV)"
done
case_check "н: значение в отказ не печатается" нет "$(has "$(env_ok "1A=значение-стенда")" значение-стенда)"
git init -q "$T/repo"
printf 'suites: []\n' > "$T/repo/checks.yaml"
git -C "$T/repo" add -A
git -C "$T/repo" -c user.email=p@p -c user.name=проба commit -qm стенд
file_sha() { PRODUCT_REPO="$T/repo" STACK_CHECKS_FILE=checks.yaml STACK_CHECK_ENV="$1" bash -c 'say() { :; }; source "$1"; dchk_file_sha HEAD' _ "$LIB" 2>/dev/null; }
case_check "н: хэш записки без ключа — 64 знака" 64 "$(file_sha "" | tr -d '\n' | wc -c)"
case_check "н: записка прогона без переменной не подходит прогону с ней" "другой" \
    "$([ "$(file_sha "")" = "$(file_sha SUITE=full)" ] && echo тот же || echo другой)"

echo "DOOR-CHECKS-MEMO: случаев $CASES_PATHS, неудач $CASES_FAILED"
[ "$CASES_FAILED" = 0 ]
