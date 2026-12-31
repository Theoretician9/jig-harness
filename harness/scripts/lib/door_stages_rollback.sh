# shellcheck shell=bash
# door_stages_rollback.sh — часть этапов выката (door_stages.sh): дампы перед миграцией, живость, откат, расписание продукта и прокси.
# Сама не запускается: её подключает door_stages.sh.

# backup.sh ищется от каталога самого выката, а не от PROJECT_DIR: проект держит его в
# harness/demons (скрипты — в scripts/), пакет — в demons рядом со scripts. Берётся первый
# найденный; не найден — путь проекта, и bash откажет словами «нет такого файла».
backup_script() {
    local c
    for c in "$SCRIPT_DIR/../harness/demons/backup.sh" "$SCRIPT_DIR/../demons/backup.sh"; do
        [ -f "$c" ] && { printf '%s\n' "$c"; return; }
    done
    printf '%s\n' "$SCRIPT_DIR/../harness/demons/backup.sh"
}

# Дампы баз ПЕРЕД миграциями — точка отката схемы (И-1). Базы называют два ключа, и снимается
# каждая из обоих: база, названная только в одном, иначе шла бы в миграцию без копии. Оба пусты —
# продукт без базы; это штатно и говорится вслух. Не снята хоть одна — выкат останавливается.
dump_before_migrations() {
    DB_DUMPS=()
    [ -z "${STACK_DB_DUMP_CMD:-}" ] || dump_by_command
    [ -z "${BACKUP_DBS:-}" ] || dump_listed_dbs
    [ "${#DB_DUMPS[@]}" -gt 0 ] \
        || say "STACK_DB_DUMP_CMD и BACKUP_DBS пусты — дампа базы перед миграциями нет; если у продукта есть база, заполни ключ в harness.conf"
}

# База команды STACK_DB_DUMP_CMD. Вид её дампа любой: неопознанный судит порог размера, а
# backup.sh от баз списка требует маркера конца всегда.
dump_by_command() {
    local dump dump_lock lock_fd why wait_sec="${BACKUP_LOCK_WAIT_SEC:-900}"
    dump="${BACKUP_DIR:-/var/backups/harness}/перед-выкатом-$TAG/база.dump"
    # Лок ночной копии: её уборка при полном диске не должна снять каталог, куда идёт этот дамп.
    dump_lock="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}/backup.lock"
    mkdir -p "$(dirname "$dump_lock")"
    exec {lock_fd}>> "$dump_lock"
    flock -w "$wait_sec" "$lock_fd" || {
        say "ночная копия идёт дольше $wait_sec с ($dump_lock) — дамп базы не снят, выкат остановлен до миграций; повтори, когда копия кончится"
        exit 1
    }
    python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/copy_seal.py" start "$(dirname "$dump")" || true
    if ! why=$(snapshot_db "$dump"); then
        say "дамп базы не снят: база ключа STACK_DB_DUMP_CMD, причина: ${why#*  } — выкат остановлен (И-1): миграции необратимы, откатывать схему было бы нечем"
        exit 1
    fi
    printf '%s\n' "$why"
    python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/copy_seal.py" seal "$(dirname "$dump")" \
        || say "печать на дамп не поставлена — старых дампов он не заменит"
    exec {lock_fd}>&-
    DB_DUMPS+=("$dump")
}

# Базы списка BACKUP_DBS снимает backup.sh (`--базы-в`). Код 0 без дампов — тоже отказ:
# «ноль без файлов» это выкат без копии.
dump_listed_dbs() {
    local dir out name why rc=0 db_count missing=""
    dir="${BACKUP_DIR:-/var/backups/harness}/перед-выкатом/${TAG#deploy-}-$(printf '%.8s' "${DEPLOY_SHA:-$(tree_head)}")"
    db_count=$(db_entries "$BACKUP_DBS" | wc -l)
    say "дампы всех баз: backup.sh --базы-в $dir"
    out=$(bash "$(backup_script)" --базы-в "$dir" 2>&1) || rc=$?
    printf '%s\n' "$out" >> "$DEPLOY_LOG"
    if [ "$rc" != 0 ] || [ "$(find "$dir" -maxdepth 1 -name 'db-*.dump' 2>/dev/null | wc -l)" -lt "$db_count" ]; then
        while IFS=$'\t' read -r name _; do
            [ -f "$dir/db-$name.dump" ] || missing="$missing $name"
        done < <(db_entries "$BACKUP_DBS")
        why=$(printf '%s\n' "$out" | grep -E 'НЕ бэкап|backup: ' | sed 's/^[0-9-]* [0-9:]*  //' | paste -sd';' || true)
        say "дампы баз не сняты:${missing:- файлы есть, но набор не целый (повтор имени в списке или нет печати)}; причина: ${why:-backup.sh вышел кодом $rc без объяснения} (журнал: $DEPLOY_LOG) — выкат остановлен (И-1): миграции необратимы, откатывать схему было бы нечем"
        exit 1
    fi
    say "дампы баз сняты: $dir"
    DB_DUMPS+=("$dir")
}

