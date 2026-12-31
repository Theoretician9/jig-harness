#!/usr/bin/env bash
# Проба П15: откат выката — только на образ с отметкой «был живым».
#
# Что охраняет. Находка sample-35 10.12.2026 (находки/sample-35/2026-12-10-rollback-previous-not-live-image.md):
# выкат A упал на сборке, compose без IMAGE_TAG оставил его образ в :latest; выкат B снял
# этот :latest снимком :previous, живость B не поднялась, и откат вернул образ, который на
# проде живым не был ни секунды, — сайт лежал около 20 минут. Живой прод существовал, но
# отметки о нём у отката не было: журнал итогов deploy-results.jsonl — журнал, а не состояние.
#
# Контракт, который судит проба (носитель пишет кодер, здесь — только пробы):
#   1. Файл «был живым» — состояние вне репозитория: ключ DEPLOY_LIVE_FILE паспорта, умолчание
#      $STATE_DIR/deploy-live.json, если агент пишет в STATE_DIR; иначе (STATE_DIR копии — root-овый,
#      находки sample-35-deploy-live-*) $PANEL_STATE_DIR/agent-state/deploy-live.json, каталог 0700 агента.
#      Писатель, откат и сторож берут одно место; agent-state чужой или открытый группе — отказ.
#      JSON {"тег", "sha" (12 знаков), "образы": {имя: "sha256:<id>"}}.
#   2. Пишет его ТОЛЬКО deploy.sh после ЗЕЛЁНОГО health и смоука; красный health или стек, убитый
#      смоуком, — файл не тронут.
#   3. Откат идёт на образы из файла; файла нет или образа из него нет — прежний откат
#      (журнал итогов → снимок :previous) и громкая строка «ВНИМАНИЕ … «был живым» …».
#   4. Откат на digest называет дамп перед миграциями, как и прежний откат.
#   5. guard_bash отказывает docker rmi / image rm, задевающим образ «был живым» (id полный,
#      без префикса, короткий; тег :<sha12> живого выката), и пропускает чужие образы.
#   6. Пишущих файл, кроме deploy.sh/door_stages_rollback.sh, нет; вызов записи один и стоит в ветке
#      зелёного health.
#
# Стенд свой: паспорт, харнес и продукт в tmp; docker — заглушка с памятью «образ:тег → id»
# (как у test_deploy_artifact.sh), ворота — заглушка «открыто». Живой docker и боевой паспорт
# не трогаются. Механизм — deploy.sh и lib/ рядом с пробой (мутации — из копии дерева);
# сторож — GUARD_UNDER_TEST или hooks/guard_bash.py рядом с пробой.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
GUARD="${GUARD_UNDER_TEST:-$HERE/hooks/guard_bash.py}"
paths=0
fails=0

itog() {  # $1=ждём $2=вышло $3=имя
    paths=$((paths + 1))
    if [ "$1" = "$2" ]; then printf '  ок    %s\n' "$3"
    else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$3" "$1" "$2"; fails=$((fails + 1)); fi
}
# here-string, а не printf | grep -q: под pipefail ранний выход grep валит printf SIGPIPE.
has() { grep -qF -- "$2" <<<"$1" && echo да || echo нет; }

STAND=$(mktemp -d -t proba-live-digest-XXXXXX)
trap 'chmod -R u+w "$STAND" 2>/dev/null; rm -rf "$STAND"' EXIT

