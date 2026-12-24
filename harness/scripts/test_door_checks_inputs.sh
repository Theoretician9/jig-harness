#!/usr/bin/env bash
#
# test_door_checks_inputs.sh — проба кэша наборов по их входам и порядка наборов
# по длительности (scripts/lib/door_checks.sh: dchk_run, dchk_suite_key;
# scripts/lib/server_checks.py: по-длительности).
#
# Зачем. Правка соседней службы меняет дерево коммита, и тяжёлый набор, зелёный на прошлом
# коммите, гонялся бы заново часами; короткий красный за тяжёлым узнаётся после всех его часов.
#
# Контракт, который проба ждёт от библиотеки:
#   ключ памяти набора — его входы: поле paths набора (и manifests) в коммите,
#     плюс id образа (не имя); без paths — всё дерево коммита;
#   зелёный шаг с тем же ключом не исполняется, в выводе «из кэша <ключ>»;
#   красный не помнится;
#   наборы идут по возрастанию длительности из истории deploy-checks.jsonl
#     (полные прогоны, без шагов из памяти); первый красный останавливает прогон.
#
# docker ПОДСТАВНОЙ (подход test_door_checks_memo.sh): `exec` исполняет команду
# шага здесь же в каталоге состояния случая, шаг пишет имя набора в calls;
# `image inspect` отдаёт id из файла image-id случая.
#
#   bash scripts/test_door_checks_inputs.sh        (фоном; ~20 с)
#   HARNESS_DOOR_CHECKS_LIB=<копия>, HARNESS_SERVER_CHECKS_PY=<копия> — мутации копий.
# Код: 0 — неудач нет, 1 — есть. Итог: «DOOR-CHECKS-INPUTS: случаев N, неудач M».
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
LIB="${HARNESS_DOOR_CHECKS_LIB:-$HERE/lib/door_checks.sh}"
SCPY="${HARNESS_SERVER_CHECKS_PY:-$HERE/lib/server_checks.py}"
source "$HERE/lib/selftest_cases.sh"

T=$(mktemp -d -t door-inputs-proba.XXXXXX)
trap 'rm -rf "$T"' EXIT

mkdir -p "$T/bin"
cat > "$T/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_STATE/docker.log"
case "$1" in
    exec)
        shift
        while [ $# -gt 0 ]; do case "$1" in -w|-e) shift 2 ;; *) break ;; esac; done
        cd "$FAKE_STATE" && exec sh -c "${*: -1}"
        ;;
    image) [ "$2" = inspect ] && echo "sha256:$(cat "$FAKE_STATE/image-id")" ;;
    run) echo "подставной-контейнер" ;;
esac
exit 0
SH
chmod +x "$T/bin/docker"
printf 'MemTotal:       65536000 kB\nMemAvailable:   20480000 kB\n' > "$T/meminfo"

GIT_ID=(-c user.email=proba@stend -c user.name=proba)

# Набор: имя, пути-входы; шаг пишет имя в calls и красный при флаге <имя>-red.
suite_yaml() {  # $1 имя, $2 путь-вход
    cat <<YAML
  - name: $1
    base: proba:base
    install: "true"
    manifests: []
    paths: [$2]
    steps:
      - cmd: echo $1 >> calls; if [ -f $1-red ]; then echo красный; exit 1; fi
    timeout_s: 60
YAML
}

new_repo() {  # $1 каталог
    mkdir -p "$1/deploy" "$1/services/heavy" "$1/services/fast"
    { echo "suites:"; suite_yaml heavy services/heavy; suite_yaml fast services/fast; } > "$1/deploy/checks.yaml"
    echo v1 > "$1/services/heavy/a.txt"
    echo c1 > "$1/services/fast/settings.json"
    git -C "$1" init -q -b main
    git -C "$1" add -A
    git "${GIT_ID[@]}" -C "$1" commit -qm начало
}

edit() {  # $1 репо, $2 файл, $3 текст: коммит правки
    echo "$3" > "$1/$2"
    git -C "$1" add -A
    git "${GIT_ID[@]}" -C "$1" commit -qm "правка $2"
}

