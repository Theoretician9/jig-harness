#!/usr/bin/env bash
#
# test_door_checks_stall.sh — проба предела набора двери проверок по ЗАВИСАНИЮ,
# а не по стене времени (scripts/lib/door_checks.sh, dchk_exec/dchk_steps).
#
# Зачем. Стена времени убивает живой набор, который просто долгий; судить надо зависание — нет
# движения в журнале.
#
# Контракт, который проба ждёт от библиотеки:
#   поле набора stall_s (целое > 0; нет — ключ STACK_CHECK_STALL_SEC, умолчание 900): журнал набора не растёт
#     stall_s секунд — набор снят, DCHK_RESULT=error, причина словами
#     «завис: нет движения …» (не «таймаут»);
#   без ключа STACK_CHECK_WALL_MAX_SEC timeout_s — потолок безопасности: живой набор идёт и дольше timeout_s, но не
#     дольше 3 × timeout_s (и не меньше DEPLOY_CHECK_CEILING_MIN_SEC, штатно 14400; в пробе 1); за потолком — error со словами «потолок безопасности»;
#   DEPLOY_CHECK_STALL_POLL_SEC — шаг опроса журнала (штатно 30 с), дверь пробы;
#   server_checks.py parse_suite пропускает stall_s в JSON набора; поля нет — в JSON его
#     нет (предел даёт ключ harness.conf); не целое / ≤ 0 — отказ.
#
# docker ПОДСТАВНОЙ: проба судит часы и журнал двери, а не cgroup (это судит
# test_door_checks.sh на настоящем docker). Подставной `exec` исполняет команду
# шага здесь же через sh -c (pid не меняется — timeout и kill бьют в него),
# `rm -f <контейнер>` снимает дерево процессов, запущенных этим контейнером.
# Драйвер зовёт dchk_suite напрямую под env -i в своей сессии (setsid): уборка
# снимает всю сессию, брошенного не остаётся.
#
#   bash scripts/test_door_checks_stall.sh        (фоном; ~1 мин)
#   HARNESS_DOOR_CHECKS_LIB=<копия> — испытуемая библиотека (мутация копии).
# Код: 0 — неудач нет, 1 — есть. Итог: «DOOR-CHECKS-STALL: случаев N, неудач M».
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
PY="${HARNESS_SERVER_CHECKS_PY:-$(dirname "$LIB")/server_checks.py}"
source "$HERE/lib/selftest_cases.sh"

T=$(mktemp -d -t door-stall-proba.XXXXXX)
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
        # Опрос через exec сам тратит процессор контейнера: каждый ответ на 0,3 с больше прежнего.
        if [ "$cmd" = /sys/fs/cgroup/cpu.stat ]; then
            echo x >> "$FAKE_STATE/cpu-polls"
            echo "usage_usec $(($(wc -l < "$FAKE_STATE/cpu-polls") * 300000))"
            exit 0
        fi
        printf '%s\n' "$$" >> "$FAKE_STATE/$cont.pids"
        cd "$FAKE_STATE" && exec sh -c "$cmd"
        ;;
    rm)
        shift
        for c in "$@"; do
            [ -f "$FAKE_STATE/$c.pids" ] || continue
            while read -r p; do kill_tree "$p"; done < "$FAKE_STATE/$c.pids"
        done
        ;;
    run) echo "подставной-контейнер" ;;
    inspect) echo podstavnoj ;;
esac
exit 0
SH
chmod +x "$T/bin/docker"
printf 'MemTotal:       65536000 kB\nMemAvailable:   20480000 kB\n' > "$T/meminfo"

DRIVER='say() { printf "%s\n" "$*"; }
source "$1" || { say "ПРОБА: библиотека не подключилась"; exit 127; }
DCHK_ID=proba; DCHK_PREFIX=stall-check-; DCHK_UID=1:1; DCHK_LOG_ROOT=$FAKE_STATE
DCHK_RESULTS_DIR=$FAKE_STATE/results; mkdir -p "$DCHK_RESULTS_DIR"
dchk_limits_ok || exit 1
dchk_suite "$2" sha8 ""
say "ИСХОД=$DCHK_RESULT"'