HARNESS="$STAND/harnes"
PRODUCT="$STAND/produkt"
FAKEBIN="$STAND/bin"
COPY="$STAND/scripts"
LIVE="$STAND/state/panel-state/agent-state/deploy-live.json"
OLD_LIVE="$STAND/state/deploy-live.json"
# STATE_DIR — как /var/lib/harness копии: root-овый, агенту только на чтение; panel-state агенту
# отдаёт установщик (шаг 1). Каталог agent-state/ под ним писатель обязан завести сам.
mkdir -p "$HARNESS" "$PRODUCT" "$FAKEBIN" "$STAND/zhurnal" "$STAND/state/panel-state" "$COPY"
chmod 555 "$STAND/state"
cat > "$STAND/install.conf" <<CONF
PROJECT_NAME="proba"
PROJECT_DIR="$HARNESS"
LOG_DIR="$STAND/zhurnal"
STATE_DIR="$STAND/state"
TMUX_SESSION="net-takoj"
AGENT_START_CMD="true"
AUTONOMY="semi"
HEARTBEAT_DIR="$STAND/zhurnal/hb"
CONF

g() { git -c user.email="proba@stend" -c user.name="проба" "$@"; }
for repo in "$HARNESS" "$PRODUCT"; do
    printf 'стенд\n' > "$repo/README"
    git -C "$repo" init -q -b main
    g -C "$repo" add -A
    g -C "$repo" commit -qm "стенд"
done
commit_product() { g -C "$PRODUCT" commit -q --allow-empty -m "$1"; }
head12() { git -C "$PRODUCT" rev-parse HEAD | cut -c1-12; }
last_tag() { git -C "$PRODUCT" tag -l 'deploy-*' --sort=-refname | head -1; }

# Подставной docker с памятью. Ссылка без тега — :latest; «sha256:…» — id образа.
cat > "$FAKEBIN/docker" <<'SH'
#!/usr/bin/env bash
state="$DOCKER_STATE"
touch "$state"
printf '%s\n' "$*" >> "${DOCKER_JOURNAL:-/dev/null}"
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
        case "$fmt" in
            "") printf '[{"Id": "%s", "RepoTags": ["%s"]}]\n' "$id" "$(norm "$ref")" ;;
            *) printf '%s\n' "$id" ;;
        esac
    done
}
case "${1:-}" in
    version) exit 0 ;;
    build)
        shift
        n=$(( $(cat "$state.n" 2>/dev/null || echo 0) + 1 )); printf '%s\n' "$n" > "$state.n"
        id="sha256:$(printf 'sborka-%s' "$n" | sha256sum | cut -c1-64)"
        while [ $# -gt 0 ]; do
            case "$1" in
                -t|--tag) put "$2" "$id"; shift 2 ;;
                *) shift ;;
            esac
        done
        exit 0 ;;
    tag)
        id=$(get "$2"); [ -n "$id" ] || { echo "Error: No such image: $2" >&2; exit 1; }
        put "$3" "$id"; exit 0 ;;
    image)
        case "${2:-}" in
            inspect) shift 2; inspect "$@"; exit 0 ;;
            *) exit 0 ;;
        esac ;;
    inspect) shift; inspect "$@"; exit 0 ;;
    *) exit 0 ;;
esac
SH
chmod +x "$FAKEBIN/docker"
STATE="$STAND/docker-state"
: > "$STATE"
id_of() { PATH="$FAKEBIN:$PATH" DOCKER_STATE="$STATE" docker image inspect --format '{{.Id}}' "$1" 2>/dev/null || true; }
drop_image() {  # $1=id — образа больше нет ни под одним тегом (снесён руками)
    awk -v i="$1" '$2 != i' "$STATE" > "$STATE.new"; mv "$STATE.new" "$STATE"
}
same_id() { [ -n "$1" ] && [ "$1" = "$2" ] && echo да || echo нет; }

cp "$HERE/deploy.sh" "$HERE/check-secrets.sh" "$COPY/"
cp -r "$HERE/lib" "$COPY/"
cat > "$COPY/deploy_guard.py" <<'PY'
# Ворота-заглушка: открыто всегда — проба судит откат, а не кнопку.
print("ворота-заглушка: открыто")
PY