RUN_N=0
# run_case <каталог состояния> <репо>: dchk_run на HEAD репо. CALLS — исполненные
# наборы по порядку, OUT — вывод.
run_case() {
    local st=$1 repo=$2 sha
    RUN_N=$((RUN_N + 1))
    mkdir -p "$st/log"
    [ -f "$st/image-id" ] || echo id1 > "$st/image-id"
    : > "$st/calls"
    sha=$(git -C "$repo" rev-parse HEAD)
    env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 HOME="$st" \
        FAKE_STATE="$st" PROJECT_NAME=proba PRODUCT_REPO="$repo" LOG_DIR="$st/log" HARNESS_LOG_DIR="$st/log" \
        STACK_CHECKS_FILE=deploy/checks.yaml STACK_CHECK_MIN_FREE_MB=1024 STACK_CHECK_UID=1:1 \
        DEPLOY_CHECK_MEMINFO="$T/meminfo" DEPLOY_CHECK_RUN_ID="r$RUN_N" DEPLOY_CHECK_STALL_POLL_SEC=1 \
        DEPLOY_CHECK_WORK_ROOT="$st/work" DEPLOY_CHECK_LOG_ROOT="$st/log/door-checks" \
        HARNESS_SERVER_CHECKS_PY="$SCPY" HARNESS_TASK=- STACK_CHECK_FAST_FIRST="${FAST_FIRST-1}" \
        timeout -k 2 900 bash -c 'say() { printf "%s\n" "$*"; }
            source "$1" || { say "ПРОБА: библиотека не подключилась"; exit 127; }
            door_checks_run "$2" main' proba "$LIB" "$sha" > "$st/out" 2>&1
    OUT=$(cat "$st/out")
    CALLS=$(tr '\n' ' ' < "$st/calls" | sed 's/ $//')
    printf '    [прогон %s] исполнены наборы: «%s»\n' "$RUN_N" "$CALLS"
}
ran() { case " $CALLS " in *" $1 "*) echo да ;; *) echo нет ;; esac; }
has() { grep -qF -- "$1" <<<"$OUT" && echo да || echo нет; }

echo "--- кэш наборов по входам и порядок по длительности ($LIB)"

# ── а. правка вне входов набора ────────────────────────────────────────────
# Почему: код набора не менялся, его зелёное доказано.
echo "── а. оба зелёны; правка fast → heavy (входы services/heavy) из кэша"
R="$T/repo-a"; S="$T/st-a"; new_repo "$R"
run_case "$S" "$R"
case_check "а: первый прогон исполнил heavy" да "$(ran heavy)"
edit "$R" services/fast/settings.json c2
run_case "$S" "$R"
case_check "а: правка fast — heavy не исполнен" нет "$(ran heavy)"
case_check "а: правка fast — fast исполнен" да "$(ran fast)"
case_check "а: в выводе — «из кэша»" да "$(has 'из кэша')"
case_check "а: тесты success" да "$(has ': success')"

# ── б. правка во входах набора ─────────────────────────────────────────────
# Почему: зелёное по старому коду набора ничего не говорит о новом.
echo "── б. правка services/heavy → heavy гонится заново, fast из кэша"
edit "$R" services/heavy/a.txt v2
run_case "$S" "$R"
case_check "б: правка в heavy — heavy исполнен" да "$(ran heavy)"
case_check "б: fast (входы не тронуты) не исполнен" нет "$(ran fast)"

# ── в. смена образа при том же коде ────────────────────────────────────────
# Почему: тег base переставляется без смены имени; зелёное на старом образе — не про новый.
echo "── в. тот же коммит, у образа другой id → оба гонятся заново"
echo id2 > "$S/image-id"
run_case "$S" "$R"
case_check "в: новый образ — heavy исполнен" да "$(ran heavy)"
case_check "в: новый образ — fast исполнен" да "$(ran fast)"

