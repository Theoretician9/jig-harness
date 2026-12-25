#!/usr/bin/env bash
# shellcheck shell=bash
# Часть сторожа сессий (harness/demons/session-warden.sh) — ворота ротации: флаг ожидания, помощники, перезагрузка.
# Всё, что спрашивают и записывают ДО смены сессии: флаг «ротация ждёт», ворота --rotate-now и
# помощников, перезагрузка сервера в окне ротации, очередь отложенных запусков, уборка портов.

rotation_flag_read() {  # $1 = поле флага → значение (пусто — флага или поля нет)
    jq -r --arg k "$1" '.[$k] // empty' "$ROTATION_FLAG" 2>/dev/null || true
}

# Записать флаг: одна точка записи — CLI scripts/lib/rotation_flag.py (перенос
# полей «с»/«причина»/«принуждена»/«сказано» и атомарная запись — там).
# Ротация с преемником добавляет поля: слово-причина (ROTATE_CAUSE) вместо слов
# в «причине», слова — в «подробно»; роль и её tmux (ROTATE_ROLE); ЧЬЯ сессия во
# флаге (FLAG_FOR_SESSION: у дорабатывающей — её, а не смены, что пишет сейчас);
# FLAG_EXTRA — --successor/--tmux/--ordered/--finishing-since. Без них вызов
# прежний, байт в байт.
rotation_flag_put() {  # $1=этап $2=помощников $3=ждали_сек [$4=принуждена] [$5=сказано epoch]
    local args=(--set --stage "$1" --helpers "$2" --waited "$3")
    [ -z "${4:-}" ] || args+=(--forced "$4")
    [ -z "${5:-}" ] || args+=(--told "$5")
    args+=(--session "${FLAG_FOR_SESSION:-${SHIFT_SESSION_ID:-${SESSION_ID:-}}}")
    if [ -n "${ROTATE_CAUSE:-}" ]; then
        args+=(--reason "$ROTATE_CAUSE" --detail "${REASON:-}")
    else
        args+=(--reason "${REASON:-}")
    fi
    [ -z "${ROTATE_ROLE:-}" ] || args+=(--role "$ROTATE_ROLE" --tmux-role "${ROLE_TMUX:-${TMUX_SESSION:-}}")
    args+=(${FLAG_EXTRA[@]+"${FLAG_EXTRA[@]}"})
    local err
    err=$(HARNESS_PANEL_STATE="$ROTATION_STATE_DIR" python3 "$HARNESS_SCRIPTS/lib/rotation_flag.py" "${args[@]}" 2>&1 >/dev/null) \
        || say "флаг ротации записать не вышло: $ROTATION_FLAG: $(printf %s "$err" | tail -n 1)"
}

# Снимает флаг и метку «принято на ожидании» (диспетчер ставит её, когда
# владельцу сказано «принял в очередь»). Зовётся на каждом пути, где смена
# сменилась или ротация отказана: флаг, о котором забыли, молча запирал бы
# запуски помощников до своего протухания.
rotation_flag_clear() {  # $1 = повод
    [ -e "$ROTATION_FLAG" ] || return 0
    local err clear_args=(--clear) role_tmux="${ROLE_TMUX:-${TMUX_SESSION:-}}"
    [ -z "$role_tmux" ] || [ "$role_tmux" = "${ROTATION_MAIN_SESSION:-$role_tmux}" ] || clear_args+=(--tmux-role "$role_tmux")
    err=$(HARNESS_PANEL_STATE="$ROTATION_STATE_DIR" python3 "$HARNESS_SCRIPTS/lib/rotation_flag.py" "${clear_args[@]}" 2>&1 >/dev/null) \
        || say "флаг ротации снять не вышло: $ROTATION_FLAG: $(printf %s "$err" | tail -n 1)"
    jlog "rotation_flag_cleared" "${SESSION_ID:-?}" "$1: $ROTATION_FLAG"
}

