# shellcheck shell=bash
# door_stages_journal.sh — часть этапов выката (door_stages.sh): тег, журналы выкатов и итогов, этапы по времени, выход скрипта.
# Сама не запускается: её подключает door_stages.sh.

# Тег выката: каждая выкатка адресуема. Тег обязателен и ставится на DEPLOY_SHA явно,
# а не на HEAD. Рядом пишется журнал выкатов: по нему гасится кнопка «Да» (тег сессия
# удалила бы одной командой, журнал охраняет сторож). Не встал тег или запись — выкат
# отменён до продвижения в прод, ловушка вернёт текстовое «да». Имя тега даёт name_release_tag
# раньше: дамп базы лежит в каталоге с этим именем и снимается до тега.
name_release_tag() { TAG="deploy-$(date +%Y%m%d-%H%M%S)"; }

tag_and_release() {
    if [ -z "$DEPLOY_SHA" ]; then
        say "репозиторий не инициализирован — тег пропущен"
        return 0
    fi
    git -C "$PRODUCT_TREE" -c user.name=harness-deploy -c user.email=deploy@localhost \
        tag -a "$TAG" -m "выкат $TAG" "$DEPLOY_SHA" \
        || { say "ОШИБКА: тег $TAG не поставлен — выкат отменён до продвижения в прод"; exit 1; }
    local release_log="${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-releases.jsonl"
    HARNESS_TASK=- HARNESS_LOG_DIR="${HARNESS_LOG_DIR:-$LOG_DIR}" harness_event deploy-releases scripts/deploy.sh \
        deploy.release ok "цель=$DEPLOY_SHA $(readlink -f "$PRODUCT_TREE")" "тег=$TAG"
    # harness_event всегда код 0: что запись легла, видно только по самой строке. Без трубы
    # в grep -q: под pipefail SIGPIPE писателя отменял бы выкат при записи на месте.
    [[ "$(tail -n 1 "$release_log" 2>/dev/null)" == *"\"$TAG\""* ]] \
        || { say "ОШИБКА: запись в журнал выкатов не сделана — выкат отменён до продвижения в прод"; exit 1; }
    say "тег: $TAG"
    # С этой минуты у выката есть адрес, и любой выход без записанного итога — провал (door_on_exit).
    RESULT_ARMED=1
}

# Итог выката — строка deploy-results.jsonl: по ней откат находит последний ЖИВОЙ выкат.
# Живой итог начинается со слова «выкачено»; провал и авария — своими словами, иначе
# откат поднял бы образ, которого на проде живым не было. sha пишется 12 знаками — как тег
# образа :<sha12>. Образы выката пишутся id: тег :<sha12> повторная сборка того же sha перезаписывает, id — нет.
# Ключ sha256 писатель оставляет нетронутым (хэш, не секрет), поэтому id идут им, списком в
# порядке образов, а имена образов — рядом.
RESULT_DONE=0
RESULT_ARMED=0
IMAGES_PROMOTED=0   # :latest указывает на образы выката, а откат ещё не брался
SERVICES_RELEASED=0 # пересоздание служб начиналось, при обрыве им нужен подъём отката; ставит release_services
record_result() {  # $1 = ok|error, $2 = итог словами
    local images=() result_log="${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-results.jsonl"
    # Итог посреди этапа (оговорка прокси, авария отката, сигнал): время с прошлой отметки — этому
    # этапу, иначе оно не достаётся никому и сумма этапов врёт о стене.
    [ -n "${STAGE_US[M]:-}" ] || stage_done "$(stage_after "$STAGE_LAST")"
    RESULT_DONE=1
    [ -z "${IMAGE_IDS:-}" ] || images=("образы=$STACK_IMAGES" --json "$(image_ids_json)")
    HARNESS_TASK=- HARNESS_LOG_DIR="${HARNESS_LOG_DIR:-$LOG_DIR}" harness_event deploy-results scripts/deploy.sh \
        deploy.result "$1" "тег=$TAG" "sha=${DEPLOY_SHA:0:12}" "итог=$2" ${images[@]+"${images[@]}"} \
        --json "$(result_notes_json)"
    # Код harness_event всегда 0 — запись видна только по строке. Стек уже живой (или уже откачен):
    # потерянная строка ничего не отменяет, но откат по журналу этого выката не найдёт.
    [[ "$(tail -n 1 "$result_log" 2>/dev/null)" == *"\"$TAG\""* ]] \
        || say "ОШИБКА: итог выката не записан: в $result_log нет строки $TAG ($1: $2) — откат этот выкат не увидит; почини запись журнала (место, права)"
}

# Заметки итога (N): длительности этапов, коммиты диапазона, наборы. Пишутся и в провал: по ним
# видно, на каком этапе ушло время. Этап, до которого выкат не дошёл, — 0.
STAGE_NAMES="S X B T D G K R P M"
declare -A STAGE_US=()
STAGE_MARK=${EPOCHREALTIME/[.,]/}   # отсчёт идёт от подключения библиотеки: конфиг до неё грузится быстро
SUITES_NOTE="0 из 0"

# Время с прошлой отметки (или со старта) уходит этапу $1: сумма этапов равна стене прохода,
# а шаги между этапами (проверка HEAD, замки) достаются ближайшему следующему.
STAGE_LAST=""   # последний закрытый этап: итог, записанный посреди этапа, закрывает следующий
stage_done() {  # $1 = буква этапа
    local now=${EPOCHREALTIME/[.,]/}
    STAGE_US[$1]=$(( ${STAGE_US[$1]:-0} + now - STAGE_MARK ))
    STAGE_MARK=$now
    STAGE_LAST=$1
}