# ── г. красный не кэшируется ───────────────────────────────────────────────
# Почему: красный, записанный зелёным, пустил бы на прод сломанное.
echo "── г. heavy красный; правка fast (входы heavy те же) → heavy гонится снова"
R="$T/repo-g"; S="$T/st-g"; new_repo "$R"
mkdir -p "$S"; touch "$S/heavy-red"
run_case "$S" "$R"
case_check "г: первый прогон — heavy исполнен" да "$(ran heavy)"
case_check "г: первый прогон — failure" да "$(has ': failure')"
edit "$R" services/fast/settings.json c2
run_case "$S" "$R"
case_check "г: повтор — красный heavy исполнен снова" да "$(ran heavy)"
case_check "г: повтор — failure" да "$(has ': failure')"

# ── д. быстрый красный первым ──────────────────────────────────────────────
# Почему: первый красный останавливает прогон — тяжёлый за ним не ждёт.
echo "── д. история: heavy 9000 с, fast 30 с; fast красный → heavy не стартует"
R="$T/repo-d"; S="$T/st-d"; new_repo "$R"
mkdir -p "$S/log"; touch "$S/fast-red"
jq -cn '{event: "deploy.checks", ts: "2026-12-08T02:02:56+05:00",
         data: {suites: [{name: "heavy", result: "passed", seconds: 9000, remembered: []},
                         {name: "fast", result: "failed", seconds: 30, remembered: []}]}}' > "$S/log/deploy-checks.jsonl"
run_case "$S" "$R"
case_check "д: исполнен только fast" fast "$CALLS"
case_check "д: контейнер heavy не запускался" нет "$(grep -q -- '-heavy ' "$S/docker.log" && echo да || echo нет)"
case_check "д: failure" да "$(has ': failure')"

# ── е. вход, которого в коммите нет ────────────────────────────────────────
# Почему: опечатка в paths дала бы постоянный ключ — зелёное однажды стало бы зелёным навсегда.
echo "── е. paths heavy называет каталог, которого нет → памяти нет, heavy гонится при любом коде"
R="$T/repo-e"; S="$T/st-e"; new_repo "$R"
sed -i 's#paths: \[services/heavy\]#paths: [services/heavi]#' "$R/deploy/checks.yaml"
git -C "$R" add -A; git "${GIT_ID[@]}" -C "$R" commit -qm опечатка
run_case "$S" "$R"
edit "$R" services/heavy/a.txt v2
run_case "$S" "$R"
case_check "е: heavy исполнен снова" да "$(ran heavy)"
case_check "е: fast (вход верен) из памяти" нет "$(ran fast)"

# ── ж. порядок без ключа ───────────────────────────────────────────────────
# Почему: порядок файла — выбор продукта; копия без ключа получает его прежним.
echo "── ж. STACK_CHECK_FAST_FIRST пуст, история та же → порядок файла: heavy, fast"
R="$T/repo-zh"; S="$T/st-zh"; new_repo "$R"
mkdir -p "$S/log"; head -1 "$T/st-d/log/deploy-checks.jsonl" > "$S/log/deploy-checks.jsonl"
FAST_FIRST="" run_case "$S" "$R"
case_check "ж: порядок файла" "heavy fast" "$CALLS"

# ── з. manifests строкой ───────────────────────────────────────────────────
# Почему: список входов не разбирался, ключ состоял из одного id образа — зелёное навсегда.
echo "── з. manifests: go.sum вместо [go.sum] → отказ разбора; неразобранный или пустой список — ключа нет"
R="$T/repo-z"; S="$T/st-z"; new_repo "$R"
sed -i 's#manifests: \[\]#manifests: go.sum#' "$R/deploy/checks.yaml"
git -C "$R" add -A; git "${GIT_ID[@]}" -C "$R" commit -qm строка
run_case "$S" "$R"
edit "$R" services/heavy/a.txt v2
touch "$S/heavy-red"
run_case "$S" "$R"
case_check "з: сломанный вход не зелёный" нет "$(has ': success')"
case_check "з: отказ разбора" да "$(has 'файл проверок не разобран')"
suite_key() {  # $1 = JSON набора → ключ памяти
    env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" LC_ALL=C.UTF-8 FAKE_STATE="$S" PRODUCT_REPO="$R" \
        bash -c 'say() { :; }; source "$1"; DCHK_MEMO_KEY=derevo; DCHK_IMG=proba:base; DCHK_SHA=HEAD; dchk_suite_key "$2"' _ "$LIB" "$1" 2>/dev/null
}
case_check "з: верный список — ключ есть (проба не пуста)" 32 "$(suite_key '{"paths":["services/heavy"],"manifests":[]}' | tr -d '\n' | wc -c)"
case_check "з: список не разобран — ключа нет" "" "$(suite_key '{"paths":["services/heavy"],"manifests":"go.sum"}')"
case_check "з: список пуст — ключа нет" "" "$(suite_key '{"paths":[],"manifests":[]}')"