BUILD_TAGGED="docker build -t proba-api:\${IMAGE_TAG:-latest} ."
# compose без IMAGE_TAG кладёт образ прямо в :latest — и падает по потолку (случай sample-35 03:13).
BUILD_LATEST_FAILS="docker build -t proba-api:latest . && exit 1"
ZHIVO="true"
MERTVO="false"
conf() {  # $1 — сборка, $2 — команда живости, $3 — добавочные строки
    {
        printf 'PRODUCT_DIR="proba"\nPRODUCT_REPO="%s"\nBACKUP_DIR="%s/kopii"\n' "$PRODUCT" "$STAND"
        printf 'DEPLOY_HEALTH_WAIT_SEC="2"\nSTACK_IMAGES="proba-api"\n'
        printf "STACK_BUILD_CMD='%s'\n" "$1"
        printf 'STACK_HEALTH_CMD="%s"\nSTACK_UP_CMD="true"\n' "$2"
        printf "STACK_DB_DUMP_CMD='head -c 4096 /dev/urandom'\n"
        printf '%s\n' "${3:-}"
    } > "$STAND/harness.conf"
}

VYVOD=""
RC=0
run_deploy() {
    sleep 1   # тег выката именуется по секунде
    VYVOD=$(PATH="$FAKEBIN:$PATH" DOCKER_STATE="$STATE" HARNESS_DOOR_STAND_HOME="$STAND" \
            HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
            HARNESS_LOG_DIR="$STAND/zhurnal" timeout 300 bash "$COPY/deploy.sh" 2>&1)
    RC=$?
    printf '%s\n' "$VYVOD" | sed 's/^/      /' | tail -4
}
# Поле файла «был живым»: тег | sha | образы.<имя>. Файла нет или он не JSON — «нет-файла».
live_field() {  # $1 = поле
    python3 -I - "$LIVE" "$1" <<'PY'
import json, sys
path, field = sys.argv[1:3]
try:
    data = json.load(open(path, encoding="utf-8"))
except (OSError, ValueError):
    print("нет-файла"); sys.exit(0)
node = data
for part in field.split("."):
    node = node.get(part, "") if isinstance(node, dict) else ""
print(node)
PY
}
file_sum() { sha256sum "$LIVE" 2>/dev/null | cut -c1-64 || echo нет-файла; }

echo "── 1. health зелёный — digest записан «был живым» ──"
conf "$BUILD_TAGGED" "$ZHIVO"
run_deploy
A12=$(head12)
ID_A=$(id_of "proba-api:$A12")
itog "0" "$RC" "1 выкат A выходит нулём"
itog "да" "$([ -f "$LIVE" ] && echo да || echo нет)" "1 STATE_DIR только на чтение: файл «был живым» лёг в \$PANEL_STATE_DIR/agent-state"
itog "нет" "$(has "$VYVOD" "Permission denied")" "1 запись «был живым» без Permission denied"
itog "700" "$(stat -c %a "$(dirname "$LIVE")" 2>/dev/null)" "1 каталог агента закрыт группе панели (700)"
itog "да" "$(same_id "$(live_field образы.proba-api)" "$ID_A")" "1 образ proba-api в файле — id сборки A (sha256:…), не тег"
itog "$A12" "$(live_field sha)" "1 sha в файле — sha12 выката A"
itog "$(last_tag)" "$(live_field тег)" "1 тег в файле — тег выката A"
itog "нет" "$(git -C "$PRODUCT" status --porcelain --ignored | grep -q deploy-live && echo да || echo нет)" \
     "1 файл состояния не в дереве продукта"
# Писатель и сторож согласны: сторож на тех же паспорте и конфиге, что выкат, судит то место,
# куда mark_live_images положил запись, — иначе живой образ остался бы без защиты.
stand_guard_rc() {  # $1 = команда → код сторожа на конфигах стенда выката (2 — отказ)
    jq -cn --arg c "$1" '{tool_name: "Bash", tool_input: {command: $c}, session_id: "proba-p15"}' \
        | (cd "$STAND" && HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
           HARNESS_GUARD_NOLOG=1 python3 "$GUARD" >/dev/null 2>&1)
    echo $?
}
itog "2" "$(stand_guard_rc "docker rmi ${ID_A:-нет-id}")" "1 после записи сторож отменяет docker rmi того же id"

