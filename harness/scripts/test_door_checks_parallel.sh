#!/usr/bin/env bash
#
# test_door_checks_parallel.sh — проба наборов двери разом и кэша по набору
# (scripts/lib/door_checks.sh, С10 часть E, находки CF #7 и #8).
#
# Зачем. Наборы шли строго по одному, а записка success кэшировала только прогон
# целиком: упал пятый набор из шести — повтор того же sha гнал все шесть, и стена
# двери копии складывалась из суммы наборов. Параллель с общей глобалью контейнера
# оставила бы при обрыве двери контейнеры и стенды; память без установки набора или
# образа выдала бы чужое «зелено» за своё. Память у двери одна — по шагам (dchk_memo_*,
# судит test_door_checks_memo.sh); здесь — что её видит прогон целиком.
#
# Docker подставной С ПАМЯТЬЮ имён (контейнеры и сети в файле состояния): exec шага
# исполняет его команду на хосте (`sh -c`), поэтому время и код наборов настоящие;
# cgroup, сеть и пределы судит test_door_checks.sh на настоящем docker. Проба судит
# порядок, имена, время и уборку — то, что подставной честно помнит.
#
# Случаи:
#   E1  два набора со стендом по 12 с при STACK_CHECK_PARALLEL=2 → оба passed, сети стендов
#       разные; контроль — тот же прогон по одному: стена параллели короче на ≥ 8 с
#       (порог относительный: под нагрузкой хоста постоянные затраты прогона — десятки секунд).
#       Память контейнеров наборов — из ключа STACK_CHECK_MEMORY, без ключа 2g.
#   E2  три набора, третий красный → второй прогон того же sha: первые два из памяти,
#       docker run их нет, третий гонится, success.
#   E2б тот же sha, в другом файле проверок (STACK_CHECKS_FILE) другая установка → наборы
#       гонятся заново; другой лишь комментарий → из памяти: проверка та же.
#   E2в набор на артефакте: образ другой → гонится заново.
#   E4  TERM группе двери при двух идущих наборах → контейнеров и сетей прогона нет.
#
# Двери: HARNESS_DOOR_CHECKS_LIB — путь к библиотеке (мутированная копия).
#   bash scripts/test_door_checks_parallel.sh        (только фоном)
# Итог: «DOOR-CHECKS-PARALLEL: случаев N, неудач M»; код 0 — неудач нет.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
T=$(mktemp -d -t door-checks-parallel.XXXXXX)
PNAME="dcp$$"
P="$PNAME-check-"
cases=0
fails=0

cleanup() {
    pkill -f "door-par-step-$PNAME" 2>/dev/null
    rm -rf "$T"
}
trap cleanup EXIT

itog() {  # $1=ждём $2=вышло $3=имя
    cases=$((cases + 1))
    if [ "$1" = "$2" ]; then printf '  ок    %s\n' "$3"
    else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$3" "$1" "$2"; fails=$((fails + 1)); fi
}
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }

mkdir -p "$T/bin"
cat > "$T/bin/sudo" <<'SH'
#!/usr/bin/env bash
exit 1
SH
# Подставной docker: «c <имя>» и «n <имя>» в $DOCKER_STATE; образ артефакта — id из
# $DOCKER_IMAGE_ID. Шаг набора (`… sh -c <команда>`) исполняется на хосте; прочие exec
# (pg_isready, чтение cgroup) — успех без вывода.
cat > "$T/bin/docker" <<'SH'
#!/usr/bin/env bash
state="$DOCKER_STATE"
touch "$state"
printf '%s\n' "$*" >> "$DOCKER_JOURNAL"
add() { printf '%s %s\n' "$1" "$2" >> "$state"; }
del() { awk -v k="$1" -v n="$2" '!($1 == k && $2 == n)' "$state" > "$state.$$"; mv "$state.$$" "$state"; }
list() { awk -v k="$1" '$1 == k { print $2 }' "$state"; }
case "$1" in
    ps) list c ;;
    run)
        prev=""
        for a in "$@"; do [ "$prev" = --name ] && add c "$a"; prev=$a; done
        echo kontejner ;;
    rm) shift; for a in "$@"; do [ "${a#-}" != "$a" ] || del c "$a"; done ;;
    network)
        case "$2" in
            ls) list n ;;
            create) add n "${*: -1}" ;;
            rm) del n "$3" ;;
        esac ;;
    image) [ "$2" = inspect ] && cat "$DOCKER_IMAGE_ID" ;;
    exec)
        case "$*" in
            *" sh -c "*) exec -a "door-par-step-$DOCKER_TAG" sh -c "${*: -1}" ;;
        esac ;;