# KEYS — ключи harness.conf случая; stall_s 0 — поля у набора нет.
KEYS=()
# run_suite <случай> <timeout_s> <stall_s> <cmd> [<cmd2>]: набор на «готовом» образе (без
# установки и сети), один или два шага. Вывод OUT, секунды SECS, журнал набора LOGF.
run_suite() {
    local st="$T/$1" json t0 sid cgroup="$T/$1/cgroup/${CGROUP_DIR:-system.slice/docker-podstavnoj.scope}"
    mkdir -p "$cgroup"
    echo 'usage_usec 1000000' > "$cgroup/cpu.stat"
    json=$(jq -cn --arg n "$1" --argjson t "$2" --argjson s "$3" --arg c "$4" --arg c2 "${5:-}" --argjson x "${EXTRA:-{\}}" \
        '$x + {name: $n, base: "proba:base", image: "proba:img", install: "", manifests: [],
          stand: "none", timeout_s: $t, steps: ([$c, $c2] | map(select(. != "") | {dir: ".", cmd: ., env: {}}))}
         + (if $s > 0 then {stall_s: $s} else {} end)')
    t0=$(date +%s)
    setsid env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 HOME="$st" \
        HARNESS_LOG_DIR="$st" HARNESS_TASK=- FAKE_STATE="$st" DEPLOY_CHECK_CGROUP_ROOT="$st/cgroup" \
        STACK_CHECK_MIN_FREE_MB=1024 DEPLOY_CHECK_MEMINFO="$T/meminfo" \
        DEPLOY_CHECK_STALL_POLL_SEC=1 DEPLOY_CHECK_CEILING_MIN_SEC="${CEIL_MIN-1}" DEPLOY_CHECK_CEILING_MAX_SEC="${CEIL_MAX:-}" ${KEYS[@]+"${KEYS[@]}"} \
        timeout -k 2 "$((RUN_LIMIT * 10))" bash -c "$DRIVER" stall-proba "$LIB" "$json" > "$st/out" 2>&1 &
    sid=$!
    SIDS+=("$sid")
    wait "$sid"
    pkill -KILL -s "$sid" 2>/dev/null
    SECS=$(( $(date +%s) - t0 ))
    OUT=$(cat "$st/out")
    LOGF="$st/sha8-$1.log"
}
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }
# Верхней границы нет: секунды под нагрузкой хоста судят машину, а чем снят набор, говорит причина.
not_before() { [ "$1" -ge "$2" ] && echo да || echo "нет ($1 с)"; }
show() { printf '    → %s с\n' "$SECS"; printf '%s\n' "$OUT" | tail -3 | sed 's/^/      | /'; }

echo "--- предел набора по зависанию ($LIB)"

# ── а. живой набор дольше timeout_s ────────────────────────────────────────
# Почему: стена timeout_s сняла бы живой набор на полпути.
echo "── а. пишет строку раз в 1 с, идёт 24 с при timeout_s 20, stall_s 15 → passed"
RUN_LIMIT=40
run_suite zhivoj 20 15 'i=0; while [ $i -lt 24 ]; do echo "тик $i"; i=$((i+1)); sleep 1; done'
show
case_check "а: живой набор дольше timeout_s — passed" "ИСХОД=passed" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1)"
case_check "а: дошёл до последней строки (тик 23)" да "$(grep -qx 'тик 23' "$LOGF" 2>/dev/null && echo да || echo нет)"
case_check "а: не снят «таймаутом»" нет "$(has "$OUT" таймаут)"

# ── б. замолчавший набор ───────────────────────────────────────────────────
# Почему: зависший набор держит выкат; ждать его до потолка — простой.
echo "── б. одна строка и тишина, timeout_s 40, stall_s 3 → error «завис» задолго до потолка 120 с"
RUN_LIMIT=25
run_suite molchun 40 3 'echo старт; sleep 100'
show
case_check "б: исход error" "ИСХОД=error" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1)"
case_check "б: причина «завис: нет движения»" да "$(has "$OUT" 'завис: нет движения')"
case_check "б: не «таймаут»" нет "$(has "$OUT" таймаут)"
case_check "б: снят не раньше stall_s" да "$(not_before "$SECS" 3)"

