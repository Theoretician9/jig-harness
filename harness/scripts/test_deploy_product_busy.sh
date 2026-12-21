#!/usr/bin/env bash
# Проба: выкат ждёт свободы продукта и хоста (С10, часть D; находки копий #14 и #6).
#
# Что охраняет. Выкат был слеп к работе в полёте: пересоздание служб рвало идущий пересчёт
# воркера, а сборка и выпуск шли на хосте под нагрузкой, отнимая процессор у прода.
# Контракт части D:
#   - STACK_BUSY_CMD (из каталога прода, от STACK_RUN_AS, под потолком шага busy): код 0 —
#     свободен, 1 — занят (stdout — что идёт), прочее — «не ответил». Занят — ждать до
#     STACK_BUSY_WAIT_SEC; не освободился или не ответил — отказ ДО тега и дампа, «Да» не
#     погашено (записи в журнале выкатов нет). Пусто — шаг пропущен вслух;
#   - нагрузка хоста (порог и срок наборов: STACK_CHECK_LOAD_MAX_PER_CPU,
#     STACK_CHECK_LOAD_WAIT_SEC) ждётся перед сборкой и перед тегом — не дождался, отказ
#     «хост перегружен»; перед пересозданием служб отказывать поздно (миграции прошли) —
#     только оговорка в итог;
#   - ключи нагрузки судятся до сборки и без файла проверок: «2,0» — отказ с именем ключа;
#   - имя шага busy принимается в STACK_STEP_TIMEOUTS.
#
# Стенд свой (как у test_deploy_stages.sh): паспорт, харнес, продукт в tmp; копия scripts/
# с воротами-заглушкой; подставной docker с памятью образов; свои LOG_DIR, DEPLOY_CHECK_LOADAVG
# и DEPLOY_CHECK_MEMINFO. Боевой паспорт, журнал выката и замок дерева живого продукта не
# трогаются: дверь — копия вне PROJECT_DIR машины, паспорт ей называет HARNESS_DOOR_STAND_HOME.
# Дверь копии берётся из PROBA_SCRIPTS (по умолчанию — каталог пробы): мутации кладут туда копию.
# Опрос ожидания стенд ускоряет дверью DEPLOY_WAIT_POLL_SEC=1.
#
#   bash scripts/test_deploy_product_busy.sh        (только фоном)
# Итог: «ЗАНЯТОСТЬ-ПРОДУКТА: путей N, неудач M»; код 0 — неудач нет.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${PROBA_SCRIPTS:-$HERE}"
TEMPLATE="$HERE/../harness/config/harness.conf"
paths=0
fails=0

itog() {  # $1=ждём $2=вышло $3=имя
    paths=$((paths + 1))
    if [ "$1" = "$2" ]; then printf '  ок    %s\n' "$3"
    else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$3" "$1" "$2"; fails=$((fails + 1)); fi
}
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }

STAND=$(mktemp -d -t proba-deploy-busy-XXXXXX)
trap 'rm -rf "$STAND"' EXIT

HARNESS="$STAND/harnes"
PRODUCT="$STAND/produkt"
FAKEBIN="$STAND/bin"
COPY="$STAND/scripts"
LOGS="$STAND/zhurnal"
mkdir -p "$HARNESS" "$PRODUCT" "$FAKEBIN" "$LOGS" "$STAND/sekrety" "$COPY"
cat > "$STAND/install.conf" <<CONF
PROJECT_NAME="proba"
PROJECT_DIR="$HARNESS"
LOG_DIR="$LOGS"
SECRETS_DIR="$STAND/sekrety"
TMUX_SESSION="net-takoj"
AGENT_START_CMD="true"
AUTONOMY="semi"
HEARTBEAT_DIR="$LOGS/hb"
CONF

g() { git -c user.email="proba@stend" -c user.name="проба" "$@"; }
for repo in "$HARNESS" "$PRODUCT"; do
    printf 'стенд\n' > "$repo/README"
    git -C "$repo" init -q -b main
    g -C "$repo" add -A
    g -C "$repo" commit -qm "стенд"
