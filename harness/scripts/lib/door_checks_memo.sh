# shellcheck shell=bash
# door_checks_memo.sh — часть тестового этапа двери (door_checks.sh): память зелёных шагов: ключ набора по входам, хэш шага, день полного прогона.
# Сама не запускается: её подключает door_checks.sh.

# Память зелёных шагов: те же входы набора (DCHK_SUITE_KEY) и те же шаги не
# гоняются заново — зелёное по неизменному коду уже доказано, повтор тратит часы.
# Берётся она набором целиком: контейнер каждый раз новый, и шаг из памяти не оставил бы
# следующему своего следа (миграции, сборка). Пропуск отдельных шагов — только по полю набора
# independent_steps. Пустой ключ или DEPLOY_CHECK_MEMO=0 — памяти нет. Запись несёт ключ набора
# целиком: имя файла — лишь его начало. Помнится только passed; failed и error заново проверяются.
dchk_memo_file() {
    [ -n "$DCHK_SUITE_KEY" ] && [ "${DEPLOY_CHECK_MEMO:-1}" != 0 ] || return 1
    printf '%s/memo-%s.jsonl' "$DCHK_LOG_ROOT" "${DCHK_SUITE_KEY:0:12}"
}

# Ключ набора — его входы, а не всё дерево коммита: правка одного файла соседней службы
# не повод гнать зелёный тяжёлый набор заново. Входы —
# поле paths набора и его manifests в коммите DCHK_SHA; без paths — всё дерево
# (DCHK_MEMO_KEY). Образ — по id, не по имени: тег base переставляют, имя то же.
# DCHK_MEMO_KEY пуст, id образа не узнан, список входов пуст или не разобран, входа нет в коммите —
# ключа нет, памяти нет: иначе ключ не менялся бы с кодом, и зелёное стало бы вечным.
#
# Ссылки под входом: объект git у ссылки — её текст, а набор читает цель. В ключ идёт объект цели; цель вне
# дерева, оборванная или сама со ссылками внутри — ключа нет: её содержимое по коммиту не узнать одним
# объектом.
dchk_link_targets() {  # $1 = вход → «ссылка объект» построчно; код 1 — цель не узнана
    local link target
    while IFS= read -r -d '' link; do
        target=$(git -C "$PRODUCT_REPO" cat-file --batch-check='%(objectname)' --follow-symlinks <<<"$DCHK_SHA:$link" 2>/dev/null) || return 1
        [[ $target =~ ^[0-9a-f]+$ ]] || return 1
        ! grep -q '^120000' <<<"$(git -c core.quotepath=false -C "$PRODUCT_REPO" ls-tree -r "$target" 2>/dev/null)" || return 1
        printf '%s %s\n' "$link" "$target"
    done < <(git -C "$PRODUCT_REPO" ls-tree -r -z --full-tree "$DCHK_SHA" -- "$1" | sed -zn 's/^120000 [^\t]*\t//p')
}

dchk_suite_key() {  # $1 = JSON набора → ключ или пусто
    local id paths path object links inputs=""
    [ -n "${DCHK_MEMO_KEY:-}" ] || return 0
    id=$(docker image inspect -f '{{.Id}}' "$DCHK_IMG" 2>/dev/null </dev/null 6>&-) && [ -n "$id" ] || return 0
    if jq -e 'has("paths")' <<<"$1" >/dev/null; then
        paths=$(jq -r '.paths + .manifests | unique[]' <<<"$1" 2>/dev/null) && [ -n "$paths" ] || return 0
        while IFS= read -r path; do
            object=$(git -C "$PRODUCT_REPO" rev-parse -q --verify "$DCHK_SHA:$path" 2>/dev/null) || return 0
            links=$(dchk_link_targets "$path") || return 0
            inputs+="$path $object"$'\n'"$links"$'\n'
        done <<<"$paths"
    else
        inputs="дерево $DCHK_MEMO_KEY"$'\n'
    fi
    printf 'образ %s\n%s' "$id" "$inputs" | sha256sum | cut -c1-32
}