rotate_now_gate() {  # 0 — отвязывать можно; 1 — смена отложена, агенту сказано
    local out="" rc=0 running=0 hung=0 sid="" verdict who
    [ "$ROTATE_OWNER_OVERRIDE" != 1 ] || return 0
    # С преемником помощники ротацию не держат: они доживают в старой сессии (спека 14.15).
    [ "$ROTATE_SUCCESSOR" != 1 ] || return 0
    out=$(python3 "$HARNESS_SCRIPTS/stall-in-log.py" --работа --shift 2>/dev/null) || rc=$?
    # Код 1 — транскрипта смены нет: судить нечем, отвязка идёт как раньше.
    [ "$rc" != 1 ] || return 0
    JUDGE_OUT="$out"
    if [ "$rc" = 0 ]; then
        running=$(judge_field помощников); hung=$(judge_field зависших)
        sid=$(basename "$(judge_field транскрипт)" .jsonl)
    else
        running="?"    # отказ судьи: незнание не разрешение
    fi
    verdict=$(rotation_helpers_verdict "$running" "$hung" 0 "${ROTATE_HELPERS_WAIT_MAX_MIN:-60}" "${ROTATE_HELPERS_TIMEOUT_ACTION:-}") && return 0
    SESSION_ID="$sid" REASON="ротацию запросил агент (--rotate-now)" rotation_flag_put ждёт "$running" 0 1
    who="идут $running помощников ($(judge_helpers_text весть))"
    echo "смена отложена: $who, сменю сам, как закончат; новых помощников не запускай, коммить сам."
    return 1
}
# Смену уже ведёт другой прогон? Тогда он ждёт РОВНО моего выхода, и вставать
# к нему в очередь за локом — взаимная блокировка: он ждёт агента, агент ждёт
# лок (улика 12.08.2026: сторож заказал ротацию, агент ушёл через --rotate-now,
# оба замерли, владелец написал «ничего не происходит»). Признак берём из
# журнала, а не из «бежит ли процесс»: обычный прогон сторожа тоже виден в
# ps, но преемника он не поднимет — выйти по нему значило бы уйти без смены.
ротация_в_ходу() { # 0 = ротацию ведёт другой прогон и ждёт моего выхода
    rotation_in_progress
}

# Сколько помощников вида $1 по судье («помощник» — идущие, «зависший») стоят в лимите:
# стоящий ждёт сброса окна, а не завис.
helpers_of_kind_in_limit() {  # $1 = вид строки судьи
    local id tr="${SHIFT_TRANSCRIPT:-${TRANSCRIPT:-}}" n=0
    while IFS= read -r id; do
        [ -n "$id" ] || continue
        python3 "$HARNESS_SCRIPTS/limit-in-log.py" --стоит-в-лимите "${tr%.jsonl}/subagents/agent-$id.jsonl" \
            >/dev/null 2>&1 && n=$(( n + 1 ))
    done < <(printf '%s\n' "${JUDGE_OUT:-}" | awk -F'\t' -v kind="$1" '$1 == kind { print $2 }')
    echo "$n"
}

# Сколько идущих помощников стоят в лимите. Считается только при переходе аккаунта —
# иначе число не нужно, а транскрипты помощников читать незачем.
helpers_stood_in_limit() {
    [ "${ACCOUNT_ROTATION:-0}" = 1 ] || { echo 0; return 0; }
    helpers_of_kind_in_limit помощник
}