echo "── 2. health красный — файл «был живым» не тронут ──"
SUM_A=$(file_sum)
commit_product "B-mertvyj"
conf "$BUILD_TAGGED" "$MERTVO"
run_deploy
B12=$(head12)
itog "1" "$RC" "2 выкат B с мёртвой живостью — код 1"
itog "$SUM_A" "$(file_sum)" "2 файл «был живым» байт в байт прежний (A)"
itog "нет" "$([ "$(live_field sha)" = "$B12" ] && echo да || echo нет)" "2 sha проваленного B в файл не попал"

echo "── 3. случай sample-35: сборка упала, :latest загрязнён, следующий выкат мёртв — откат на «был живым» ──"
# Журнал итогов убран: у sample-35 в нём живого выката не было («живого выката в журнале итогов нет»),
# а прод жил. Откат обязан найти живой образ по файлу состояния, а не по журналу.
mv "$STAND/zhurnal/deploy-results.jsonl" "$STAND/zhurnal/deploy-results.ubran" 2>/dev/null
commit_product "C-sborka-padaet"
conf "$BUILD_LATEST_FAILS" "$ZHIVO"
run_deploy
itog "1" "$RC" "3 условие: выкат C упал на сборке"
itog "да" "$(same_id "$(id_of proba-api:latest)" "$ID_A")" "3 упавшая сборка сдвинула :latest — дверь вернула прежний (A)"
printf 'proba-api:latest sha256:gryaz3\n' >> "$STATE"   # :latest загрязнён мимо двери (сборка руками)
ID_DIRTY=$(id_of proba-api:latest)
itog "нет" "$(same_id "$ID_DIRTY" "$ID_A")" "3 условие: в :latest чужой образ (не A)"
commit_product "D-mertvyj"
conf "$BUILD_TAGGED" "$MERTVO"
run_deploy
itog "1" "$RC" "3 выкат D с мёртвой живостью — код 1"
itog "да" "$(same_id "$(id_of proba-api:previous)" "$ID_DIRTY")" "3 условие: снимок :previous взял грязный :latest"
itog "да" "$(same_id "$(id_of proba-api:latest)" "$ID_A")" "3 после отката :latest — образ «был живым» A, не снимок :previous"
itog "да" "$(has "$VYVOD" "был живым")" "3 вывод называет откат на «был живым»"
itog "да" "$(has "$VYVOD" "дамп до миграций:")" "3 откат на digest называет дамп перед миграциями"
itog "$SUM_A" "$(file_sum)" "3 файл «был живым» после отката прежний: откат его не переписывает"
mv "$STAND/zhurnal/deploy-results.ubran" "$STAND/zhurnal/deploy-results.jsonl" 2>/dev/null

echo "── 3б. health зелёный, смоук убил стек — откат на прошлый «был живым», файл не переписан ──"
mv "$STAND/zhurnal/deploy-results.jsonl" "$STAND/zhurnal/deploy-results.ubran" 2>/dev/null
printf 'proba-api:latest sha256:gryaz\n' >> "$STATE"   # снимок :previous — не живой образ
touch "$STAND/zhiv"
commit_product "G-smoke-ubivaet"
conf "$BUILD_TAGGED" "test -f $STAND/zhiv" "STACK_SMOKE_CMD='rm -f $STAND/zhiv; false'"
run_deploy
itog "1" "$RC" "3б выкат G (смоук убил стек) — код 1"
itog "да" "$(same_id "$(id_of proba-api:latest)" "$ID_A")" "3б после отката :latest — «был живым» A, не G и не снимок"
itog "$SUM_A" "$(file_sum)" "3б файл «был живым» — прежний A: выкат с упавшим смоуком живым не записан"
mv "$STAND/zhurnal/deploy-results.ubran" "$STAND/zhurnal/deploy-results.jsonl" 2>/dev/null