esac
exit 0
SH
chmod +x "$T/bin/docker" "$T/bin/sudo"

GIT_ID=(-c user.email=proba@stend -c user.name=proba)

new_stand() {  # $1 — имя случая: свой продукт, журналы, состояние docker
    S="$T/$1"
    mkdir -p "$S/work" "$S/zhurnal" "$S/kopii" "$S/logi"
    git -C "$S/work" init -q -b main
    printf 'MemTotal: 65536000 kB\nMemFree: 1000 kB\nMemAvailable: %s kB\n' $((20000 * 1024)) > "$S/meminfo"
    printf '0.10 0.10 0.10 1/100 1\n' > "$S/loadavg"
    printf 'sha256:obraz-1\n' > "$S/image.id"
    KEYS=()
}

# suite <имя> <stand> <timeout_s> <cmd> [image]: набор файла проверок.
suite() {
    printf "  - name: %s\n    base: alpine:3.20\n    install: 'true'\n    manifests: []\n" "$1"
    printf "    stand: %s\n    timeout_s: %s\n    steps:\n      - cmd: '%s'\n" "$2" "$3" "$4"
    [ -z "${5:-}" ] || printf '    image: %s\n' "$5"
}

commit_checks() {  # $1 — тело suites; other.yaml — с другой установкой, comment.yaml — с комментарием
    mkdir -p "$S/work/deploy"
    printf 'suites:\n%s\n' "$1" > "$S/work/deploy/server-checks.yaml"
    printf 'suites:\n%s\n' "${1//install: \'true\'/install: \'true; true\'}" > "$S/work/deploy/other.yaml"
    printf '# другой файл проверок\nsuites:\n%s\n' "$1" > "$S/work/deploy/comment.yaml"
    git -C "$S/work" add -A
    git "${GIT_ID[@]}" -C "$S/work" commit -qm "проверки"
    SHA=$(git -C "$S/work" rev-parse HEAD)
}

DRIVER='say() { printf "%s\n" "$*"; }
source "$1" || exit 127
shift
"$@"'

# lib_env <RID>: окружение прогона библиотеки в стенде $S (под env -i — живая установка
# не видна).
lib_env() {
    ENV=(env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" HOME="$S" LC_ALL=C.UTF-8
         HARNESS_LOG_DIR="$S/zhurnal" HARNESS_TASK=- PROJECT_NAME="$PNAME" LOG_DIR="$S/zhurnal"
         PRODUCT_REPO="$S/work" STACK_CHECKS_FILE="deploy/server-checks.yaml"
         STACK_CHECK_MIN_FREE_MB=4096 STACK_CHECK_UID="$(id -u):$(id -g)"
         STACK_STAND_IMAGES="pg=pg:stend redis=redis:stend"
         DEPLOY_CHECK_RUN_ID="$1" DEPLOY_CHECK_WORK_ROOT="$S/kopii" DEPLOY_CHECK_LOG_ROOT="$S/logi"
         DEPLOY_CHECK_MEMINFO="$S/meminfo" DEPLOY_CHECK_LOADAVG="$S/loadavg"
         DOCKER_STATE="$S/state" DOCKER_JOURNAL="$S/docker-$1.log" DOCKER_IMAGE_ID="$S/image.id"
         DOCKER_TAG="$PNAME" ${KEYS[@]+"${KEYS[@]}"})
}