# Ворота помощников: 0 — менять сессию можно, 1 — помощники держат. Слово —
# в ROTATION_GATE_WORD. Замер старше 20 с делается заново: ворота зовут и через
# минуты ожидания регламента, когда число помощников давно другое.
rotation_helpers_gate() {
    local now rc=0 waited_min
    now=$(date +%s)
    ROTATION_GATE_WORD=""
    if [ "$ROTATE_OWNER_OVERRIDE" = 1 ]; then ROTATION_GATE_WORD="можно: слово владельца"; return 0; fi
    [ $(( now - ${JUDGE_AT:-0} )) -le 20 ] || judge_work
    waited_min=$(( (${ROTATION_WAITED_SEC:-0} + now - ${ROTATION_WAITED_AT:-$now}) / 60 ))
    ACCOUNT_STOPPED_HELPERS=$(helpers_stood_in_limit)
    ROTATION_GATE_WORD=$(rotation_helpers_verdict \
        "$(помощники_для_ротации "$JUDGE_HELPERS" "$ACCOUNT_STOPPED_HELPERS" "${ACCOUNT_ROTATION:-0}")" \
        "${JUDGE_HUNG:-0}" "$waited_min" \
        "${ROTATE_HELPERS_WAIT_MAX_MIN:-60}" \
        "$(действие_по_сроку_помощников "${ACCOUNT_ROTATION:-0}" "${ROTATE_HELPERS_TIMEOUT_ACTION:-}")") || rc=$?
    return "$rc"
}

# ── Перезагрузка сервера вместо «/exit» тяжёлого пути ───────────────────────
# Предикат «нужна ли»: печатает «<нужна 1|0|?> <ожидаемое ядро>».
reboot_needed() {
    local out rc=0
    out=$(python3 "$HARNESS_SCRIPTS/stack_freshness.py" --перезагрузка 2>/dev/null) || rc=$?
    case "$rc" in
        0) printf '1 %s\n' "${out#нужна: }" ;;
        1) printf '0 -\n' ;;
        *) printf '? -\n' ;;
    esac
}

# Прошлая перезагрузка не сменила ядро (или её команда упала), а предикат ждёт то
# же самое: 1 — стоп. У «не состоялась» ядро_сменилось = null, провал виден по команда_код.
# Новое ядро в /boot меняет «ожидаемое» и снимает запрет само.
reboot_last_failed() {  # $1=ожидаемое ядро
    jq -r --arg e "$1" 'if ((.["ядро_сменилось"] == false or (.["итог"] == "не состоялась" and ((.["команда_код"] // 0) != 0))) and .["ядро_ожидаемое"] == $e) then 1 else 0 end' \
        "$ROTATION_STATE_DIR/reboot-last.json" 2>/dev/null || printf '0\n'
}

# 7-й довод способ_ротации: встала бы перезагрузка. Помощников и ход точка в
# rotate_full спросит сама, здесь они «нет, как у решения о ротации».
# Перезагрузка при смене разрешена ключом, но не когда причина смены — чужой
# каталог запуска: он лечится новой сессией, а не перезагрузкой машины.
reboot_switch() {
    if [ "${CWD_ROTATION:-0}" = 1 ]; then printf '0\n'; else printf '%s\n' "${AUTO_REBOOT_IN_ROTATION:-0}"; fi
}

reboot_would_fit() {
    local paused=0 pause_rc=0 busy=0 busy_out busy_rc=0 need expected hours
    [ "$(reboot_switch)" = 1 ] || { printf '0\n'; return 0; }
    # Без команды перезагрузки не будет: тяжёлый путь ради неё ротации не нужен.
    [ -n "${REBOOT_CMD:-}" ] || { printf '0\n'; return 0; }
    работа_на_паузе || pause_rc=$?
    case "$pause_rc" in 0) paused=1 ;; 1) paused=0 ;; *) paused="?" ;; esac
    busy_out=$(python3 "$HARNESS_SCRIPTS/boot_check.py" --занято 2>/dev/null) || busy_rc=$?
    case "$busy_rc" in 0) busy=0 ;; 1) busy="${busy_out#занята: }" ;; *) busy="?" ;; esac
    read -r need expected < <(reboot_needed)
    hours=$(awk '{print int($1 / 3600)}' /proc/uptime)
    reboot_window_verdict 1 "${STACK_NEIGHBOURS:-}" "$paused" выход 0 0 "$busy" "$need" "$hours" \
        "${REBOOT_MIN_GAP_HOURS:-24}" "$(reboot_last_failed "$expected")" >/dev/null && printf '1\n' || printf '0\n'
}