# ── и. сменилась подготовка вне входов ────────────────────────────────────
# Почему: файл проверок в paths не входит. Проверка, взятая из памяти, не увидела бы, что шаг перед
# ней готовит уже другое.
echo "── и. шаг 1 готовит, шаг 2 проверяет; шаг 1 сменён в файле проверок → failure, а не память"
R="$T/repo-i"; S="$T/st-i"; new_repo "$R"
two_steps() {  # $1 = что пишет шаг 1
    cat > "$R/deploy/checks.yaml" <<YAML
suites:
  - name: heavy
    base: proba:base
    install: "true"
    manifests: []
    paths: [services/heavy]
    steps:
      - cmd: echo $1 > gotovo
      - cmd: echo heavy >> calls; grep -q good gotovo
    timeout_s: 60
YAML
    git -C "$R" add -A; git "${GIT_ID[@]}" -C "$R" commit -qm "шаг 1: $1"
}
two_steps good; run_case "$S" "$R"
case_check "и: первый прогон — success" да "$(has ': success')"
two_steps bad; run_case "$S" "$R"
case_check "и: проверка исполнена заново" heavy "$CALLS"
case_check "и: failure" да "$(has ': failure')"

# ── к. ссылка во входах ───────────────────────────────────────────────────
# Почему: git хранит у ссылки её текст. Цель сломали, текст прежний — зелёное бралось из памяти.
link_repo() {  # $1 = имя, $2 = куда ведёт services/heavy/lib
    R="$T/repo-$1"; S="$T/st-$1"; new_repo "$R"
    mkdir -p "$R/lib"; echo 0 > "$R/lib/rc"
    ln -s "$2" "$R/services/heavy/lib"
    git -C "$R" add -A; git "${GIT_ID[@]}" -C "$R" commit -qm ссылка
    run_case "$S" "$R"
}
echo "── к. services/heavy/lib → ../../lib: цель сменилась — heavy гонится; цель та же — из памяти"
link_repo k ../../lib
edit "$R" services/fast/settings.json c2
run_case "$S" "$R"
case_check "к: цель прежняя — heavy из памяти (проба не пуста)" нет "$(ran heavy)"
edit "$R" lib/rc 1
run_case "$S" "$R"
case_check "к: цель сменилась — heavy исполнен" да "$(ran heavy)"
echo "── к2. ссылка за пределы дерева; ссылка внутри цели → не запоминается"
echo снаружи > "$T/outside.txt"
link_repo k2 "$T/outside.txt"
run_case "$S" "$R"
case_check "к2: цель вне дерева — heavy исполнен снова" да "$(ran heavy)"
case_check "к2: fast без ссылок — из памяти" нет "$(ran fast)"
link_repo k3 ../../lib
mkdir "$R/deep"; ln -s ../deep "$R/lib/deep"; edit "$R" deep/x 1
run_case "$S" "$R"; run_case "$S" "$R"
case_check "к2: в цели своя ссылка — heavy исполнен снова" да "$(ran heavy)"

echo "DOOR-CHECKS-INPUTS: случаев $CASES_PATHS, неудач $CASES_FAILED"
[ "$CASES_FAILED" = 0 ]