# Адреса образов последнего живого выката — по одному на образ STACK_IMAGES: id из журнала
# итогов, а у строки, писанной до id, тег :<sha12>. Тег повторная сборка того же sha перезаписывает.
live_targets() {  # $1 = sha12, остальное — id по образам или «-»
    local sha12=$1 img ref
    shift
    for img in $STACK_IMAGES; do
        ref=${1:--}
        [ "$#" -eq 0 ] || shift
        [ "$ref" != - ] || ref="$img:$sha12"
        printf '%s\n' "$ref"
    done
}

# Откат образов и подсказка восстановления — общие для упавших миграций и
# красной живости. Восстановление базы НЕ выполняется: оно необратимо и
# решается владельцем; называются дамп и команда. ROLLED_TO пуст, когда вернуть нечего.
# Три дела по очереди: команда продукта, образ последнего живого выката, снимок :previous.
restore_images() {
    local live live_tag live12 live_refs
    IMAGES_PROMOTED=0
    live=$(last_live_release)
    read -r live_tag live12 live_refs <<<"$live"
    ROLLED_TO="${live_tag:-снимок :previous}"
    if [ -n "${STACK_ROLLBACK_CMD:-}" ]; then
        rollback_by_product_cmd
        return 0
    fi
    if [ -n "${STACK_IMAGES:-}" ] && retag_marked_live; then
        return 0
    fi
    if [ -n "${STACK_IMAGES:-}" ] && [ -n "$live" ] && retag_live_release "$live_tag" "$live12" $live_refs; then
        return 0
    fi
    retag_previous "$live" "$live_tag" "$live12"
}

# Команда продукта откатывает ВМЕСТО ретега, не вместе с ним. Её код не судится: скрипты отката
# при мёртвой живости выходят нулём, ожил ли стек, решает health.
rollback_by_product_cmd() {
    say "откат командой STACK_ROLLBACK_CMD (ретег образов не делается): $STACK_ROLLBACK_CMD"
    door_step rollback "$STACK_ROLLBACK_CMD" \
        || { door_show_out; say "ВНИМАНИЕ: откат вернул ${DOOR_WHY%%:*} — не судится, решит health"; }
}

# Образы последнего живого выката → :latest, по id из журнала итогов. Код 1 — хотя бы одного
# образа нет: откат поднял бы часть стека, и решает снимок.
retag_live_release() {  # $1 = тег выката, $2 = sha12, остальное — адреса образов
    local live_tag=$1 live12=$2 i
    local -a imgs targets
    shift 2
    imgs=(${STACK_IMAGES:-})
    mapfile -t targets < <(live_targets "$live12" "$@")
    images_present "${targets[@]}" || return 1
    say "возвращаю образы последнего живого выката $live_tag (:$live12) → :latest"
    for i in "${!imgs[@]}"; do
        docker tag "${targets[i]}" "${imgs[i]}:latest"
    done
}

# Снимок :previous — это «что лежало в :latest перед сборкой», а не «что было выкачено»:
# на него идём, только когда живого выката с образом нет (первый выкат после обновления).
retag_previous() {  # $1 = строка последнего живого выката|пусто, $2 = его тег, $3 = его sha12
    local why="" img
    if [ -n "${STACK_IMAGES:-}" ]; then
        if [ -z "$1" ]; then
            why="живого выката в журнале итогов нет"
        else
            why="образа живого выката $2 (:$3) нет"
        fi
    fi
    if [ "$ROLLBACK_READY" != 1 ]; then
        say "${why:+$why, }образов :previous нет (снимок не делался) — возвращать нечего"
        ROLLED_TO=""
        return 1
    fi
    say "$why — откат на снимок: возвращаю образы :previous → :latest"
    for img in $STACK_IMAGES; do
        docker image inspect "$img:previous" >/dev/null 2>&1 && docker tag "$img:previous" "$img:latest"
    done
    return 0
}
# ── «был живым»: образы последнего выката с зелёным health ──────────────────
# Файл — состояние, не журнал: журнал итогов не знает выката, который был жив, но не записан.
# Пишет его только mark_live_images, после зелёного health и смоука.
# Место выбирает agent_state_path (config.sh) — то же, что у сторожа: root-овый STATE_DIR копии
# записи не принимал. Писатель и откат берут одно место. Код 1 — agent-state отказан.
LIVE_NAME=deploy-live.json
live_file() {
    if [ -n "${DEPLOY_LIVE_FILE:-}" ]; then printf '%s' "$DEPLOY_LIVE_FILE"; else agent_state_path "$LIVE_NAME"; fi
}