# Хэш шага n несёт все шаги набора с первого по n-й: зелёное n-го доказано после них. С ними —
# образ, установка, стенд, порог повтора (зелёное со второго раза — не зелёное без повтора), место
# исполнения и ключи харнеса, под которыми шаг шёл: любое отличие — другая проверка.
dchk_step_hash() {  # $1 = JSON набора, $2 = номер шага → хэш шага в образе DCHK_IMG
    local place=здесь
    ! dchk_api_wanted "$(jq -r .name <<<"$1")" || place=второй-сервер
    jq -cSn --argjson s "$1" --argjson n "$2" --arg i "$DCHK_IMG" --arg u "$DCHK_UID" --arg place "$place" \
        --arg retry "${STACK_CHECK_RETRY_FAILED:-0}" \
        --arg si "${STACK_STAND_IMAGES:-}" --arg sp "${STACK_STAND_PG:-}" --arg pf "${STACK_STAND_ENV_PREFIX:-}" \
        '[$i, $s.install, ($s.stand // "none"), $u, $si, $sp, $pf, $place, ($s.retry_failed // $retry | tostring),
          ($s.independent_steps // false), ($s.steps[:$n] | map([.dir, .cmd, (.env // {}), .parts]))]' \
        | sha256sum | cut -c1-32
}

# «ts<TAB>лог» зелёного шага из памяти или код 1.
dchk_memo_find() {  # $1 = набор, $2 = номер шага, $3 = хэш шага
    local f hit
    [ "$DCHK_MEMO_STEPS" = true ] || return 1
    f=$(dchk_memo_file) && [ -f "$f" ] || return 1
    hit=$(jq -r --arg k "$DCHK_SUITE_KEY" --arg s "$1" --argjson n "$2" --arg h "$3" \
        'select(.key == $k and .suite == $s and .step == $n and .step_hash == $h) | "\(.ts)\t\(.log)"' "$f" 2>/dev/null | tail -1)
    [ -n "$hit" ] && printf '%s' "$hit"
}

dchk_memo_all() {  # $1 = JSON набора: все шаги набора в памяти?
    local n name total
    name=$(jq -r .name <<<"$1"); total=$(jq '.steps | length' <<<"$1")
    for ((n = 1; n <= total; n++)); do
        dchk_memo_find "$name" "$n" "$(dchk_step_hash "$1" "$n")" >/dev/null || return 1
    done
}

# Запись сразу после зелёного шага: обрыв следующего шага её не теряет.
dchk_memo_put() {  # $1 = набор, $2 = номер шага, $3 = хэш шага, $4 = лог, $5 = секунд
    local f
    f=$(dchk_memo_file) || return 0
    jq -cn --arg k "$DCHK_SUITE_KEY" --arg s "$1" --argjson n "$2" --arg h "$3" --arg ts "$(date '+%F %T')" --arg l "$4" --argjson sec "$5" \
        '{key: $k, suite: $s, step: $n, step_hash: $h, ts: $ts, seconds: $sec, log: $l}' >> "$f"
}

# День последнего полного прогона. Продукт, который сам выбирает пробы, при полном прогоне печатает
# строку «@@dchk full»; день (UTC) последнего зелёного хранит дверь и подаёт шагам в DCHK_LAST_FULL, а
# срок следующего считает продукт. Шаги из памяти могли идти выбором: такой прогон дня не двигает.
# В хэш шага день не входит, иначе каждый новый полный прогон обесценивал бы память о том же коде.
# DEPLOY_CHECK_FULL_DIR — общее место дня для прогонов с разными каталогами журналов (выкат и ночь).
dchk_full_file() { printf '%s/last-full-%s' "${DEPLOY_CHECK_FULL_DIR:-$DCHK_LOG_ROOT}" "$1"; }

# День из будущего отложил бы полный прогон навсегда, поэтому он — такой же битый.
dchk_full_load() {  # $1 = набор → DCHK_LAST_FULL
    local file day=""
    DCHK_LAST_FULL=""
    file=$(dchk_full_file "$1")
    [ -e "$file" ] || return 0
    IFS= read -r -n 11 day 2>/dev/null < "$file" || true
    if [[ $day =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] && [ "$(date -ud "$day" +%F 2>/dev/null)" = "$day" ] \
        && [[ ! $day > $(date -u +%F) ]]; then
        DCHK_LAST_FULL=$day
    else
        say "набор $1: день последнего полного прогона не разобран ($file) — шагам не подан"
    fi
}

dchk_full_put() {  # $1 = набор, $2 = лог
    local file
    [ "$DCHK_RESULT" = passed ] && [ "$DCHK_REMEMBERED" = "[]" ] && grep -aqx '@@dchk full' "$2" || return 0
    file=$(dchk_full_file "$1")
    { mkdir -p "$(dirname "$file")" && date -u +%F > "$file"; } 2>/dev/null \
        || say "набор $1: день полного прогона не записан ($file)"
}

# ── Части шага (parts), флейк, память, диск ───────────────────────────────────

DOOR_PARTS_READ+=" checks_memo"   # последняя строка части: её ждёт door_parts_whole
