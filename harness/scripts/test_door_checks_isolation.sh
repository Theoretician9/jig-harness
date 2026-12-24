#!/usr/bin/env bash
#
# test_door_checks_isolation.sh — проба границы между кодом ветки и хостом двери
# (scripts/lib/door_checks.sh, scripts/lib/server_checks.py).
#
# Зачем. Код ветки исполняется в контейнере, но каталоги записей и копии кода он делит с хостом, а
# пределы, образ и файл проверок пишет сам. Дверь, поверившая ему, удаляет чужие файлы хоста, отдаёт
# ветке всю память машины или показывает в журнале строку чужого файла.
#
# Docker НАСТОЯЩИЙ: монтирование, права и пределы подставной не судит. Образ — alpine:3.20, из сети
# ничего не тянется. Свои образы, контейнеры и файлы — с именем dci<pid>, убираются только они.
#
# Случаи:
#   0  проверка ворот с этой пробой стоит в runner.yaml → здесь (docker есть только тут).
#   1 каталог записей повтора подменён ссылкой на каталог хоста (uid контейнера = uid агента) →
#      приманки целы; плагин ветке не переписать.
#   2  записи — ссылка, FIFO, больше 1 МБ → не читаются, названы, приманка цела; честный флейк рядом собран.
#   3  контейнеры набора и части: no-new-privileges, возможностей ядра нет, suid-файл образа прав не даёт.
#   4  шагу не хватило прав (слова sudo) → error с причиной, даже если код шага 0; обычный красный — failed.
#   5  pids, memory_g, parts выше потолка машины → отказ с именем поля и ключа, docker run не было;
#      потолок задан ключом; без ключа — умолчание; под потолком набор идёт.
#   6  файл проверок — ссылка на файл хоста → отказ, строки файла в выводе нет; ссылка внутри дерева годна.
#   7  журнал набора растёт без конца → набор снят по STACK_CHECK_LOG_MAX_MB.
#   8  на второй сервер уходит копия, в которую местный набор писать не мог.
#   9  запуск контейнера дольше timeout_s набора — не отказ.
#   10 строки «@@exec1 flaky» у шага без parts — просто вывод.
#
#   bash scripts/test_door_checks_isolation.sh        (только фоном; ~2 мин)
#   HARNESS_DOOR_CHECKS_LIB=<копия>, HARNESS_SERVER_CHECKS_PY=<копия> — испытуемые (мутация копии).
#   ISOLATION_BASE=<образ>, ISOLATION_RUNNER_CONF=<копия runner.yaml> — дверь к пропуску и к случаю 0.
# Код: 0 — неудач нет, 1 — есть. Итог: «DOOR-CHECKS-ISOLATION: случаев N, неудач M[, пропущено K: …]».
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
SCPY="${HARNESS_SERVER_CHECKS_PY:-$HERE/lib/server_checks.py}"
# shellcheck disable=SC1091
source "$HERE/lib/selftest_cases.sh"

BASE="${ISOLATION_BASE:-alpine:3.20}"
PNAME="dci$$"
SUID_IMG="$PNAME-suid:proba"
AGENT="$(id -u):$(id -g)"
T=$(mktemp -d -t door-isolation-proba.XXXXXX)

cleanup() {
    local name
    while IFS= read -r name; do
        case "$name" in "$PNAME"-*) docker rm -f "$name" >/dev/null 2>&1 ;; esac
    done < <(docker ps -a --format '{{.Names}}')
    docker rmi -f "$SUID_IMG" >/dev/null 2>&1
    rm -rf "$T"
}
trap cleanup EXIT

# До суда о docker: на второй сервер, где его нет, проверку с этой пробой слать нельзя — границу там никто не судит.
echo "── 0. проверка ворот с этой пробой идёт на машине с docker"
RUNNER_CONF="${ISOLATION_RUNNER_CONF:-$HERE/../harness/config/runner.yaml}"; [ -r "$RUNNER_CONF" ] || RUNNER_CONF="$HERE/../config/runner.yaml"
if [ -r "$RUNNER_CONF" ]; then
    GATE_NAME=$(sed -nE 's/^ *проверка "([^"]+)" bash scripts\/test_door_checks_isolation\.sh$/\1/p' "$HERE/gates.sh")
    case_check "0: имя проверки в gates.sh есть и стоит в runner.yaml → здесь" "да да" "$([ -n "$GATE_NAME" ] && echo да || echo нет) $(python3 -c '