run_lib() {  # $1 — RID, дальше функция и доводы; вывод OUT, код RC, секунды SECS
    local t0=$SECONDS rid=$1
    shift
    lib_env "$rid"
    OUT=$("${ENV[@]}" timeout 120 bash -c "$DRIVER" proba "$LIB" "$@" 2>&1)
    RC=$?
    SECS=$((SECONDS - t0))
}

note() { tail -n 1 "$S/zhurnal/deploy-checks.jsonl" 2>/dev/null | jq -r "$1" 2>/dev/null; }
# memory_of <RID> <предел>: сколько запусков наборов получили этот предел памяти и своп, равный ему.
memory_of() { grep -E -- "^run (.* )?--name $P$1-" "$S/docker-$1.log" 2>/dev/null | grep -cF -- "--memory $2 --memory-swap $2 "; }
runs_of() { grep -cE -- "^run (.* )?--name $P$1-$2( |\$)" "$S/docker-$1.log" 2>/dev/null; }
show() { printf '    → код %s, %s с\n' "$RC" "$SECS"; printf '%s\n' "$OUT" | tail -5 | sed 's/^/      | /'; }

echo "── E1. два набора со стендом по 12 с, STACK_CHECK_PARALLEL=2 → оба passed, сети стендов разные"
new_stand e1
commit_checks "$(suite one pg-redis 60 'sleep 12')
$(suite two pg-redis 60 'sleep 12')"
KEYS=(STACK_CHECK_PARALLEL=2 STACK_CHECK_MEMORY=300m)
run_lib e1 door_checks_run "$SHA" x; show
NETS=$(grep -E '^network create ' "$S/docker-e1.log" | awk '{print $NF}' | sort -u | wc -l)
itog "0 success passed passed" "$RC $(note .data.tests) $(note '.data.suites[0].result') $(note '.data.suites[1].result')" "E1 код 0, success, оба passed"
PAR_SECS=$SECS
itog "2" "$NETS" "E1 сетей стендов создано разных"
itog "2" "$(memory_of e1 300m)" "E1 ключ STACK_CHECK_MEMORY=300m доехал до docker run обоих наборов"
itog "one two" "$(note '[.data.suites[].name] | join(" ")')" "E1 записка в порядке файла"
echo "── E1 контроль: PARALLEL пуст — наборы по одному, стена длиннее параллели на ≥ 8 с"
# Дерево то же — без ключа оба набора взяла бы память шагов.
KEYS=(DEPLOY_CHECK_MEMO=0)
git "${GIT_ID[@]}" -C "$S/work" commit -q --allow-empty -m "контроль"
SHA=$(git -C "$S/work" rev-parse HEAD)
run_lib e1b door_checks_run "$SHA" x; show
itog "2" "$(memory_of e1b 2g)" "E1 без ключа — предел 2g у обоих наборов"
itog "да" "$([ $((SECS - PAR_SECS)) -ge 8 ] && echo да || echo нет)" "E1 параллель короче последовательного на ≥ 8 с (вышло $PAR_SECS против $SECS)"

# Группы ниже независимы: у каждой свой продукт, журналы и состояние docker. Идут разом, иначе на
# нагруженном хосте проба почти выбирает предел приёмки; E1 меряет время и потому идёт до них один.
group() {  # $1 — функция группы: вывод и счёт — в файлы, их сводит gather
    ( cases=0; fails=0; "$1"; echo "$cases $fails" > "$T/$1.count" ) > "$T/$1.out" 2>&1 &
}
gather() {  # группы по порядку; группа без счёта оборвалась — это неудача
    local name n bad
    wait
    for name in "$@"; do
        cat "$T/$name.out"
        if read -r n bad 2>/dev/null < "$T/$name.count"; then
            cases=$((cases + n)); fails=$((fails + bad))
        else
            itog "дошла до конца" "оборвалась" "группа $name"
        fi
    done
}