# Действие: весть владельцу → след и метка → последний взгляд → команда.
# Каждый шаг — условие следующего. Возврат 0 — команда принята, 1 — перезагрузки
# нет (обычный «/exit»), 2 — команда не задана или упала. Команда только из
# $REBOOT_CMD, умолчания в коде нет: у agent полный sudo, ошибка = настоящая
# перезагрузка машины.
reboot_for_rotation() {  # $1=ожидаемое ядро $2=причина ротации
    local expected="$1" reason="$2" dir="${ROTATION_STATE_DIR:-${PANEL_STATE_DIR:-}}"
    local mark="$dir/reboot-started.json" tmp="$dir/reboot-started.json.$$"
    local before text sent_rc=0 cmd_rc=0 why="" flag flag_session flag_stage busy_out busy_rc=0 pause_rc=0
    # Смена — не обязательно самый свежий транскрипт: флаг и задачи у неё свои.
    local shift_id="${SHIFT_SESSION_ID:-${SESSION_ID:-}}"
    if [ -z "${REBOOT_CMD:-}" ]; then
        jlog "reboot_failed" "$SESSION_ID" "команда не задана"
        return 2
    fi
    # «20 минут» в вести = срок метки + период таймера sentinel (5).
    text="Перезагружаю сервер при смене сессии: ставлю обновление системы. Займёт около ${REBOOT_EXPECT_MIN:-3} минут. Задену: ${STACK_NEIGHBOURS:-}. Сам поднимется агент, канал и панель; после подъёма проверю сам и напишу, только если что-то не поднялось. Если через $(( ${REBOOT_LATE_MIN:-15} + 5 )) минут на ваше сообщение нет ответа — сервер не поднялся, нужна консоль хостера."
    # Разрешает только ДОСТАВЛЕННАЯ весть: «не-досылать» превращает придержку
    # двери в код 3, а не в очередь досыла с кодом 0.
    tg_send "$text" --несмотря-на-лимит --не-досылать --вид авария || sent_rc=$?
    if [ "$sent_rc" != 0 ] || [ "${TG_SEND_HELD:-0}" != 0 ]; then
        say "перезагрузка отложена: весть владельцу не доставлена"
        jlog "reboot_skipped" "$SESSION_ID" "весть владельцу не доставлена (код $sent_rc, придержана=${TG_SEND_HELD:-0})"
        return 1
    fi
    before=$(uname -r)
    jlog "reboot_started" "$SESSION_ID" "$reason; ядро $before → $expected"
    if ! { [ -n "$dir" ] && jq -cn --argjson at "$(date +%s)" --arg s "$SESSION_ID" --arg r "$reason" \
            --arg was "$before" --arg want "$expected" \
            '{"с": $at, "сессия": $s, "причина": $r, "ядро_было": $was, "ядро_ожидаемое": $want}' > "$tmp" \
            && mv -f "$tmp" "$mark"; } 2>/dev/null; then
        rm -f "$tmp" 2>/dev/null || true
        jlog "reboot_skipped" "$SESSION_ID" "метку записать не вышло: $mark"
        return 1
    fi
    # Последний взгляд: за время вести владелец мог ответить, встать пауза,
    # запуститься помощник или фоновая задача, а машина — занять работу.
    flag=$(python3 "$HARNESS_SCRIPTS/lib/rotation_flag.py" --state 2>/dev/null || true)
    flag_session=$(jq -r '.["сессия"] // empty' <<< "$flag" 2>/dev/null || true)
    flag_stage=$(jq -r '.["этап"] // empty' <<< "$flag" 2>/dev/null || true)
    работа_на_паузе || pause_rc=$?
    if [ "$flag_session" != "$shift_id" ] || [ "$flag_stage" != идёт ]; then why="флаг ротации не «идёт» у этой смены"
    elif [ "$pause_rc" = 0 ]; then why="пауза владельца"
    elif [ "$pause_rc" != 1 ]; then why="пауза неизвестна (сбой pause.py)"
    elif ! rotation_helpers_gate; then why="помощники"
    elif фоновые_задачи_живы "$shift_id"; then why="фоновая задача сессии"
    elif [ "$(простой_панели)" -lt "${ROTATE_IDLE_SEC:-120}" ]; then why="панель ожила"
    else
        busy_out=$(python3 "$HARNESS_SCRIPTS/boot_check.py" --занято 2>&1) || busy_rc=$?
        [ "$busy_rc" = 0 ] || why="машина занята или неизвестно: $busy_out"
    fi
    if [ -n "$why" ]; then
        say "перезагрузка отменена в последний миг: $why"
        jlog "reboot_skipped" "$SESSION_ID" "последний взгляд: $why"
        return 1
    fi
    bash -c "$REBOOT_CMD" || cmd_rc=$?
    if [ "$cmd_rc" != 0 ]; then
        # Метку не трогаем: код ≠ 0 бывает и тогда, когда останов уже начался.
        # Дописываем код через временный файл, правду скажет время загрузки.
        jq -c --argjson c "$cmd_rc" '. + {"команда_код": $c}' "$mark" > "$tmp" 2>/dev/null && mv -f "$tmp" "$mark" || rm -f "$tmp"
        jlog "reboot_failed" "$SESSION_ID" "команда вернула код $cmd_rc"
        return 2
    fi
    return 0
}