done
bump() { g -C "$PRODUCT" commit -q --allow-empty -m "$1"; }

# Подставной docker с памятью образов «образ:тег id» в $DOCKER_STATE: build даёт новый id,
# tag переносит id, image inspect/ls/rm читают и правят память. Прочее — успех без дела.
cat > "$FAKEBIN/docker" <<'SH'
#!/usr/bin/env bash
state="$DOCKER_STATE"
touch "$state"
norm() { case "${1##*/}" in *:*) printf '%s' "$1" ;; *) printf '%s:latest' "$1" ;; esac; }
get() {
    case "$1" in
        sha256:*) awk -v i="$1" '$2 == i { print i; exit }' "$state" ;;
        *) awk -v r="$(norm "$1")" '$1 == r { id = $2 } END { if (id) print id }' "$state" ;;
    esac
}
put() {
    local r; r=$(norm "$1")
    awk -v r="$r" '$1 != r' "$state" > "$state.new"; printf '%s %s\n' "$r" "$2" >> "$state.new"
    mv "$state.new" "$state"
}
inspect() {
    local fmt="" ref id
    while [ $# -gt 0 ]; do
        case "$1" in
            --format|-f) fmt="$2"; shift 2 ;;
            --format=*) fmt="${1#--format=}"; shift ;;
            --type=*) shift ;;
            *) break ;;
        esac
    done
    for ref in "$@"; do
        id=$(get "$ref")
        [ -n "$id" ] || { echo "Error: No such image: $ref" >&2; exit 1; }
        if [ -n "$fmt" ]; then printf '%s\n' "$id"; else printf '[{"Id": "%s"}]\n' "$id"; fi
    done
}
case "${1:-}" in
    build)
        shift
        n=$(( $(cat "$state.n" 2>/dev/null || echo 0) + 1 )); printf '%s\n' "$n" > "$state.n"
        while [ $# -gt 0 ]; do
            case "$1" in -t|--tag) put "$2" "sha256:sborka-$n"; shift 2 ;; *) shift ;; esac
        done ;;
    tag) id=$(get "$2"); [ -n "$id" ] || exit 1; put "$3" "$id" ;;
    image)
        case "${2:-}" in
            inspect) shift 2; inspect "$@" ;;
            ls) awk -v p="$3:" 'index($1, p) == 1 { print substr($1, length(p) + 1) }' "$state" ;;
            rm) shift 2; for r in "$@"; do
                    [ "${r#-}" != "$r" ] || { awk -v r="$(norm "$r")" '$1 != r' "$state" > "$state.new"; mv "$state.new" "$state"; }
                done ;;
        esac ;;
    inspect) shift; inspect "$@" ;;
esac
exit 0
SH
chmod +x "$FAKEBIN/docker"

cp "$SRC/deploy.sh" "$SRC/check-secrets.sh" "$COPY/"
cp -r "$SRC/lib" "$COPY/"
cat > "$COPY/deploy_guard.py" <<'PY'
# Ворота-заглушка: открывают всегда — проба судит занятость, а не кнопку.
print("ворота-заглушка: открыто")
PY

# Команда занятости стенда: первые N вызовов (файл busy-left) — «занят» с тем, что идёт.
cat > "$STAND/busy.sh" <<SH
#!/usr/bin/env bash
echo vyzov >> "$STAND/busy-calls"
n=\$(cat "$STAND/busy-left")
[ "\$n" -gt 0 ] || exit 0
echo \$((n - 1)) > "$STAND/busy-left"
echo "пересчёт склада"
exit 1
SH
chmod +x "$STAND/busy.sh"