echo "── 4. образа «был живым» нет (снесён руками) — прежний откат и громкая строка ──"
drop_image "$ID_A"
commit_product "E-mertvyj"
conf "$BUILD_TAGGED" "$MERTVO"
run_deploy
itog "1" "$RC" "4 выкат E — код 1"
itog "да" "$(has "$VYVOD" "ВНИМАНИЕ")" "4 громкая строка: ВНИМАНИЕ"
itog "да" "$(has "$(grep -F 'ВНИМАНИЕ' <<<"$VYVOD")" "был живым")" "4 строка ВНИМАНИЕ называет «был живым»"

echo "── 5. записи «был живым» нет — откат как сейчас (снимок) и громкая строка ──"
rm -f "$LIVE"
mv "$STAND/zhurnal/deploy-results.jsonl" "$STAND/zhurnal/deploy-results.ubran2" 2>/dev/null
commit_product "F-mertvyj"
conf "$BUILD_TAGGED" "$MERTVO"
printf 'proba-api:latest sha256:snimok\n' >> "$STATE"
run_deploy
itog "1" "$RC" "5 выкат F — код 1"
itog "sha256:snimok" "$(id_of proba-api:latest)" "5 откат как сейчас: :latest — снимок до выката"
itog "да" "$(has "$VYVOD" "откат на снимок")" "5 сказано прежнее: откат на снимок"
itog "да" "$(has "$(grep -F 'ВНИМАНИЕ' <<<"$VYVOD")" "был живым")" "5 громкая строка ВНИМАНИЕ: записи «был живым» нет"
itog "нет" "$([ -f "$LIVE" ] && echo да || echo нет)" "5 красный выкат файл «был живым» не создал"

echo "── 5б. STATE_DIR агенту открыт — прежний файл: откат читает его, писатель пишет туда же ──"
# Копия, где STATE_DIR агента, писала файл туда. Место выбирается каталогом: читать прежний, а
# писать новый — значит расщепить состояние (следующий откат взял бы устаревшую запись).
printf 'proba-api:staryj-zhivoj sha256:staryj\n' >> "$STATE"
chmod 755 "$STAND/state"
printf '{"тег": "deploy-staryj", "sha": "0123456789ab", "образы": {"proba-api": "sha256:staryj"}}\n' > "$OLD_LIVE"
commit_product "H-mertvyj"
conf "$BUILD_TAGGED" "$MERTVO"
run_deploy
itog "1" "$RC" "5б выкат H — код 1"
itog "sha256:staryj" "$(id_of proba-api:latest)" "5б откат на образ из прежнего файла «был живым»"
commit_product "I-zhivoj"
conf "$BUILD_TAGGED" "$ZHIVO"
run_deploy
itog "0" "$RC" "5б выкат I — код 0"
itog "$(head12)" "$(LIVE="$OLD_LIVE" live_field sha)" "5б зелёный выкат записал «был живым» в прежний \$STATE_DIR"
itog "нет" "$([ -f "$LIVE" ] && echo да || echo нет)" "5б в agent-state ничего не легло: состояние не расщеплено"
rm -f "$OLD_LIVE"
chmod 555 "$STAND/state"

echo "── 5в. agent-state открыт группе панели — запись отказана с путём ──"
# panel-state — 2770 agent:harness-panel без sticky: группа подменила бы файл и выбрала цель отката.
mkdir -p -m 700 "$(dirname "$LIVE")"
chmod 770 "$(dirname "$LIVE")"
commit_product "J-zhivoj"
conf "$BUILD_TAGGED" "$ZHIVO"
run_deploy
itog "0" "$RC" "5в выкат J жив — сбой записи выкат не валит"
itog "нет" "$([ -f "$LIVE" ] && echo да || echo нет)" "5в в открытый группе каталог запись не легла"
itog "да" "$(has "$VYVOD" "$(dirname "$LIVE")")" "5в отказ называет путь каталога"
chmod 700 "$(dirname "$LIVE")"