# Одна строка под капот по ROTATE_HELPERS_TIMEOUT_ACTION=сообщить: решать владельцу тут нечего.
# Повтор не чаще ROTATE_REFUSED_TELL_GAP_MIN: метка «сказано» живёт во флаге.
rotation_tell_owner() {
    local now told text
    now=$(date +%s)
    told=$(rotation_flag_read сказано)
    if [ -n "$told" ] && [ $(( now - told )) -lt $(( ${ROTATE_REFUSED_TELL_GAP_MIN:-180} * 60 )) ]; then
        return 0
    fi
    # Только идущие: зависший смену не держит (rotation_helpers_verdict).
    text="Смена ждёт ротацию уже $(( (${ROTATION_WAITED_SEC:-0} + now - ${ROTATION_WAITED_AT:-$now}) / 60 )) мин: идут помощники ($JUDGE_HELPERS) — $(judge_helpers_text весть); жду дальше."
    if tg_send "$text" --не-досылать --вид служебное; then
        rotation_flag_put "$(rotation_flag_read этап)" "$JUDGE_HELPERS" "$ROTATION_WAITED_SEC" "$FORCE_ROTATE" "$now"
    else
        say "строка о ждущей ротации под капот не записана — повторю на следующем прогоне"
    fi
}

# Всё, что делает прогон, когда помощники держат нужную ротацию: флаг, событие
# (только при постановке и при смене числа — не на каждом прогоне), одна весть
# смене и, если вышел срок, одна строка под капот.
rotation_hold_effects() {
    local existed=0 prev
    [ ! -e "$ROTATION_FLAG" ] || existed=1
    prev=$(rotation_flag_read помощников)
    say "ротация ТРЕБУЕТСЯ ($REASON), но ждёт помощников — ${ROTATION_GATE_WORD:-?}"
    rotation_flag_put ждёт "$JUDGE_HELPERS" "$ROTATION_WAITED_SEC" "$FORCE_ROTATE"
    if [ "$existed" = 0 ] || [ "$prev" != "$JUDGE_HELPERS" ]; then
        jlog "rotate_waits_helpers" "$SESSION_ID" "$REASON; помощников: $JUDGE_HELPERS; $(judge_helpers_text весть)"
    fi
    if [ "$existed" = 0 ]; then
        agent_prompt "$(rotation_hold_text "$JUDGE_HELPERS")" \
            || say "весть смене о ждущей ротации не дошла"
    fi
    [ "${ROTATION_GATE_WORD%%:*}" != "сообщить" ] || rotation_tell_owner
}