group_memory() {
    echo "── E2. третий набор красный → повтор того же sha: первые два из памяти, третий гонится"
    new_stand e2
    commit_checks "$(suite a none 60 'true')
$(suite b none 60 'true')
$(suite c none 60 "test -f $T/e2/flag")"
    run_lib e2a door_checks_run "$SHA" x; show
    itog "failure" "$(note .data.tests)" "E2 первый прогон: failure"
    touch "$S/flag"
    run_lib e2b door_checks_run "$SHA" x; show
    itog "0 success" "$RC $(note .data.tests)" "E2 повтор: код 0, success"
    itog "да да нет" "$(note '[.data.suites | sort_by(.name)[] | if (.remembered | length) > 0 then "да" else "нет" end] | join(" ")')" "E2 повтор: a, b из памяти, c — нет"
    itog "0 0 1" "$(runs_of e2b a) $(runs_of e2b b) $(runs_of e2b c)" "E2 повтор: docker run только у c"
    itog "да" "$(has "$OUT" "набор a: из кэша")" "E2 повтор: слова о кэше"

    echo "── E2б. тот же sha: другая установка в файле проверок → заново; другой комментарий → из памяти"
    KEYS=(STACK_CHECKS_FILE=deploy/other.yaml)
    run_lib e2c door_checks_run "$SHA" x; show
    itog "1 1 нет" "$(runs_of e2c a) $(runs_of e2c b) $(note '[.data.suites[] | select((.remembered | length) > 0)] | length | if . == 0 then "нет" else "да" end')" "E2б: другая установка — a и b гонятся, памяти нет"
    KEYS=(STACK_CHECKS_FILE=deploy/comment.yaml)
    run_lib e2d door_checks_run "$SHA" x; show
    itog "0 0 success" "$(runs_of e2d a) $(runs_of e2d b) $(note .data.tests)" "E2б: другой комментарий — a и b из памяти, success"
}

group_image() {
    echo "── E2в. набор на артефакте: образ другой → гонится заново"
    new_stand e2v
    commit_checks "$(suite art none 60 'true' артефакт)"
    run_lib e2va door_checks_run "$SHA" x proba:abc; show
    printf 'sha256:obraz-2\n' > "$S/image.id"
    run_lib e2vb door_checks_run "$SHA" x proba:abc; show
    itog "1" "$(runs_of e2vb art)" "E2в: образ другой — гонится"
    run_lib e2vc door_checks_run "$SHA" x proba:abc; show
    itog "0" "$(runs_of e2vc art)" "E2в: тот же образ — из памяти"
}

group_term() {
    echo "── E4. TERM группе двери при двух идущих наборах → контейнеров и сетей прогона нет"
    new_stand e4
    commit_checks "$(suite p pg-redis 120 'sleep 40')
$(suite q pg-redis 120 'sleep 40')"
    KEYS=(STACK_CHECK_PARALLEL=2)
    lib_env e4
    setsid "${ENV[@]}" bash -c "$DRIVER" proba "$LIB" door_checks_run "$SHA" x > "$S/out" 2>&1 < /dev/null &
    DOOR=$!
    local started=$SECONDS
    own() { grep -cE "^$1 $P""e4-" "$S/state" 2>/dev/null; }
    for _ in $(seq 1 60); do [ "$(cat "$S/docker-e4.log" 2>/dev/null | grep -c "^exec .* sh -c sleep 40")" -ge 2 ] && break; sleep 0.5; done
    echo "    оба набора пошли через $((SECONDS - started)) с"
    BEFORE="$(own c) $(own n)"
    kill -TERM -- "-$DOOR" 2>/dev/null
    for _ in $(seq 1 120); do pgrep -g "$DOOR" >/dev/null || break; sleep 0.5; done
    itog "6 2" "$BEFORE" "E4 до TERM: два набора и два стенда (контейнеров 6, сетей 2)"
    itog "0 0" "$(own c) $(own n)" "E4 после TERM: контейнеров и сетей прогона нет"
}

group group_memory
group group_image
group group_term
gather group_memory group_image group_term

echo "DOOR-CHECKS-PARALLEL: случаев $cases, неудач $fails"
[ "$fails" = 0 ]