# ── л. процессор судится с хоста ────────────────────────────────────────────
# Почему: опрос через docker exec тратит процессор того же контейнера и под нагрузкой хоста
# сам обнулял тишину — зависший набор держал замок проверок до стены. Случай «б» судит то же
# при драйвере cgroup systemd, здесь — при cgroupfs.
echo "── л. драйвер cgroupfs: cpu.stat хоста стоит, ответ через exec рос бы → error «завис»"
RUN_LIMIT=6
CGROUP_DIR=docker/podstavnoj run_suite idle 40 3 'echo старт; sleep 25'
show
case_check "л: спящий набор снят за тишину" "ИСХОД=error да" \
    "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1) $(has "$OUT" 'завис: нет движения')"
echo "── л2. журнал молчит 15 с, cpu.stat хоста растёт, stall_s 6 → passed"
run_suite busy 40 6 'f=$FAKE_STATE/cgroup/system.slice/docker-podstavnoj.scope/cpu.stat; i=0
while [ $i -lt 15 ]; do i=$((i+1)); echo "usage_usec $((1000000 + i * 900000))" > $f.new; mv $f.new $f; sleep 1; done'
show
case_check "л2: молча работающий набор passed" "ИСХОД=passed" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1)"
case_check "л2: процессор опрошен без docker exec" да "$([ -e "$T/busy/cpu-polls" ] && echo нет || echo да)"

# ── в. вечный болтун ───────────────────────────────────────────────────────
# Почему: набор, который пишет вечно, не должен держать выкат вечно — потолок 3 × timeout_s.
echo "── в. пишет вечно, timeout_s 2, stall_s 30 → error «потолок безопасности», не раньше 6 с"
RUN_LIMIT=30
run_suite boltun 2 30 'while :; do echo бла; sleep 1; done'
show
case_check "в: исход error" "ИСХОД=error" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1)"
case_check "в: причина «потолок безопасности»" да "$(has "$OUT" 'потолок безопасности')"
case_check "в: снят на 3 × timeout_s, не раньше" да "$(not_before "$SECS" 6)"

# ── е. потолок сверху ──────────────────────────────────────────────────────
# Почему: timeout_s пишет ветка (файл проверок продукта), и 3 × timeout_s без предела сверху даёт
# болтливому набору держать лок проверок и выкат сколько угодно; предел — ключ харнеса.
echo "── е. пишет вечно, timeout_s 100000, DEPLOY_CHECK_CEILING_MAX_SEC 4 → error «потолок безопасности», не раньше 4 с"
RUN_LIMIT=30; CEIL_MAX=4
run_suite verh 100000 900 'while :; do echo бла; sleep 1; done'
CEIL_MAX=""
show
case_check "е: исход error" "ИСХОД=error" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1)"
case_check "е: причина «потолок безопасности»" да "$(has "$OUT" 'потолок безопасности')"
case_check "е: снят не раньше предела ключа" да "$(not_before "$SECS" 4)"

# ── и. потолок снизу ───────────────────────────────────────────────────────
# Почему: без нижней границы короткий timeout_s при пустом ключе стены опустил бы её с 14400 с
# до 3 × timeout_s, и живой набор, что проходил, стал бы красным после обновления.
echo "── и. живой набор 9 с при timeout_s 1, нижняя граница по умолчанию → passed"
RUN_LIMIT=30; CEIL_MIN=""
run_suite niz 1 20 'for i in 1 2 3 4 5 6 7 8 9; do echo $i; sleep 1; done'
unset CEIL_MIN
show
case_check "и: 3×timeout_s ниже границы — живой набор passed" "ИСХОД=passed" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1)"

# ── к. стена по умолчанию ──────────────────────────────────────────────────
# Почему: стена копии без ключей — прежние 14400 с; длиннее её делает только ключ.
echo "── к. без ключей 14400 при любом timeout_s; с DEPLOY_CHECK_CEILING_MAX_SEC — 3×timeout_s в границах"
ceiling() {  # $1 = timeout_s, $2 = DEPLOY_CHECK_CEILING_MAX_SEC
    DEPLOY_CHECK_CEILING_MAX_SEC=$2 bash -c 'say() { printf "%s\n" "$*"; }; source "$1"
        dchk_limits_ok && dchk_suite_limits "{\"timeout_s\": $2}" 0 && echo "$DCHK_CEILING"' _ "$LIB" "$1" 2>&1
}
case_check "к: без ключей — 14400" "14400 14400" "$(ceiling 60 "") $(ceiling 10800 "")"
case_check "к: верхняя граница 43200 — 3×timeout_s" "14400 32400 43200" "$(ceiling 60 43200) $(ceiling 10800 43200) $(ceiling 100000 43200)"