import sys, yaml
print("да" if sys.argv[2] in yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["здесь"] else "нет")' "$RUNNER_CONF" "$GATE_NAME")"
fi
# Нет docker или образа — названный пропуск: из сети проба ничего не тянет, а судить границу нечем.
if ! docker image inspect "$BASE" >/dev/null 2>&1; then
    printf '  пропуск %s: нет docker или образа '"$BASE"'\n' 1 2 3 4 5 6 7 8 9 10
    echo "DOOR-CHECKS-ISOLATION: случаев $CASES_PATHS, неудач $CASES_FAILED, пропущено 10: нет docker или образа $BASE"
    [ "$CASES_FAILED" = 0 ]; exit
fi

# docker под именем двери: вызовы — в журнал; флаг slow.run тянет запуск контейнера.
mkdir -p "$T/bin"
REAL_DOCKER=$(command -v docker)
cat > "$T/bin/docker" <<SH
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "\$CASE_DIR/docker.log"
[ "\$1" != run ] || [ ! -e "\$CASE_DIR/slow.run" ] || sleep 6
exec "$REAL_DOCKER" "\$@"
SH
# Клиент второго сервера: помнит список файлов копии, шаги «зелёные».
cat > "$T/bin/client" <<'SH'
#!/usr/bin/env bash
case "$1" in
    status) echo '{"mem_available_kb": 20480000}' ;;
    work-put) (cd "$2" && find . -type f | sort) > "$CASE_DIR/uploaded"; echo w-1 ;;
    suite) echo j-1 ;;
    job) if [ "${3:-}" = --follow ]; then printf '@@exec1 install rc=0 s=0.1\n@@exec1 step 1 rc=0 s=0.1\n'
         else echo '{"state": "done"}'; fi ;;
esac
SH
chmod +x "$T/bin/docker" "$T/bin/client"
printf 'MemTotal:       16384000 kB\nMemAvailable:   12288000 kB\n' > "$T/meminfo"
printf '0.10 0.10 0.10 1/100 1\n' > "$T/loadavg"

DRIVER='say() { printf "%s\n" "$*"; }
source "$1" || exit 127
door_checks_run "$2" vetka
say "КОД=$?"'

step() { jq -cn --arg c "$1" --argjson x "${2:-{\}}" '{cmd: $c} + $x'; }
suite() {  # $1 = имя, $2 = JSON шагов, $3 = поля набора
    jq -cn --arg n "$1" --arg b "$BASE" --argjson st "$2" --argjson x "${3:-{\}}" \
        '{name: $n, base: $b, install: "true", manifests: [], timeout_s: 60, steps: $st} + $x'
}