conf() {  # $1 — добавочные строки (позже — старше: конфиг исполняется как код)
    {
        printf 'PRODUCT_DIR="proba"\nPRODUCT_REPO="%s"\nBACKUP_DIR="%s/kopii"\n' "$PRODUCT" "$STAND"
        printf 'DEPLOY_HEALTH_WAIT_SEC="4"\nSTACK_IMAGES="proba-api"\nSTACK_HEALTH_CMD="true"\n'
        printf "STACK_BUILD_CMD='docker build -t proba-api:\${IMAGE_TAG:-latest} . && echo sborka >> %s/poryadok'\n" "$STAND"
        printf 'STACK_UP_CMD="echo otkat >> %s/poryadok"\n' "$STAND"
        printf 'STACK_MIGRATE_CMD="echo migracii >> %s/poryadok"\n' "$STAND"
        printf 'STACK_RELEASE_CMD="echo peresozdanie >> %s/poryadok"\n' "$STAND"
        printf 'STACK_DB_DUMP_CMD="echo damp >> %s/poryadok; head -c 4096 /dev/zero"\n' "$STAND"
        printf '%s\n' "${1:-}"
    } > "$STAND/harness.conf"
}
printf 'MemTotal: 65536000 kB\nMemFree: 1000 kB\nMemAvailable: %s kB\n' "$((20000 * 1024))" > "$STAND/meminfo"
load() { printf '%s %s %s 1/100 1\n' "$1" "$1" "$1" > "$STAND/loadavg"; }

VYVOD=""
RC=0
run_deploy() {
    : > "$STAND/poryadok"; : > "$STAND/busy-calls"
    rm -f "$LOGS/locks/deploy.lock"
    sleep 1   # тег выката именуется по секунде
    VYVOD=$(PATH="$FAKEBIN:$PATH" DOCKER_STATE="$STAND/docker-state" HARNESS_DOOR_STAND_HOME="$STAND" \
            HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
            HARNESS_LOG_DIR="$LOGS" DEPLOY_CHECK_MEMINFO="$STAND/meminfo" \
            DEPLOY_CHECK_LOADAVG="$STAND/loadavg" DEPLOY_WAIT_POLL_SEC=1 \
            timeout 300 bash "$COPY/deploy.sh" 2>&1)
    RC=$?
    printf '%s\n' "$VYVOD" | sed 's/^/      /' | tail -4
}
step() { grep -c "^$1\$" "$STAND/poryadok" 2>/dev/null || true; }
tags_n() { git -C "$PRODUCT" tag -l 'deploy-*' | grep -c . || true; }
releases_n() { grep -c . "$LOGS/deploy-releases.jsonl" 2>/dev/null || true; }
busy_calls() { grep -c . "$STAND/busy-calls" 2>/dev/null || true; }

echo "── К. ключи в образце harness.conf и имя шага busy ──"
itog "да" "$(grep -qx 'STACK_BUSY_CMD=""' "$TEMPLATE" && echo да || echo нет)" "К образец: STACK_BUSY_CMD=\"\""
itog "да" "$(grep -qx 'STACK_BUSY_WAIT_SEC="900"' "$TEMPLATE" && echo да || echo нет)" "К образец: STACK_BUSY_WAIT_SEC=\"900\""

echo "── D0. STACK_BUSY_CMD пуст — шаг пропущен вслух, выкат идёт ──"
load 0.00
conf ""
run_deploy
itog "0" "$RC" "D0 код 0"
itog "да" "$(has "$VYVOD" "STACK_BUSY_CMD пуст")" "D0 пропуск назван: «STACK_BUSY_CMD пуст»"

echo "── D1. занят трижды, затем свободен — выкат идёт, в журнале «ждал N с: <что>» ──"
bump d1
echo 3 > "$STAND/busy-left"
conf "STACK_BUSY_CMD=\"$STAND/busy.sh\"
STACK_STEP_TIMEOUTS=\"busy=30\""
TAGS_DO=$(tags_n)
run_deploy
itog "0" "$RC" "D1 код 0"
itog "4" "$(busy_calls)" "D1 команда занятости звана 4 раза"
itog "$((TAGS_DO + 1))" "$(tags_n)" "D1 тег поставлен"
itog "1" "$(step peresozdanie)" "D1 службы пересозданы"
itog "да" "$(grep -qE 'ждал [0-9]+ с: пересчёт склада' "$LOGS/deploy.log" && echo да || echo нет)" \
     "D1 журнал выката: «ждал N с: пересчёт склада»"