# ── д. две тихие части подряд ──────────────────────────────────────────────
# Почему: метка движения ставится на каждый exec; тишина шага 1 не копится в шаг 2.
echo "── д. шаг 1: строка и 8 с тишины, шаг 2: 7 с тишины и строка, stall_s 13 → passed"
RUN_LIMIT=30
run_suite dvashaga 20 13 'echo a; sleep 8' 'sleep 7; echo b'
show
case_check "д: два шага с суммарной тишиной > stall_s — passed" "ИСХОД=passed" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1)"

# ── г. разбор поля stall_s ────────────────────────────────────────────────
# Почему: поле, которое разбор теряет, до двери не доедет, и предел молча станет умолчанием.
echo "── г. parse_suite: stall_s доезжает, без поля — нет, 0 — отказ"
parse() {
    python3 -I -c '
import json, sys
sys.path.insert(0, sys.argv[1])
import server_checks as sc
raw = json.loads(sys.argv[2])
try:
    print(sc.parse_suite(raw).get("stall_s", "нет поля"))
except sc.Refusal as exc:
    print("отказ")
' "$(dirname "$PY")" "$1" 2>&1 | tail -1
}
parse_key() {
    python3 -I -c '
import json, sys
sys.path.insert(0, sys.argv[1])
import server_checks as sc
try:
    print(sc.parse_suite(json.loads(sys.argv[3])).get(sys.argv[2], "нет поля"))
except sc.Refusal:
    print("отказ")
' "$(dirname "$PY")" "$1" "$2" 2>&1 | tail -1
}
BASE_RAW='"name": "n", "base": "b", "install": "i", "manifests": [], "steps": [{"cmd": "c"}]'
case_check "г: stall_s 120 доезжает" 120 "$(parse "{$BASE_RAW, \"stall_s\": 120}")"
case_check "г: без stall_s — поля нет, предел у ключа" "нет поля" "$(parse "{$BASE_RAW}")"
case_check "г: stall_s 0 — отказ" отказ "$(parse "{$BASE_RAW, \"stall_s\": 0}")"
case_check "г: stall_s \"5\" — отказ" отказ "$(parse "{$BASE_RAW, \"stall_s\": \"5\"}")"

# ── е. память и ядра контейнера — из данных набора ────────────────────────
# Почему: тяжёлому набору нужна параллель; константа 2g/2 душила его.
echo "── е. memory_g/cpus набора доезжают до docker run, без ключей — 2g/2, плохие — отказ"
RUN_LIMIT=20
EXTRA='{"memory_g": 6, "cpus": 3.5}' run_suite resdata 20 5 'echo ok'
RUNL=$(grep '^run ' "$T/resdata/docker.log" | head -1)
case_check "е: --memory 6g из данных" да "$(has "$RUNL" '--memory 6g ')"
case_check "е: --memory-swap 6g из данных" да "$(has "$RUNL" '--memory-swap 6g ')"
case_check "е: --cpus 3.5 из данных" да "$(has "$RUNL" '--cpus 3.5 ')"
run_suite resdef 20 5 'echo ok'
RUNL=$(grep '^run ' "$T/resdef/docker.log" | head -1)
case_check "е: без ключей --memory 2g" да "$(has "$RUNL" '--memory 2g ')"
case_check "е: без ключей --memory-swap 2g" да "$(has "$RUNL" '--memory-swap 2g ')"
case_check "е: без ключей --cpus 2" да "$(has "$RUNL" '--cpus 2 ')"
case_check "е: parse_suite memory_g 6 доезжает" 6 "$(parse_key memory_g "{$BASE_RAW, \"memory_g\": 6}")"
case_check "е: parse_suite без memory_g — поля нет" "нет поля" "$(parse_key memory_g "{$BASE_RAW}")"
case_check "е: parse_suite cpus 1.5 доезжает" 1.5 "$(parse_key cpus "{$BASE_RAW, \"cpus\": 1.5}")"
case_check "е: parse_suite без cpus — поля нет" "нет поля" "$(parse_key cpus "{$BASE_RAW}")"
case_check "е: memory_g 0 — отказ" отказ "$(parse_key memory_g "{$BASE_RAW, \"memory_g\": 0}")"
case_check "е: memory_g true — отказ" отказ "$(parse_key memory_g "{$BASE_RAW, \"memory_g\": true}")"
case_check "е: memory_g \"9\" — отказ" отказ "$(parse_key memory_g "{$BASE_RAW, \"memory_g\": \"9\"}")"
case_check "е: cpus 0 — отказ" отказ "$(parse_key cpus "{$BASE_RAW, \"cpus\": 0}")"
case_check "е: cpus true — отказ" отказ "$(parse_key cpus "{$BASE_RAW, \"cpus\": true}")"

