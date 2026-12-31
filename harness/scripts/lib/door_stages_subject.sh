# shellcheck shell=bash
# door_stages_subject.sh — часть этапов выката (door_stages.sh): дамп одной командой, docker, локи, выбор предмета выката и пуш.
# Сама не запускается: её подключает door_stages.sh.

snapshot_db() {
    local dst="$1"
    if [ -z "${STACK_DB_DUMP_CMD:-}" ]; then
        say "STACK_DB_DUMP_CMD пуст — дампа базы нет; заполни в harness.conf (И-1)"
        return 2
    fi
    # Дамп несёт данные покупателей: читать его вправе только владелец файла. pipefail: иначе код
    # трубы «дамп | gzip» — код gzip, и упавший дамп сошёл бы за снятый.
    if ! (umask 077; mkdir -p "$(dirname "$dst")" && bash -o pipefail -c "$STACK_DB_DUMP_CMD" > "$dst" 2>>"$DEPLOY_LOG"); then
        say "команда дампа упала — файл $dst негоден"
        return 1
    fi
    local size kind
    size=$(stat -c %s "$dst" 2>/dev/null || echo 0)
    if [ "$size" -lt "$DUMP_MIN" ]; then
        say "дамп мал: $size байт при пороге $DUMP_MIN — считаю несостоявшимся"
        return 1
    fi
    kind=$(dump_kind "$dst")
    if [ -z "$kind" ]; then
        say "дамп базы снят: $dst ($size байт; вид не опознан — судился только размер, конец дампа не проверен)"
        return 0
    fi
    if ! dump_complete "$dst"; then
        say "дамп оборван: вид $kind, $size байт, конца дампа нет — файл $dst негоден"
        return 1
    fi
    say "дамп базы снят: $dst ($size байт, вид $kind, конец на месте)"
    return 0
}