echo "── 6. сторож: rmi образа «был живым» — отказ, чужого — пропуск ──"
GS="$STAND/storozh"
mkdir -p "$GS/state" "$GS/log"
printf 'PROJECT_DIR="%s"\nLOG_DIR="%s/log"\nSTATE_DIR="%s/state"\n' "$HARNESS" "$GS" "$GS" > "$GS/install.conf"
: > "$GS/harness.conf"
LIVE_ID="$(printf 'zhivoj' | sha256sum | cut -c1-64)"
OTHER_ID="$(printf 'chuzhoj' | sha256sum | cut -c1-64)"
printf '{"тег": "deploy-20261212-120000", "sha": "abcdef012345", "образы": {"proba-api": "sha256:%s"}}\n' \
    "$LIVE_ID" > "$GS/state/deploy-live.json"
guard_rc() {  # $1 = команда → код сторожа (2 — отказ)
    jq -cn --arg c "$1" '{tool_name: "Bash", tool_input: {command: $c}, session_id: "proba-p15"}' \
        | (cd "$GS" && HARNESS_INSTALL_CONF="$GS/install.conf" HARNESS_CONF="$GS/harness.conf" \
           HARNESS_GUARD_NOLOG=1 python3 "$GUARD" >/dev/null 2>&1)
    echo $?
}
itog "2" "$(guard_rc "docker rmi sha256:$LIVE_ID")" "6 docker rmi sha256:<id «был живым»> — отказ"
itog "2" "$(guard_rc "docker rmi -f $LIVE_ID")" "6 docker rmi -f <id без префикса> — отказ"
itog "2" "$(guard_rc "docker rmi ${LIVE_ID:0:12}")" "6 docker rmi <короткий id, 12 знаков> — отказ"
itog "2" "$(guard_rc "docker image rm proba-api:abcdef012345")" "6 docker image rm <образ>:<sha12 «был живым»> — отказ"
itog "2" "$(guard_rc "true && docker image rm --force sha256:$LIVE_ID")" "6 звено составной команды — отказ"
itog "2" "$(guard_rc "docker image prune -a -f")" "6 prune -a по-прежнему отказ"
itog "0" "$(guard_rc "docker rmi sha256:$OTHER_ID")" "6 чужой образ по id — пропуск (сторож не глух ко всем rmi)"
itog "0" "$(guard_rc "docker rmi proba-api:111111111111")" "6 чужой тег того же образа — пропуск"
itog "0" "$(guard_rc "docker image prune -f")" "6 висячие без -a — пропуск"
printf '{"образы": ["не", "словарь"]' > "$GS/state/deploy-live.json"
itog "0" "$(guard_rc "docker rmi sha256:$LIVE_ID")" "6 файл «был живым» битый — сторож молчит, не падает"
rm -f "$GS/state/deploy-live.json"
itog "0" "$(guard_rc "docker rmi sha256:$LIVE_ID")" "6 файла «был живым» нет — тот же id не судится выдуманным"
# Новое место — каталог агента: сторож обязан судить его, иначе защита живого образа пропала бы
# с первым же выкатом после переноса. Прежний файл рядом (чужой id) — новый главнее.
mkdir -p -m 700 "$GS/state/panel-state/agent-state"
printf '{"тег": "deploy-20261212-120000", "sha": "abcdef012345", "образы": {"proba-api": "sha256:%s"}}\n' \
    "$LIVE_ID" > "$GS/state/panel-state/agent-state/deploy-live.json"
printf '{"тег": "deploy-staryj", "sha": "111111111111", "образы": {"proba-api": "sha256:%s"}}\n' \
    "$OTHER_ID" > "$GS/state/deploy-live.json"