echo "── D2. занят всё время при STACK_BUSY_WAIT_SEC=5 — отказ до тега и дампа ──"
bump d2
echo 999 > "$STAND/busy-left"
conf "STACK_BUSY_CMD=\"$STAND/busy.sh\"
STACK_BUSY_WAIT_SEC=\"5\""
TAGS_DO=$(tags_n); REL_DO=$(releases_n)
run_deploy
itog "1" "$RC" "D2 код 1"
itog "да" "$(has "$VYVOD" "пересчёт склада")" "D2 отказ называет, что идёт"
itog "да" "$(grep -qE 'ждал [0-9]+ с' <<<"$VYVOD" && echo да || echo нет)" "D2 отказ называет, сколько ждали"
itog "$TAGS_DO" "$(tags_n)" "D2 тега deploy-* нет"
itog "$REL_DO" "$(releases_n)" "D2 «Да» не погашено: записи в журнале выкатов нет"
itog "0" "$(step damp)" "D2 дампа нет"
itog "0" "$(step peresozdanie)" "D2 команда пересоздания не звалась"
itog "да" "$([ "$(busy_calls)" -ge 2 ] && echo да || echo нет)" "D2 опрос повторялся ($(busy_calls) вызовов)"

echo "── D3. команда не ответила (код 7) — отказ «не ответил», а не «свободен» ──"
bump d3
conf "STACK_BUSY_CMD=\"echo boom; exit 7\""
TAGS_DO=$(tags_n)
run_deploy
itog "1" "$RC" "D3 код 1"
itog "да" "$(has "$VYVOD" "не ответил")" "D3 отказ: «не ответил»"
itog "$TAGS_DO" "$(tags_n)" "D3 тега нет"
itog "0" "$(step peresozdanie)" "D3 пересоздания нет"

echo "── D4. хост перегружен (load 99) — сборка не звалась, отказ «хост перегружен» ──"
bump d4
load 99
conf 'STACK_CHECK_LOAD_MAX_PER_CPU="2"
STACK_CHECK_LOAD_WAIT_SEC="1"'
TAGS_DO=$(tags_n)
run_deploy
itog "1" "$RC" "D4 код 1"
itog "да" "$(has "$VYVOD" "хост перегружен")" "D4 отказ: «хост перегружен»"
itog "0" "$(step sborka)" "D4 сборка не звалась"
itog "$TAGS_DO" "$(tags_n)" "D4 тега нет"
load 0.00

echo "── D5. STACK_CHECKS_FILE пуст, порог нагрузки «2,0» — отказ до сборки с именем ключа ──"
bump d5
conf 'STACK_CHECKS_FILE=""
STACK_CHECK_LOAD_MAX_PER_CPU="2,0"'
run_deploy
itog "1" "$RC" "D5 код 1"
itog "да" "$(has "$VYVOD" "STACK_CHECK_LOAD_MAX_PER_CPU")" "D5 отказ называет STACK_CHECK_LOAD_MAX_PER_CPU"
itog "0" "$(step sborka)" "D5 сборка не звалась"

echo "── D6. нагрузка выросла к пересозданию служб — не отказ, а оговорка в итог ──"
bump d6
conf "STACK_CHECK_LOAD_MAX_PER_CPU=\"2\"
STACK_CHECK_LOAD_WAIT_SEC=\"1\"
STACK_MIGRATE_CMD=\"echo migracii >> $STAND/poryadok; echo 99 99 99 1/100 1 > $STAND/loadavg\""
run_deploy
itog "0" "$RC" "D6 код 0"
itog "1" "$(step peresozdanie)" "D6 службы пересозданы"
itog "да" "$(has "$VYVOD" "выкачено с оговоркой")" "D6 итог: «выкачено с оговоркой»"
itog "да" "$(has "$VYVOD" "хост перегружен")" "D6 оговорка называет перегрузку"
load 0.00

printf '\nЗАНЯТОСТЬ-ПРОДУКТА: путей %d, неудач %d\n' "$paths" "$fails"
[ "$fails" -eq 0 ]