# Ключи передаются в одинарных кавычках POSIX: sg исполняет строку через
# /bin/sh (dash), а `printf %q` в локали C даёт $'\320…', которого dash не знает.
sh_quote() { printf "'%s' " "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }

# Docker доступен? Снимок и откат зовут docker сами. Сессия, начатая до вступления
# пользователя в группу docker, сокета не видит, а `docker image inspect` без доступа
# неотличим от «образа нет»: выкат шёл бы дальше со словами «первый выкат —
# откатываться не на что». Член группы по /etc/group перезапускается под
# `sg docker` — один раз (DEPLOY_UNDER_SG), иначе отказ словами до ворот.
# Ключи скрипта ($@) нужны перезапуску и тексту отказа: передаются доводами.
ensure_docker() {
    if [ -n "${STACK_IMAGES:-}${STACK_CHECKS_FILE:-}" ] && ! docker version >/dev/null 2>&1; then
        if [ -z "${DEPLOY_UNDER_SG:-}" ] && command -v sg >/dev/null 2>&1 \
           && [[ ",$(getent group docker | cut -d: -f4)," == *",$(id -un),"* ]]; then
            say "docker не виден этой сессии, а в группе docker пользователь есть — перезапуск под sg docker"
            export DEPLOY_UNDER_SG=1
            local sg_cmd="" arg
            for arg in bash "$DEPLOY_SELF" "$@"; do sg_cmd="$sg_cmd$(sh_quote "$arg")"; done
            exec sg docker -c "$sg_cmd"
        fi
        say "ОШИБКА: docker недоступен ($(docker version 2>&1 | tail -1 | cut -c1-160)) — снимка, отката и тестов не будет, выкат отменён до ворот; ключи: $*"
        exit 1
    fi
}

# Свой лок ДО ворот, атомарно через flock: в окне «проверил→создал» прошли бы два одновременных
# deploy.sh, и служба легла бы с контейнерами под временными именами. Второй выкат упирается
# сюда, не в гонку. Ворота этот лок видят, но не блокируются
# им: deploy_guard пропускает лок, который держит его собственный предок.
# `exec 8>>` без команды меняет дескрипторы самой оболочки: fd 8 живёт после выхода
# из функции до конца скрипта, и flock снимается сам с его закрытием.
take_deploy_lock() {
    local lock="$LOG_DIR/locks/deploy.lock" holder
    # Открытие с >>, не >: усечение при открытии стёрло бы запись о держателе
    # раньше, чем flock скажет «занято» (та же грабля, что в tg-dispatcher.sh).
    exec 8>> "$lock"
    if ! flock -n 8; then
        holder=$(sed -n 2p "$lock" 2>/dev/null || true)
        say "выкат уже идёт (${holder:-держатель не назвался}) — второй одновременный отменён"
        exit 1
    fi
    printf '%s\nвыкат deploy.sh, начат %s\n' "$$" "$(date -Is)" > "$lock"
    # Лок-файл НЕ удаляется (П-12): flock снимается сам с закрытием fd на выходе,
    # а rm в trap открывал микро-гонку — второй выкат, успевший открыть файл до
    # удаления, держал бы flock на снесённом inode, и третий выкат прошёл бы мимо
    # него по новому файлу. Пустой файл в locks/ дешевле этой гонки.
}

# Замок дерева продукта: от выбора предмета (door_subject переключает дерево) до конца прохода.
# Отдельный файл от deploy.lock: --проверка deploy.lock не берёт, но дерево переключает так же, и
# второй вызов с --ветка сдвинул бы HEAD под идущей сборкой первого. fd 7 живёт до конца скрипта,
# flock снимается с его закрытием; шаги прода fd 7 не наследуют (door_run_limited).
take_tree_lock() {
    local lock="$LOG_DIR/locks/product-tree.lock" holder
    exec 7>> "$lock"
    if ! flock -n 7; then
        holder=$(sed -n 2p "$lock" 2>/dev/null || true)
        say "дерево продукта занято идущим проходом (${holder:-держатель не назвался}) — второй отменён до переключения дерева"
        exit 1
    fi
    printf '%s\nпроход deploy.sh, начат %s\n' "$$" "$(date -Is)" > "$lock"
}

tree_head() { GIT_NO_REPLACE_OBJECTS=1 git -C "$PRODUCT_TREE" rev-parse HEAD 2>/dev/null || true; }

# Вершина ветки $1 в STACK_REMOTE: пусто — ветки там нет; код 1 — хранилище не ответило.
remote_tip() {
    local out
    out=$(git ls-remote "$STACK_REMOTE" "refs/heads/$1") || return 1
    printf '%s\n' "${out%%[[:space:]]*}"
}

# Предмет выката из хранилища продукта: вершина ветки $1 в STACK_REMOTE, а не то, что
# лежит в дереве. STACK_REMOTE пуст → предмет — HEAD дерева. Ставит SUBJ_MAIN —
# вершину STACK_BRANCH на момент выбора предмета: door_ff_ok, door_unmoved и door_push судят
# по ней, что выкат не переписывает чужое. Ветки STACK_BRANCH в хранилище нет — отказ: пуш
# создал бы её молча. Без $2 переключает дерево (checkout --detach; чистоту дерева судит
# deploy.sh до этого) и помнит, куда вернуть его при отказе (TREE_ORIG); с $2 = план читает
# хранилище одним ls-remote: ни fetch, ни перемены дерева.
door_subject() {  # $1 = ветка|пусто, $2 = план|пусто
    local branch="$1" tip
    SUBJ_MAIN=""
    SUBJ_TIP=""
    if [ -z "${STACK_REMOTE:-}" ]; then
        [ -z "$branch" ] || { say "ОШИБКА: --ветка $branch требует STACK_REMOTE (хранилище продукта) в $HARNESS_CONF — выкат отменён до ворот"; exit 1; }
        return 0
    fi
    # Одно дерево: службы прода смотрят в клон двери, и checkout ветки отдал бы им её файлы до «Да».
    [ -z "$branch" ] || separate_prod_tree \
        || { say "ОШИБКА: задай PRODUCT_PATH: --ветка переключила бы дерево прода до «Да» — выкат отменён до ворот"; exit 1; }
    SUBJ_MAIN=$(remote_tip "${STACK_BRANCH:-main}") \
        || { say "ОШИБКА: хранилище $STACK_REMOTE не ответило — выкат отменён до ворот"; exit 1; }
    if [ "${2:-}" != план ]; then
        [ -n "$SUBJ_MAIN" ] || { say "ОШИБКА: ветки ${STACK_BRANCH:-main} (STACK_BRANCH) нет в $STACK_REMOTE — пуш создал бы её молча, выкат отменён до ворот"; exit 1; }
        git fetch -q "$STACK_REMOTE" "refs/heads/${STACK_BRANCH:-main}" 2>/dev/null || true
    fi
    [ -n "$branch" ] || return 0
    tip=$(remote_tip "$branch") \
        || { say "ОШИБКА: хранилище $STACK_REMOTE не ответило — выкат отменён до ворот"; exit 1; }
    [ -n "$tip" ] || { say "ОШИБКА: ветки $branch нет в $STACK_REMOTE — выкат отменён до ворот"; exit 1; }
    SUBJ_TIP="$tip"
    [ "${2:-}" != план ] || return 0
    git fetch -q "$STACK_REMOTE" "refs/heads/$branch" \
        || { say "ОШИБКА: ветка $branch не получена из $STACK_REMOTE — выкат отменён до ворот"; exit 1; }
    TREE_ORIG=$(git symbolic-ref -q --short HEAD || git rev-parse HEAD)
    git checkout -q --detach "$tip" \
        || { say "ОШИБКА: дерево $PRODUCT_TREE не переключено на ${tip:0:8} ($branch) — выкат отменён до ворот"; exit 1; }
}

# Предмет — fast-forward над веткой хранилища (§5.3 п. 4): иначе на проде оказался бы код, которого
# нет в ветке, и следующий выкат ветки молча снял бы его. Отказ до ворот: «Да» не тратится.
door_ff_ok() {
    [ -n "${STACK_REMOTE:-}" ] && [ -n "$DEPLOY_SHA" ] || return 0
    [ "$DEPLOY_SHA" != "$SUBJ_MAIN" ] || return 0
    if ! git merge-base --is-ancestor "$SUBJ_MAIN" "$DEPLOY_SHA" 2>/dev/null; then
        say "ОШИБКА: ${DEPLOY_SHA:0:8} не fast-forward над $STACK_REMOTE/${STACK_BRANCH:-main} (${SUBJ_MAIN:0:8}) — выкат отменён до ворот, ни тега, ни пуша"
        exit 1
    fi
}

# Отказ или проверка не оставляют дерево на чужой ветке: следующий выкат HEAD покатил бы её.
# Выкат, дошедший до конца, дерево оставляет: прод собран и поднят из него.
restore_tree() {  # $1 = код выхода
    [ -n "${TREE_ORIG:-}" ] || return 0
    [ "$CHECK_ONLY" = 1 ] || [ "$1" != 0 ] || return 0
    git -C "$PRODUCT_TREE" checkout -q "$TREE_ORIG" 2>/dev/null \
        || say "ВНИМАНИЕ: дерево $PRODUCT_TREE не возвращено на $TREE_ORIG — верни руками"
}

# Между выбором предмета и пушем: хранилище ушло вперёд или HEAD сдвинулся — пуш не идёт.
# Код 1 — состояние «отказ после дампа, до пуша»: дамп остаётся, тега в хранилище нет.
door_unmoved() {
    [ -n "${STACK_REMOTE:-}" ] || return 0
    local now_main now_head
    now_main=$(remote_tip "${STACK_BRANCH:-main}" || echo "не ответило")
    now_head=$(tree_head)
    if [ "$now_main" != "$SUBJ_MAIN" ] || [ "$now_head" != "$DEPLOY_SHA" ]; then
        say "ОШИБКА: до пуша сдвинулось (${STACK_BRANCH:-main} ${SUBJ_MAIN:0:8} → ${now_main:0:8}, HEAD ${DEPLOY_SHA:0:8} → ${now_head:0:8}) — тега в хранилище нет, дамп остаётся: ${DB_DUMPS[*]:-<дампа нет>}"
        return 1
    fi
}

# Пуш в хранилище продукта — необратим для чужого репозитория, поэтому только здесь: после
# ворот, тега и дампа. Тег — всегда; ветка — без force (fast-forward над STACK_BRANCH судит
# door_ff_ok до ворот): дверь не переписывает чужую историю. Код 1 — пуш отказан, дальше в прод не идём.
door_push() {
    [ -n "${STACK_REMOTE:-}" ] && [ -n "$DEPLOY_SHA" ] || return 0
    local out branch="${STACK_BRANCH:-main}"
    if ! out=$(git push "$STACK_REMOTE" "refs/tags/$TAG" 2>&1); then
        printf '%s\n' "$out" | tee -a "$DEPLOY_LOG"
        say "ОШИБКА: хранилище $STACK_REMOTE отказало в теге $TAG — тег стоит локально на ${DEPLOY_SHA:0:8}, в хранилище его нет; дамп остаётся: ${DB_DUMPS[*]:-<дампа нет>}; ветка не отправлена, миграции и службы не тронуты"
        return 1
    fi
    printf '%s\n' "$out" >> "$DEPLOY_LOG"
    say "тег $TAG отправлен в $STACK_REMOTE"
    [ "$DEPLOY_SHA" != "$SUBJ_MAIN" ] || { say "ветка $branch в $STACK_REMOTE уже на ${DEPLOY_SHA:0:8}"; return 0; }
    if ! out=$(git push "$STACK_REMOTE" "$DEPLOY_SHA:refs/heads/$branch" 2>&1); then
        printf '%s\n' "$out" | tee -a "$DEPLOY_LOG"
        say "ОШИБКА: хранилище $STACK_REMOTE не приняло ветку $branch (тег $TAG в нём уже есть); дамп остаётся: ${DB_DUMPS[*]:-<дампа нет>}; миграции и службы не тронуты"
        return 1
    fi
    printf '%s\n' "$out" >> "$DEPLOY_LOG"
    say "ветка $branch в $STACK_REMOTE продвинута до ${DEPLOY_SHA:0:8} (fast-forward)"
}

DOOR_PARTS_READ+=" stages_subject"   # последняя строка части: её ждёт door_parts_whole