# Записать образы выката как «был живым»: id в порядке STACK_IMAGES; tmp рядом + mv — файл
# целиком старый или целиком новый. Образов нет — писать нечего. Сбой записи не валит выкат:
# под set -e выход отсюда увёл бы живой прод в откат (door_on_exit).
mark_live_images() {
    local file tmp="" json
    [ -n "${STACK_IMAGES:-}" ] && [ -n "${IMAGE_IDS:-}" ] || return 0
    file=$(live_file) || { say "ВНИМАНИЕ: запись «был живым» не легла: каталог $(agent_state_dir) отказан"; return 0; }
    case "$file" in
        "$(agent_state_dir)"/*) make_agent_state_dir ;;
        *) mkdir -p -m 700 "$(dirname "$file")" ;;
    esac && tmp=$(mktemp "$file.XXXXXX") \
        && json=$(jq -cn --arg tag "$TAG" --arg sha "$IMAGE_SHA12" --arg names "$STACK_IMAGES" --arg ids "$IMAGE_IDS" \
        '[$names | split(" ")[] | select(. != "")] as $n | [$ids | split(" ")[] | select(. != "")] as $i
         | {"тег": $tag, "sha": $sha, "образы": ([range(0; $n | length)] | map({($n[.]): $i[.]}) | add)}') \
        && printf '%s\n' "$json" > "$tmp" && mv "$tmp" "$file" || { rm -f "$tmp"; say "ВНИМАНИЕ: запись «был живым» не легла: $file"; return 0; }
    say "записано «был живым»: $TAG (:$IMAGE_SHA12)"
}

# Откат на образы из файла «был живым» → :latest. Код 1 — записи или образа нет: вызывающий идёт
# прежним путём, а громкая строка говорит почему.
retag_marked_live() {
    local file tag img ref i
    local -a imgs refs=()
    file=$(live_file) || file=""
    tag=$(jq -r '.["тег"] // empty' "$file" 2>/dev/null) || tag=""
    if [ -z "$tag" ]; then
        say "ВНИМАНИЕ: записи «был живым» нет ($file) — откат прежним путём"
        return 1
    fi
    imgs=($STACK_IMAGES)
    for img in "${imgs[@]}"; do
        ref=$(jq -r --arg n "$img" '.["образы"][$n] // empty' "$file" 2>/dev/null) || ref=""
        refs+=("${ref:-нет-записи}")
    done
    if ! images_present "${refs[@]}"; then
        say "ВНИМАНИЕ: образа «был живым» $tag нет — откат прежним путём"
        return 1
    fi
    say "возвращаю образы «был живым» $tag → :latest"
    for i in "${!imgs[@]}"; do
        docker tag "${refs[i]}" "${imgs[i]}:latest"
    done
    ROLLED_TO=$tag
}

# Все адреса образов (тег или id) на месте — иначе откат поднял бы часть стека.
images_present() {
    local ref
    for ref in "$@"; do
        docker image inspect "$ref" >/dev/null 2>&1 || return 1
    done
}
# Адреса образов выката по тегу :<sha12> — по одному на образ STACK_IMAGES.
tagged_refs() {
    local img
    for img in ${STACK_IMAGES:-}; do printf '%s:%s\n' "$img" "$IMAGE_SHA12"; done
}
# Откат отвечает фактом: образ STACK_IMAGES вернулся, когда каждый его идущий контейнер прода стоит
# на id цели отката. По id, не по тегу: ретег :latest контейнер не пересоздаёт, имя образа у него
# прежнее. Образ без идущего контейнера (STACK_NOT_DEPLOYED, разовая служба) не судится: счёт от всех
# образов и дал ложное «6 из 41». Цель — :latest после ретега; команда продукта ретега не делает,
# её цель — снимок :previous. Печатает «N M [не вернувшиеся образы]».
rolled_back_count() {
    local id ref image name base img n=0 m=0 missed=""
    local -A target=() state=()
    for img in ${STACK_IMAGES:-}; do
        target[$img]=$(image_id "$img:$([ -n "${STACK_ROLLBACK_CMD:-}" ] && echo previous || echo latest)")
    done
    while read -r id; do
        read -r ref image < <(prod_docker inspect --format '{{.Config.Image}} {{.Image}}' "$id" 2>/dev/null) || continue
        name=${ref%@*}
        base=${name##*/}
        [ "$base" = "${base%:*}" ] || name=${name%:*}
        [ -n "${target[$name]+x}" ] || continue
        if [ -n "${target[$name]}" ] && [ "$image" = "${target[$name]}" ]; then
            state[$name]=${state[$name]:-ok}
        else
            state[$name]=bad
        fi
    done < <(prod_compose ps -q 2>/dev/null)
    for img in ${STACK_IMAGES:-}; do
        [ -n "${state[$img]:-}" ] || continue
        m=$((m + 1))
        if [ "${state[$img]}" = ok ]; then n=$((n + 1)); else missed="$missed $img"; fi
    done
    printf '%s %s%s' "$n" "$m" "$missed"
}
# Где стек после отката — словами для вывода и итога. Код 1 — вернулись не все образы с контейнером.
rollback_words() {
    local n m missed
    read -r n m missed <<<"$(rolled_back_count)"
    if [ "$n" = "$m" ]; then
        printf 'стек на прошлой версии %s' "$ROLLED_TO"
        return 0
    fi
    printf 'откат частичный: %s из %s образов на %s, не вернулись: %s' "$n" "$m" "$ROLLED_TO" "$missed"
    return 1
}
# Выход до миграций, когда :latest уже указывает на новые образы: вернуть образы, назвать
# дамп и команду восстановления, выйти кодом 1. Отсутствие образа для отката выход не
# обрывает: подсказка восстановления базы нужна именно тогда (иначе set -e прячет её).
back_out_build() {
    restore_images || true
    [ -z "$ROLLED_TO" ] || say "ВЫКАТ ПРОВАЛЕН, $(rollback_words)"
    name_db_restore
    exit 1
}
# Подсказка владельца написана про дамп команды: файлы списка называются всегда, каждый — своей
# командой.
name_db_restore() {
    local dump file name admin="${DB_ADMIN_USER:-<DB_ADMIN_USER не задан>}" prefix="восстановление руками (решение владельца)"
    [ -n "${DB_DUMPS[*]:-}" ] || return 0
    say "схема базы НЕ откачена автоматически; дамп до миграций: ${DB_DUMPS[*]}"
    [ -z "${STACK_DB_RESTORE_HINT:-}" ] || say "$prefix: $STACK_DB_RESTORE_HINT"
    for dump in "${DB_DUMPS[@]}"; do
        if [ -d "$dump" ]; then
            for file in "$dump"/db-*.dump; do
                name=$(basename "$file" .dump)
                say "$prefix: $(restore_command "$file" "<пользователь ${name#db-}>" "<база ${name#db-}>")"
            done
        elif [ -z "${STACK_DB_RESTORE_HINT:-}" ]; then
            say "$prefix: $(restore_command "$dump" "$admin" "$admin")"
        fi
    done
}

# Health циклом: попытка каждые 2 с, пока не выйдет потолок DEPLOY_HEALTH_WAIT_SEC (по умолчанию
# 60 с) по часам — счёт попыток зависшую попытку не видел бы. Первая попытка идёт всегда.
# STACK_HEALTH_CMD (код 0 = живо) старше STACK_HEALTH_URL (200 = живо): у
# продукта может не быть одной ручки «служба поднята», а сводная деловая ручка
# откатывала бы образы на уже новой схеме из-за отказа, к выкату не причастного.
# Команда живости идёт как шаги прода — из каталога продукта, от STACK_RUN_AS — под потолком одной
# попытки DEPLOY_HEALTH_ONCE_SEC: принявшая соединение и молчащая команда не вешает дверь. Фаза
# ($1: release | rollback | optional) уходит в команду переменной DEPLOY_HEALTH_PHASE — строгая
# проверка схемы на откате иначе назвала бы живой стек аварией. Вывод шага (DOOR_OUT, DOOR_WHY)
# принадлежит вызывающему: он ещё печатает причину упавшего шага.
health_once() {
    local phase=$1 rc=0 saved_out=$DOOR_OUT saved_why=$DOOR_WHY
    if [ -n "${STACK_HEALTH_CMD:-}" ]; then
        door_run_limited health "$(prod_dir)" "${STACK_RUN_AS:-}" \
            "export DEPLOY_HEALTH_PHASE=$phase && exec timeout -k 2 ${DEPLOY_HEALTH_ONCE_SEC:-10} bash -c $(sh_quote "$STACK_HEALTH_CMD")" || rc=$?
        DOOR_OUT=$saved_out
        DOOR_WHY=$saved_why
        return "$rc"
    fi
    [ "$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "$STACK_HEALTH_URL" || true)" = "200" ]
}
health_ok() {  # $1 фаза: release (по умолчанию) | rollback | optional
    local deadline=$(( SECONDS + ${DEPLOY_HEALTH_WAIT_SEC:-60} ))
    until health_once "${1:-release}"; do
        [ "$SECONDS" -lt "$deadline" ] || return 1
        sleep 2
    done
}

# Живость не подтверждена (или пересоздание служб упало, RELEASE_OK=0): авто-откат на
# прошлый живой выкат и подъём откатанного стека. Всегда кончается `exit 1`: выкат провален, даже
# если откат ожил.
rollback_flow() {
    local words
    [ "$RELEASE_OK" = 0 ] || say "health НЕ поднялся за потолок ${DEPLOY_HEALTH_WAIT_SEC:-60} с"
    if restore_images; then
        if [ -n "${STACK_UP_CMD:-}" ]; then
            door_step rollback "$STACK_UP_CMD" || { door_show_out; say "подъём откатанного стека упал ($DOOR_WHY) — разбирать руками"; }
        else
            say "STACK_UP_CMD пуст — образы возвращены, но стек не перезапущен; заполни в harness.conf"
        fi
        name_db_restore
        if health_ok rollback && words=$(rollback_words); then
            say "откат жив (health 200) — ВЫКАТ ПРОВАЛЕН, $words"
            record_result error "ВЫКАТ ПРОВАЛЕН: живость не подтверждена, откат жив, $words"
        elif [ -n "${words:-}" ]; then
            say "откат жив (health 200), но $words — АВАРИЯ"
            record_result error "АВАРИЯ: живость не подтверждена, $words"
        else
            say "откат НЕ ожил — АВАРИЯ, стек лежит"
            record_result error "АВАРИЯ: живость не подтверждена, откат не ожил, стек лежит"
        fi
    else
        say "отката нет — стек лежит, разбирать руками"
        record_result error "АВАРИЯ: живость не подтверждена, отката нет, стек лежит"
    fi
    exit 1
}

# Расписание продукта ставится выкатом, а не руками при установке (довод — в deploy.sh,
# шаг 7). Не блокирует деплой: без ночных расчётов система работает, просто числа стареют, —
# а вот не поднявшийся стек это авария.
install_product_cron() {
    local cron_dst
    if [ -n "${STACK_CRON_SRC:-}" ] && [ -f "$PRODUCT_TREE/$STACK_CRON_SRC" ]; then
        cron_dst="/etc/cron.d/$(basename "$STACK_CRON_SRC")"
        if sudo -n cp "$PRODUCT_TREE/$STACK_CRON_SRC" "$cron_dst" 2>/dev/null \
           && sudo -n chown root:root "$cron_dst" 2>/dev/null \
           && sudo -n chmod 644 "$cron_dst" 2>/dev/null; then
            say "расписание продукта установлено: $cron_dst"
        else
            say "расписание НЕ установлено (нет прав sudo) — ночные расчёты не пойдут: $cron_dst"
        fi
    elif [ -n "${STACK_CRON_SRC:-}" ]; then
        say "STACK_CRON_SRC=$STACK_CRON_SRC задан, а файла нет — расписание пропущено"
    fi
}

# Reload прокси, если он есть. Упал — стек жив, но сайт может отдавать старое: это оговорка §5.3
# п. 7 с кодом 0, как у фронта и смоука: журнал итогов считает такой выкат живым (от него идут
# откат и диапазон секретов), и код выхода не должен с ним спорить.
reload_proxy() {
    if [ -z "${STACK_PROXY_RELOAD_CMD:-}" ]; then
        say "STACK_PROXY_RELOAD_CMD пуст — прокси не задан (честно пропущено)"
        return 0
    fi
    door_step proxy "$STACK_PROXY_RELOAD_CMD" && say "прокси перечитал конфиг" \
        || { door_show_out; say "reload прокси упал ($DOOR_WHY) — сайт может отдавать старое"
             PUBLIC_SIDE_OK=0
             DEPLOY_CAVEATS="${DEPLOY_CAVEATS:+$DEPLOY_CAVEATS, }reload прокси упал"; }
    # Прежний ответ живости дан до смены прокси и о стеке за новым прокси не говорит.
    health_ok optional || { say "после reload прокси стек не отвечает — иду в откат"; rollback_flow; }
}

DOOR_PARTS_READ+=" stages_rollback"   # последняя строка части: её ждёт door_parts_whole