# Строки очереди, отложенной хуком, → номера (через пробел) и фраза для пинка. Письмо идущему
# помощнику (SendMessage) хук зовёт «возобновление»: его шлют заново, а не запускают помощника.
rotation_queue_numbers() {  # $1 = вывод `rotation_queue_guard.py --release`
    printf '%s\n' "$1" | sed -n 's/^\([0-9][0-9]*\)\. .*/\1/p' | tr '\n' ' '
}
rotation_queue_note() {  # $1 = вывод `rotation_queue_guard.py --release`
    printf '%s\n' "$1" | awk '
        /^[0-9]+\. .* — возобновление, / { m++; letters = letters (letters == "" ? "" : "; ") $0; next }
        /^[0-9]+\. / { n++; list = list (list == "" ? "" : "; ") $0 }
        /^Полные поручения/ { file = $0; sub(/^[^:]*: /, "", file) }
        END {
            if (n) printf " Отложено ротацией %d запусков помощников — запусти их заново по очереди: %s;", n, list
            if (m) printf " Отложено ротацией %d писем помощникам — отправь их заново через SendMessage, а не дойдёт — поручи новому помощнику: %s;", m, letters
            if (n + m) printf " полные поручения — в %s.", file
        }'
}

# Страховка выпуска очереди: пинок преемнику мог уйти в кулдаун или не дойти, а
# отложенные запуски остались невыпущенными. Без флага и спустя время после
# пинка они подаются отдельным толчком и помечаются только после доставки.
rotation_queue_rescue() {
    local guard="$HARNESS_SCRIPTS/hooks/rotation_queue_guard.py" out numbers age
    # На этапе «дорабатывает» очередь, что старая смена положила ПОСЛЕ подъёма
    # преемника, принадлежит преемнику и выпускается ему; ждёт/идёт — держат её.
    [ ! -e "$ROTATION_FLAG" ] || [ "$(rotation_flag_read этап)" = дорабатывает ] || return 0
    [ -f "$guard" ] || return 0
    age=$(возраст_пинка)
    [ -z "$age" ] || [ "$age" -ge $(( ${KICK_COOLDOWN_SEC:-120} * 5 )) ] || return 0
    out=$(python3 "$guard" --release 2>/dev/null) || return 0
    numbers=$(rotation_queue_numbers "$out")
    [ -n "$numbers" ] || return 0
    if agent_prompt "[сторож] отложено ротацией, пинок до смены этого не донёс.$(rotation_queue_note "$out") Разбери накопленное во входящих."; then
        python3 "$guard" --mark $numbers 2>/dev/null || say "отложенные запуски не помечены выпущенными — выпущу снова"
    fi
}

# После смены на машине остаются порты прежней смены (http.server из каталога
# черновиков на 0.0.0.0). Снимает их прибор внешней поверхности; сбой уборки
# ротацию не валит.
shift_leftover_sweep() {
    local tool="$HARNESS_SCRIPTS/check-external-surface.py" out
    # Обход /proc/*/fd на загруженной машине небыстр; без потолка уборка
    # задержала бы ротацию. Нет прибора — пишем причину, а не молчим.
    [ -f "$tool" ] || { jlog "shift_leftover_sweep_skipped" "?" "нет прибора $tool — уборка мусора смены пропущена"; return 0; }
    out=$(timeout 60 python3 "$tool" --убрать-мусор-смены 2>&1) || { jlog "shift_leftover_sweep_failed" "?" "уборка мусора смены не удалась: ${out:0:200}"; return 0; }
    jlog "shift_leftover_sweep" "?" "${out//$'\n'/; }"
}