new_case() {  # $1 = имя, $2.. = JSON наборов: репозиторий ветки, каталог приманок, пустые ключи
    C="$T/$1"; shift
    KEYS=()
    mkdir -p "$C/repo" "$C/log" "$C/bait"
    # Приманка — годная запись повтора: прочитанная по ссылке, она показалась бы флейком.
    echo '{"recovered": true, "tests": [{"name": "t.py::chuzhoj", "passed": true, "seconds": 1}]}' > "$C/bait/settings.json"
    echo 'чужое' > "$C/bait/keep.txt"
    : > "$C/docker.log"
    printf '%s\n' "$@" | jq -cs '{suites: .}' > "$C/repo/checks.yaml"
    git -C "$C/repo" init -q -b main
}
run_case() {  # коммит дерева и прогон двери; вывод OUT
    local sha
    git -C "$C/repo" add -A
    git -C "$C/repo" -c user.name=p -c user.email=p@p commit -qm ветка
    sha=$(git -C "$C/repo" rev-parse HEAD)
    OUT=$(env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" HOME="$C" LC_ALL=C.UTF-8 TMPDIR="$C" CASE_DIR="$C" \
        PROJECT_NAME="$PNAME" PRODUCT_REPO="$C/repo" LOG_DIR="$C/log" HARNESS_LOG_DIR="$C/log" HARNESS_TASK=- \
        HARNESS_SERVER_CHECKS_PY="$SCPY" STACK_CHECKS_FILE=checks.yaml STACK_CHECK_MIN_FREE_MB=64 \
        STACK_CHECK_UID="$AGENT" DEPLOY_CHECK_WORK_ROOT="$C/work" DEPLOY_CHECK_STALL_POLL_SEC=2 \
        DEPLOY_CHECK_MEMINFO="$T/meminfo" DEPLOY_CHECK_LOADAVG="$T/loadavg" ${KEYS[@]+"${KEYS[@]}"} \
        timeout -k 10 900 bash -c "$DRIVER" proba "$LIB" "$sha" 2>&1 < /dev/null)
    printf '%s\n' "$OUT" | tail -4 | cut -c1-300 | sed 's/^/      | /'
}
has() { grep -qF -- "$1" <<<"$OUT" && echo да || echo нет; }
note() { jq -r "select(.event == \"deploy.checks\") | .data | $1" "$C/log/deploy-checks.jsonl" 2>/dev/null | tail -1; }
suite_log() { cat "$C"/log/door-checks/*-"$1".log 2>/dev/null; }
bait() { (cd "$C/bait" && printf '%s ' *); }
runs() { grep -c '^run ' "$C/docker.log" || true; }

FLAKE='{"recovered": true, "tests": [{"name": "t.py::test_a", "passed": true, "seconds": 1.5}]}'

echo "── 1. каталог записей подменён ссылкой на каталог хоста"
# Каталог приманок виден из контейнера только именем в ссылке: разыменовать её может лишь хост.
new_case swap ""
printf '%s\n' "$(suite swap "[$(step "rm -rf /dchk/rec; ln -s $C/bait /dchk/rec; echo x >> /dchk/door_checks_retry.py && echo ПЕРЕПИСАН; true")]" '{"retry_failed": 1}')" \
    | jq -cs '{suites: .}' > "$C/repo/checks.yaml"
run_case
case_check "1: приманки целы" "keep.txt settings.json " "$(bait)"
case_check "1: шаг исполнялся" "success 1" "$(note '"\(.tests) \(.suites[0].passed)"')"
case_check "1: плагин из контейнера не переписать" 0 "$(suite_log swap | grep -c '^ПЕРЕПИСАН')"

echo "── 2. записи: ссылка, FIFO, больше 1 МБ; рядом — честный флейк"
new_case records ""
printf '%s\n' "$(suite records "[$(step "cd \$DCHK_RETRY_DIR && ln -s $C/bait/settings.json link.json && mkfifo pipe.json && head -c 2000000 /dev/zero | tr '\\\\0' ' ' > big.json && echo '$FLAKE' >> big.json && echo '$FLAKE' > ok.json")]" '{"retry_failed": 1}')" \
    | jq -cs '{suites: .}' > "$C/repo/checks.yaml"
run_case
case_check "2: приманки целы" "keep.txt settings.json " "$(bait)"
case_check "2: дверь кончилась сама, зелёная" да "$(has 'КОД=0')"
case_check "2: честный флейк собран один раз" '[{"step":1,"tests":[{"name":"t.py::test_a","seconds":1.5}]}]' "$(note '.suites[0].flaky | tojson')"
case_check "2: непринятые названы" "да да да" "$(has link.json) $(has pipe.json) $(has big.json)"

echo "── 3. права контейнеров набора и части"
"$REAL_DOCKER" run --name "$PNAME-suid" --network none "$BASE" sh -c \
    'mkdir /s && cp /usr/bin/iconv /s/iconv && chmod 4755 /s/iconv && echo TOLKO-ROOT > /s/secret && chmod 600 /s/secret' >/dev/null
"$REAL_DOCKER" commit "$PNAME-suid" "$SUID_IMG" >/dev/null
LOOK='grep -E "^(NoNewPrivs|CapBnd)" /proc/self/status; /s/iconv -f UTF-8 -t UTF-8 /s/secret; true'
case_check "3: suid-файл образа без защиты даёт права root (проба не пуста)" TOLKO-ROOT \
    "$("$REAL_DOCKER" run --rm --name "$PNAME-kontrol" --network none --user 2345:2345 "$SUID_IMG" /s/iconv -f UTF-8 -t UTF-8 /s/secret 2>&1)"
new_case rights "$(suite rights "[$(step "$LOOK"), $(step "$LOOK" '{"parts": {"collect": "echo f1", "chunk": 1, "max_parallel": 1, "memory": "64m", "solo": "true"}}')]" "{\"base\": \"$SUID_IMG\"}")"
KEYS=(STACK_CHECK_UID=2345:2345)
run_case
case_check "3: набор и часть прошли" "success 2" "$(note '"\(.tests) \(.suites[0].passed)"')"
case_check "3: no-new-privileges у шага и у части" 2 "$(suite_log rights | grep -cE '^NoNewPrivs:[[:space:]]+1$')"
case_check "3: возможностей ядра нет у шага и у части" 2 "$(suite_log rights | grep -cE '^CapBnd:[[:space:]]+0+$')"
case_check "3: файл root не прочитан" 0 "$(suite_log rights | grep -c TOLKO-ROOT)"

echo "── 4. шагу не хватило прав"
SUDO='echo "sudo: The \"no new privileges\" flag is set, which prevents sudo from running as root." >&2'
new_case denied "$(suite denied "[$(step "$SUDO; true")]")"
run_case
case_check "4: код шага 0 — не зелёное" "error да" "$(note .tests) $(has 'не хватило прав')"
new_case denied_install "$(suite denied "[$(step true)]" "$(jq -cn --arg i "$SUDO; exit 1" '{install: $i}')")"
run_case
case_check "4: установка — error с той же причиной" "error да" "$(note .tests) $(has 'не хватило прав')"
new_case busybox_su "$(suite su "[$(step 'su root -c id; true')]")"
run_case
case_check "4: su busybox без suid-бита — прежний итог: запрет тут ни при чём" "success 1" "$(note .tests) $(suite_log su | grep -c 'must be suid')"
new_case plain_red "$(suite red "[$(step 'echo "assert: no new privileges"; echo "Operation not permitted"; exit 1')]")"
run_case
case_check "4: красный тест с похожими словами остаётся failure, с подсказкой" "failure да" "$(note .tests) $(has 'Operation not permitted')"

echo "── 5. пределы из файла ветки и потолок машины"
PARTS='{"collect": "echo f1", "chunk": 1, "max_parallel": 4, "memory": "3g", "solo": "true"}'
limit_case() {  # $1 = имя, $2 = поля набора, $3 = поля шага, $4.. = ключи
    local fields=$2 step_fields=$3
    new_case "$1" "$(suite lim "[$(step 'cat /sys/fs/cgroup/pids.max /sys/fs/cgroup/memory.max' "$step_fields")]" "$fields")"
    shift 3
    KEYS=("$@")
    run_case
}
limit_case pids_over '{"pids": 1000000}' '{}'
case_check "5: pids выше умолчания → отказ, имена поля и ключа, docker run не было" "error да да 0" "$(note .tests) $(has 'pids 1000000') $(has STACK_CHECK_PIDS_MAX) $(runs)"
limit_case mem_over '{"memory_g": 900}' '{}'
case_check "5: memory_g выше половины памяти машины → отказ" "error да да 0" "$(note .tests) $(has 'memory_g 900') $(has STACK_CHECK_MEMORY_MAX) $(runs)"
limit_case parts_over '{}' "{\"parts\": $PARTS}"
case_check "5: parts: memory × max_parallel выше потолка → отказ" "error да 0" "$(note .tests) $(has 'memory × max_parallel') $(runs)"
limit_case parts_pids '{"pids": 2000}' "{\"parts\": ${PARTS/3g/64m}}"
case_check "5: parts: pids × max_parallel выше потолка → отказ" "error да 0" "$(note .tests) $(has 'pids × max_parallel') $(runs)"
limit_case key_low '{"pids": 600}' '{}' STACK_CHECK_PIDS_MAX=599
case_check "5: потолок ключом ниже поля → отказ" "error 0" "$(note .tests) $(runs)"
limit_case key_high '{"pids": 5000, "memory_g": 9}' '{}' STACK_CHECK_PIDS_MAX=5000 STACK_CHECK_MEMORY_MAX=9g
case_check "5: потолок ключом поднят → поля дошли до контейнера" "success 5000 9663676416" "$(note .tests) $(suite_log lim | grep -E '^[0-9]+$' | paste -sd' ')"
limit_case defaults '{"pids": 4096, "memory_g": 7}' '{}'
case_check "5: под умолчанием набор идёт" success "$(note .tests)"
limit_case key_owner '{}' '{}' STACK_CHECK_PIDS=6000 STACK_CHECK_MEMORY=10g
case_check "5: ключ машины без полей набора потолком не судится" "success 6000" "$(note .tests) $(suite_log lim | grep -m1 -E '^[0-9]+$')"

echo "── 6. файл проверок — ссылка"
new_case link_out "$(suite any "[$(step true)]")"
echo 'stroka: LEAK-MARK-123: x' > "$C/secret.txt"
rm "$C/repo/checks.yaml"; ln -s "$C/secret.txt" "$C/repo/checks.yaml"
run_case
case_check "6: ссылка наружу → отказ без строки чужого файла" "да нет 0" "$(has 'КОД=1') $(has LEAK-MARK) $(runs)"
new_case link_in "$(suite any "[$(step true)]")"
mkdir "$C/repo/deploy"; mv "$C/repo/checks.yaml" "$C/repo/deploy/real.yaml"; ln -s deploy/real.yaml "$C/repo/checks.yaml"
run_case
case_check "6: ссылка внутри дерева годна" success "$(note .tests)"

echo "── 7. журнал без конца"
new_case flood "$(suite flood "[$(step 'yes пустая-строка-журнала | head -c 50000000; sleep 30')]" '{"stall_s": 60}')"
KEYS=(STACK_CHECK_LOG_MAX_MB=5)
run_case
case_check "7: снят с именем ключа" "error да" "$(note .tests) $(has STACK_CHECK_LOG_MAX_MB)"

echo "── 8. копия для второго сервера"
new_case upload "$(suite local "[$(step 'echo x > /w/podlozheno && echo ЗАПИСАЛ')]")" "$(suite remote "[$(step true)]")"
KEYS=(STACK_REMOTE_API_SUITES=remote "STACK_REMOTE_API_CLIENT=$T/bin/client")
run_case
case_check "8: местный набор в свою копию писал (проба не пуста)" 1 "$(suite_log local | grep -c ЗАПИСАЛ)"
case_check "8: ушло дерево коммита и только оно" "success ./checks.yaml" "$(note .tests) $(paste -sd' ' "$C/uploaded" 2>/dev/null)"

echo "── 9. долгий запуск контейнера"
new_case slow "$(suite slow "[$(step true)]" '{"timeout_s": 3}')"
touch "$C/slow.run"
run_case
case_check "9: запуск 6 с при timeout_s 3 → success" success "$(note .tests)"

echo "── 10. маркеры частей у шага без parts"
new_case marks "$(suite marks "[$(step 'echo "@@exec1 flaky t"; echo "@@exec1 part 1.1/1 rc=0 s=1.0 peak_mb=9 limit_mb=10 oom=0"')]")"
KEYS=(DEPLOY_CHECK_MEMO=0)
run_case; run_case; run_case
case_check "10: третий запуск зелёный, ни флейков, ни частей в записке" "success [] null" "$(note '"\(.tests) \(.suites[0].flaky | tojson) \(.suites[0].parts)"')"

echo "DOOR-CHECKS-ISOLATION: случаев $CASES_PATHS, неудач $CASES_FAILED"
[ "$CASES_FAILED" = 0 ]