stage_after() {  # $1 = буква этапа или пусто → следующая буква (после M — M)
    local name prev=""
    for name in $STAGE_NAMES; do
        [ "$prev" != "$1" ] || { printf '%s' "$name"; return 0; }
        prev=$name
    done
    printf 'M'
}

stage_seconds() {  # $1 = буква → «секунды.сотые»
    local us=${STAGE_US[$1]:-0}
    printf '%d.%02d' $((us / 1000000)) $((us % 1000000 / 10000))
}

stages_json() {
    local name json=""
    for name in $STAGE_NAMES; do json="$json\"$name\":$(stage_seconds "$name"),"; done
    printf '{%s}' "${json%,}"
}

stages_words() {
    local name words=""
    for name in $STAGE_NAMES; do words="$words${words:+, }$name $(stage_seconds "$name") с"; done
    printf '%s' "$words"
}

# Коммиты «<sha12> <тема>» диапазона «живой выкат..sha»; диапазона нет — история до sha. Потолок
# строк: первый выкат на длинной истории не должен раздувать запись журнала. Бюджет — в байтах:
# строку длиннее 16 КБ писатель (events.py) режет до коротких полей, и с ней пропадают id образов,
# по которым идёт откат; кириллическая тема — два байта на знак. 8 КБ оставляют место 41 id образа.
RESULT_COMMITS_MAX_BYTES=8192
commits_json() {
    [ -n "${DEPLOY_SHA:-}" ] || { printf '[]'; return 0; }
    git -C "$PRODUCT_TREE" log --max-count=200 --abbrev=12 --format='%h %s' \
        "${RANGE_BASE:+$RANGE_BASE..}$DEPLOY_SHA" 2>/dev/null \
        | jq -Rcn --argjson budget "$RESULT_COMMITS_MAX_BYTES" '
            reduce inputs as $c ({kept: [], bytes: 0, more: 0};
                ($c | utf8bytelength) as $n
                | if .more == 0 and .bytes + $n <= $budget then .kept += [$c] | .bytes += $n else .more += 1 end)
            | .kept + (if .more > 0 then ["и ещё \(.more)"] else [] end)'
}

result_notes_json() {
    jq -cn --argjson stages "$(stages_json)" --argjson commits "$(commits_json)" --arg suites "$SUITES_NOTE" \
        '{"этапы": $stages, "коммиты": $commits, "наборы": $suites}'
}

image_ids_json() {
    local id json=""
    for id in $IMAGE_IDS; do json="$json\"${id#sha256:}\","; done
    printf '{"sha256":[%s]}' "${json%,}"
}

# Выход скрипта: выкат оборвался раньше, чем сказал итог сам (упала сборка, дамп, миграции) —
# итог пишется провалом; дерево продукта возвращается туда, где стояло до предмета. Шаг, шедший
# в момент сигнала, снимается: служба-потомок не должна пережить дверь и её итог.
door_on_exit() {
    local rc=$?
    if [ -n "$DOOR_STEP_PID" ]; then
        kill -TERM "$DOOR_STEP_PID" 2>/dev/null || true
        wait "$DOOR_STEP_PID" 2>/dev/null || true
        rm -f "$DOOR_STEP_OUT"
    fi
    if [ "$RESULT_DONE" = 0 ] && [ "$IMAGES_PROMOTED" = 1 ]; then
        restore_images || true
        [ "$SERVICES_RELEASED" = 0 ] || raise_restored_services
        name_db_restore
    fi
    if [ "$RESULT_ARMED" = 1 ] && [ "$RESULT_DONE" = 0 ]; then
        record_result error "ВЫКАТ ПРОВАЛЕН: остановлен кодом $rc до конца (причина — в $DEPLOY_LOG)"
    fi
    restore_tree "$rc"
    return 0
}

# Обрыв после пересоздания служб: :latest уже возвращён, а службы стоят на образах выката. Подъём
# отката ставит их на возвращённое; нет команды или она упала — сказать, где что стоит.
raise_restored_services() {
    if [ -n "${STACK_UP_CMD:-}" ] && door_step rollback "$STACK_UP_CMD"; then
        say "подъём отката после обрыва: службы подняты на ${ROLLED_TO:-прошлом :latest}"
        if health_ok rollback; then
            say "живость подтверждена"
        else
            say "живость НЕ подтверждена — разбирать"
        fi
        return 0
    fi
    [ -z "${STACK_UP_CMD:-}" ] || door_show_out
    say "ВНИМАНИЕ: службы на :$IMAGE_SHA12, :latest на ${ROLLED_TO:-<нечего вернуть>} — подними STACK_UP_CMD руками"
}

# Последний живой выкат из журнала итогов: «<тег> <sha12> <адрес образа>…» — по адресу на каждый
# образ STACK_IMAGES (id из строки итога, «-» — у строки, писанной до id). Пусто — живых итогов нет.
last_live_release() {
    python3 -I - "${HARNESS_LOG_DIR:-$LOG_DIR}/deploy-results.jsonl" "${STACK_IMAGES:-}" <<'PY'
import json, sys
last = ""
wanted = sys.argv[2].split()
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        for line in fh:
            try:
                data = json.loads(line).get("data")
            except ValueError:
                continue
            if not isinstance(data, dict) or not str(data.get("итог", "")).startswith("выкачено"):
                continue
            if data.get("тег") and len(str(data.get("sha", ""))) >= 12:
                ids = dict(zip(str(data.get("образы", "")).split(), data.get("sha256") or []))
                refs = " ".join(("sha256:" + ids[name]) if name in ids else "-" for name in wanted)
                last = f'{data["тег"]} {str(data["sha"])[:12]} {refs}'
except OSError:
    pass
print(last)
PY
}

DOOR_PARTS_READ+=" stages_journal"   # последняя строка части: её ждёт door_parts_whole