chmod 555 "$GS/state"
itog "2" "$(guard_rc "docker rmi sha256:$LIVE_ID")" "6 STATE_DIR только на чтение — сторож судит agent-state: отказ"
itog "0" "$(guard_rc "docker rmi sha256:$OTHER_ID")" "6 STATE_DIR только на чтение — прежний файл в нём не судится"
chmod 755 "$GS/state"
itog "2" "$(guard_rc "docker rmi sha256:$OTHER_ID")" "6 STATE_DIR агенту открыт — сторож судит прежний файл"

echo "── 7. писатель один: только deploy.sh после зелёного health ──"
# Кто упоминает файл «был живым»: носитель (deploy.sh, lib/door_stages_rollback.sh), читатели — сторож и уборка docker,
# паспорт; пробы, документы и карточки — не код. Пустой список — провал: нечего судить.
# Судятся файлы кода: реестры проб и механизмов называют имена законно, __pycache__ — не исходник.
not_code='(^|/)test_[^/]*$|\.md$|^harness/config/(probe-mutations|mechanisms)\.yaml$'
mapfile -t mentions < <(grep -rlE --exclude-dir=__pycache__ 'deploy-live\.json|DEPLOY_LIVE_FILE' "$ROOT/scripts" "$ROOT/harness" 2>/dev/null \
    | sed "s|^$ROOT/||" | grep -vE "$not_code" | sort)
itog "да" "$([ "${#mentions[@]}" -gt 0 ] && echo да || echo нет)" "7 носитель файла «был живым» найден разбором (не пусто)"
stray=()
for f in ${mentions[@]+"${mentions[@]}"}; do
    case "$f" in
        scripts/deploy.sh|scripts/lib/door_stages_rollback.sh|scripts/hooks/guard_bash.py|scripts/docker-sweep.py|harness/config/harness.conf) ;;
        *) stray+=("$f") ;;
    esac
done
itog "" "${stray[*]:-}" "7 других файлов с «был живым» нет"
# Запись — функция mark_live_images: определена в lib/door_stages_rollback.sh, зовётся только из deploy.sh, один раз.
calls_lib=$(grep -cE '^[[:space:]]*[^#]*\bmark_live_images\b' "$ROOT/scripts/lib/door_stages_rollback.sh" 2>/dev/null || true)
itog "1" "${calls_lib:-0}" "7 lib/door_stages_rollback.sh: mark_live_images только определена (одно упоминание)"
calls_deploy=$(grep -cE '^[[:space:]]*mark_live_images\b' "$ROOT/scripts/deploy.sh" || true)
itog "1" "${calls_deploy:-0}" "7 deploy.sh зовёт mark_live_images ровно один раз"
# Запись — после смоука (последний шаг, что может откатить), перед итогом ok: «был живым» — выкат, прошедший всё.
in_green=$(awk '/^prod_smoke$/ { g = 1; next } g && /^[[:space:]]*mark_live_images([^[:alnum:]_]|$)/ { m = 1; next }
               m && /^record_result ok/ { print "да"; exit }' "$ROOT/scripts/deploy.sh")
itog "да" "${in_green:-нет}" "7 вызов стоит после смоука и перед итогом ok"
other_writers=$(grep -rlE --exclude-dir=__pycache__ '\bmark_live_images\b' "$ROOT/scripts" "$ROOT/harness" 2>/dev/null | sed "s|^$ROOT/||" \
    | grep -vE "$not_code|^scripts/deploy\.sh$|^scripts/lib/door_stages_rollback\.sh$" | tr '\n' ' ')
itog "" "${other_writers% }" "7 mark_live_images не зовёт никто, кроме deploy.sh"

printf '\nБЫЛ-ЖИВЫМ: путей %d, неудач %d\n' "$paths" "$fails"
[ "$fails" -eq 0 ]