# ── ж. предел процессов контейнера — из данных набора ─────────────────────
# Почему: потоки ffmpeg/chromium считаются в pids; константа 512 душила параллельные части.
echo "── ж. pids набора доезжает до docker run, без ключа — 512, плохие — отказ"
EXTRA='{"pids": 2048}' run_suite pidsdata 20 5 'echo ok'
RUNL=$(grep '^run ' "$T/pidsdata/docker.log" | head -1)
case_check "ж: --pids-limit 2048 из данных" да "$(has "$RUNL" '--pids-limit 2048 ')"
run_suite pidsdef 20 5 'echo ok'
RUNL=$(grep '^run ' "$T/pidsdef/docker.log" | head -1)
case_check "ж: без ключа --pids-limit 512" да "$(has "$RUNL" '--pids-limit 512 ')"
case_check "ж: parse_suite pids 2048 доезжает" 2048 "$(parse_key pids "{$BASE_RAW, \"pids\": 2048}")"
case_check "ж: parse_suite без pids — поля нет" "нет поля" "$(parse_key pids "{$BASE_RAW}")"
case_check "ж: pids 0 — отказ" отказ "$(parse_key pids "{$BASE_RAW, \"pids\": 0}")"
case_check "ж: pids true — отказ" отказ "$(parse_key pids "{$BASE_RAW, \"pids\": true}")"
case_check "ж: pids \"9\" — отказ" отказ "$(parse_key pids "{$BASE_RAW, \"pids\": \"9\"}")"
case_check "ж: pids 1.5 — отказ" отказ "$(parse_key pids "{$BASE_RAW, \"pids\": 1.5}")"

# ── з. одна таблица пределов: ключ машины под полем набора ────────────────
# Почему: ключи harness.conf и поля набора — две стороны одного предела; умолчание, дописанное
# разбором файла проверок, молча побеждало бы ключ, и копия не могла бы поднять предел.
echo "── з. без полей — ключи STACK_CHECK_*; поле набора старше ключа; стена и тишина — тоже"
KEYS=(STACK_CHECK_MEMORY=5g STACK_CHECK_CPUS=3 STACK_CHECK_PIDS=99)
run_suite keys 20 5 'echo ok'
RUNL=$(grep '^run ' "$T/keys/docker.log" | head -1)
case_check "з: без полей — ключи" "да да да" "$(has "$RUNL" '--memory 5g ') $(has "$RUNL" '--cpus 3 ') $(has "$RUNL" '--pids-limit 99 ')"
EXTRA='{"memory_g": 6, "cpus": 4, "pids": 700}' run_suite keysover 20 5 'echo ok'
RUNL=$(grep '^run ' "$T/keysover/docker.log" | head -1)
case_check "з: поле набора старше ключа" "да да да" "$(has "$RUNL" '--memory 6g ') $(has "$RUNL" '--cpus 4 ') $(has "$RUNL" '--pids-limit 700 ')"
KEYS=(STACK_CHECK_STALL_SEC=3)
run_suite keystall 40 0 'echo старт; sleep 100'
case_check "з: тишина по ключу, поля нет" "ИСХОД=error да" "$(printf '%s\n' "$OUT" | grep '^ИСХОД=' | tail -1) $(has "$OUT" 'завис: нет движения')"
KEYS=(STACK_CHECK_WALL_MAX_SEC=5)
run_suite keywall 100 900 'while :; do echo бла; sleep 1; done'
case_check "з: стена по ключу старше 3×timeout_s" "да да" "$(has "$OUT" 'потолок безопасности') $(not_before "$SECS" 5)"
KEYS=()

echo "DOOR-CHECKS-STALL: случаев $CASES_PATHS, неудач $CASES_FAILED"
[ "$CASES_FAILED" = 0 ]
