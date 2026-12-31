#!/usr/bin/env bash
# shellcheck shell=bash
# Часть сторожа сессий (harness/demons/session-warden.sh) — ротация с преемником: новая смена сразу, старая дорабатывает.
# обновить_роль поднимает преемника, доработка_шаг ведёт старую сессию до выхода,
# приёмка_передачи судит, принял ли преемник передачу.

# ══ Ротация с преемником (спека ротация-ждёт-помощников, раздел 14) ═══════════
# Преемник поднимается сразу после передачи в новой tmux-сессии с прежним именем;
# старая смена переименована в «<имя>-old-<epoch>», доводит помощников и закрывается
# сама, когда они кончились. Ни один помощник не убивается (слово 02.11.2026).
# Все команды tmux здесь — с точным именем «=имя»: голое «-t agent» при живой
# «agent-old-…» без «agent» находит старую по префиксу (спека 14.3 п. 1).

жив_tmux() { tmux has-session -t "=$1" 2>/dev/null; }

# Слово причины из закрытого списка; всё иное (слова флага, поставленного прежним
# кодом) — «контекст»: ждавшая ротация почти всегда была по окну.
причина_слово() {  # $1 = поле «причина» флага
    case "$1" in
        контекст|компакт|обновление|needrestart|аккаунт|каталог|агент|владелец) printf '%s' "$1" ;;
        *) printf 'контекст' ;;
    esac
}

# Флаг роли: у сессии оркестратора прежний файл (его читают хуки копий), у прочих
# ролей — со своим именем.
флаг_роли_путь() {  # $1 = имя tmux-сессии роли
    if [ "$1" = "$ROTATION_MAIN_SESSION" ]; then
        printf '%s\n' "$ROTATION_STATE_DIR/rotation-waits-helpers.json"
    else
        printf '%s\n' "$ROTATION_STATE_DIR/rotation-waits-helpers.$1.json"
    fi
}

# Закончила ли ход ЭТА сессия после поручения. Общая метка turn-end.stamp при двух
# живых сменах не скажет, чья она; хук Stop пишет и turn-end.<sid>.stamp. Ход
# завершён, если метка не старше поручения и не старше последней ЗАПИСИ её
# транскрипта (допуск 10 с: хук Stop пишется чуть позже записи). Время файла не
# годится: простаивающий Claude трогает его раз в час, не дописывая, и «ход не
# закончен» оставался навсегда. Метки нет — 0.
последняя_запись_транскрипта() {  # $1=транскрипт → epoch записи с timestamp, нет — 0
    python3 - "$1" <<'PY' 2>/dev/null || echo 0
import datetime, json, sys
try:
    with open(sys.argv[1], "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 4_000_000))
        lines = f.read().decode("utf-8", "replace").splitlines()
except OSError:
    print(0); sys.exit()
for line in reversed(lines):
    try:
        ts = json.loads(line).get("timestamp")
        print(int(datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()))
        sys.exit()
    except (ValueError, AttributeError, TypeError):
        continue
print(0)
PY
}
# Время последней записи транскрипта, если это system/turn_duration (ход кончился), иначе 0.
turn_duration_epoch() {  # $1=транскрипт → epoch/0
    python3 - "$1" <<'PY' 2>/dev/null || echo 0
import datetime, json, sys
try:
    with open(sys.argv[1], "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 4_000_000))
        lines = f.read().decode("utf-8", "replace").splitlines()
except OSError:
    print(0); sys.exit()
for line in reversed(lines):
    try:
        rec = json.loads(line)
        ts = datetime.datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00"))
    except (ValueError, KeyError, AttributeError, TypeError):
        continue
    # Уведомление помощника после конца хода ложится в транскрипт без хода модели
    # (queueTranscriptOnly): судить по нему — держать отставную смену вечно (12.12).
    if rec.get("type") == "queue-operation" or (rec.get("origin") or {}).get("kind") == "task-notification":
        continue
    ok = rec.get("type") == "system" and rec.get("subtype") == "turn_duration"
    print(int(ts.timestamp()) if ok else 0)
    sys.exit()
print(0)
PY
}

ход_завершён_сессии() {  # $1=sid $2=поручено (epoch) $3=транскрипт → 1/0
    local stamp ordered="${2:-0}" mtime td=0
    stamp=$(cat "$LOG_DIR/turn-end.$1.stamp" 2>/dev/null || echo 0)
    [[ "$stamp" =~ ^[0-9]+$ ]] || stamp=0
    [[ "$ordered" =~ ^[0-9]+$ ]] || ordered=0
    mtime=$(последняя_запись_транскрипта "$3")
    [ "${FINISHING_TURN_END_FROM_TRANSCRIPT:-1}" = 1 ] && td=$(turn_duration_epoch "$3")
    if { [ "$stamp" -gt 0 ] && [ "$stamp" -ge "$ordered" ] && [ "$stamp" -ge $(( mtime - 10 )) ]; } \
        || { [ "$td" -gt 0 ] && [ "$td" -ge "$ordered" ]; }; then
        printf '1'
    # Ход, оборванный отказом лимита или подписки (403), хук Stop не метит: без этого
    # дорабатывающая «не кончила ход» и держит каждую ротацию, переход аккаунта тоже.
    elif python3 "$HARNESS_SCRIPTS/limit-in-log.py" --ход-оборван-отказом "$3" >/dev/null 2>&1; then
        printf '1'
    else
        printf '0'
    fi
}

# Подмена конфига и носитель чужого входа живут одной командой, а не в окружении
# сервера tmux (причины — в start_agent): сервер — демон, и осевшее в его окружении
# наследует каждая будущая сессия.
очистить_окружение_сервера() {
    tmux set-environment -gu HARNESS_CONF 2>/dev/null || true
    tmux set-environment -gu HARNESS_INSTALL_CONF 2>/dev/null || true
    tmux set-environment -gu "$NOSITEL_CHUZHOGO_VHODA" 2>/dev/null || true
}

# Сессия — с оболочкой, а не командой: сессия, созданная командой, умирает вместе с
# агентом и выбрасывает приаттаченного владельца (улика 13.08.2026, см. start-agent.sh).
создать_сессию_агента() {
    # tmux-боевой: запуск агента: сессия роли на боевом сервере и есть цель
    tmux new-session -d -s "$TMUX_SESSION" -c "$PROJECT_DIR" 8>&-
}

# Ввод команды запуска в панель новой сессии и ожидание агента в ней. С довод «pid»
# (pane_pid старой сессии) преемника судит смена_состоялась по tmux-сессии.
ввести_запуск_агента() {  # [$1 = pane_pid прежней сессии роли]
    local old_pid="${1:-}" waited=0 zapusk verdict now_pid
    zapusk="$(komanda_agenta "$AGENT_START_CMD")"
    pane_log_attach "$TMUX_SESSION" "$LOG_DIR"
    pane_command keys "cd '$PROJECT_DIR' && $zapusk" Enter || return 1
    agent_started_mark "$LOG_DIR"
    full_restart_mark "$HEARTBEAT_DIR/.полный-перезапуск"
    while [ "$waited" -lt "$AGENT_START_TIMEOUT_SEC" ]; do
        sleep 2; waited=$((waited + 2))
        if [ -n "$old_pid" ]; then
            now_pid=$(tmux display-message -p -t "=$TMUX_SESSION:" '#{pane_pid}' 2>/dev/null || true)
            verdict=$(смена_состоялась "$(жив_tmux "$TMUX_SESSION" && echo 1 || echo 0)" "$(pane_cmd)" "$now_pid" "$old_pid" pid)
            [ "$verdict" != преемник ] || { say "преемник поднялся за ${waited}с (панель '$TMUX_SESSION')"; return 0; }
        else
            case "$(pane_cmd)" in claude|node) say "агент поднялся вместе с сессией за ${waited}с"; return 0 ;; esac
        fi
    done
    say "сессия поднята, но агента в панели нет за ${AGENT_START_TIMEOUT_SEC}с (там: $(pane_cmd))"
    return 1
}

# Одна функция — один подъём сессии с агентом: её зовёт и запасной путь start_agent.
поднять_сессию_с_агентом() {
    очистить_окружение_сервера
    создать_сессию_агента || return 1
    ввести_запуск_агента
}

# Под локом двери pane.lock (pane_lock_run): между переименованием и созданием
# любой толчок в «agent» попал бы в старую смену. Внутри лока tmux зовётся только
# через pane_tmux (он закрывает дескрипторы локов потомку); pane_command здесь нельзя —
# он берёт тот же лок. Отказ создания возвращает имя старой сразу.
переименовать_и_создать() {  # $1=имя роли $2=новое имя старой
    pane_tmux rename-session -t "=$1" "$2" || return 1
    if ! pane_tmux new-session -d -s "$1" -c "$PROJECT_DIR"; then
        pane_tmux rename-session -t "=$2" "$1" || true
        return 1
    fi
}

# Подъём не удался уже ПОСЛЕ создания: пустую новую сессию гасим и возвращаем имя
# старой (она продолжает как ни в чём не бывало).
вернуть_старую_роль() {  # $1=имя роли $2=имя старой
    pane_tmux kill-session -t "=$1" || true
    pane_tmux rename-session -t "=$2" "$1"
}

# Транскрипт преемника рождается с его первым сообщением (пинок), а не при старте:
# ждём новый cli-транскрипт, не принадлежащий старой смене, до AGENT_START_TIMEOUT_SEC.
# Не появился — «?», его допишет следующий прогон (спека 14.3 п. 9).
найти_преемника() {  # $1=sid старой $2=миг подъёма (epoch) → sid | «?»
    local waited=0 tr
    while :; do
        tr=$(shift_transcript_in "$PROJECT_TRANSCRIPTS" "$1")
        if [ -n "$tr" ] && [ "$(stat -c '%Y' "$tr" 2>/dev/null || echo 0)" -ge "$2" ]; then
            basename "$tr" .jsonl; return 0
        fi
        [ "$waited" -lt "${AGENT_START_TIMEOUT_SEC:-60}" ] || break
        sleep 3; waited=$((waited + 3))
    done
    printf '?\n'
}

# Поле во флаге с добавочными доводами CLI (--successor, --tmux, --ordered,
# --finishing-since): массив виден только вложенному rotation_flag_put.
rotation_flag_put_extra() {  # $1=этап $2=помощников $3=ждали_сек, дальше — доводы CLI
    local -a FLAG_EXTRA=("${@:4}")
    rotation_flag_put "$1" "$2" "$3"
}

# Число помощников для данных события: «?» (судья не знает) — не число.
число_или_null() { [[ "${1:-}" =~ ^[0-9]+$ ]] && printf '%s' "$1" || printf 'null'; }

# Мера успеха в числах (спека 14.14): одна строка rotation.jsonl с полем data.
событие_доработки() {  # $1=событие $2=sid старой $3=роль $4=tmux роли $5=минут $6=помощников убито
    jlog_data "$1" "$2" "дорабатывающая '${old_name:-?}': закрыта после $5 мин" \
        "$(jq -cn --arg r "$3" --arg t "$4" --argjson m "$5" --argjson k "$6" \
            '{"роль":$r, "tmux":$t, "доработка_мин":$m, "помощников_убито":$k}')"
}

# Лестница диалога выхода («Background work is running…») для сессии $1: ответы по
# клавишам_диалога до выхода, не дольше ROTATE_EXIT_WAIT_SEC. 0 — сессия вышла
# (оболочка, мёртвая панель или сессии нет), 1 — не вышла. Помощники здесь не держат:
# «/exit» подаётся, только когда идущих у этой сессии нет, а зависших выход не ждёт.
# Живая работа держит и здесь: выкат мог начаться после «/exit» — выход отменяется.
довести_выход() {  # $1=tmux-сессия $2=sid
    local TMUX_SESSION="$1" sid="$2" waited=0 limit="${ROTATE_EXIT_WAIT_SEC:-180}"
    local dialog_tries=0 dialog_rounds=0 dialog_capped=0 pane pane_text picked keys held sent screen exit_mode k
    while :; do
        жив_tmux "$TMUX_SESSION" || return 0
        pane=$(pane_cmd)
        case "$pane" in bash|sh|zsh|dash|мертва) return 0 ;; esac
        if [ "$dialog_capped" = 0 ]; then
            pane_text=$(tmux capture-pane -p -t "=$TMUX_SESSION:" 2>/dev/null || true)
            if диалог_выхода_жив "$pane_text" "$pane"; then
                if exit_waits_work "$TMUX_SESSION" "$sid"; then
                    pane_command keys Escape || say "Escape в панель '$TMUX_SESSION' не ушёл"
                    return 1
                fi
                exit_mode=0; [ "$EXIT_DEPLOY_LIVE" = 0 ] || exit_mode=фоном
                dialog_tries=$((dialog_tries + 1))
                picked=$(подсвеченный_пункт_в "$pane_text")
                keys=$(клавиши_диалога "$pane_text" "$dialog_tries" "$exit_mode")
                say "«/exit» дорабатывающей '$TMUX_SESSION' перехвачен вопросом о фоновых задачах (попытка $dialog_tries, подсвечено «${picked:-не разобрал}») — шлю «$keys»"
                held=$(printf '%s' "$pane_text" | grep -cE '^\s+(shell|bash|task) ·' || true)
                sent=""
                for k in $keys; do
                    if ! диалог_выхода_жив "$(tmux capture-pane -p -t "=$TMUX_SESSION:" 2>/dev/null || true)" "$(pane_cmd)"; then
                        sent="${sent:+$sent,}$k=не нужен"
                        break
                    fi
                    if pane_command keys "$k"; then sent="${sent:+$sent,}$k=ок"; else sent="${sent:+$sent,}$k=ОТКАЗ"; say "клавиша «$k» в панель не ушла"; fi
                    sleep "${PANE_ENTER_DELAY:-0.7}"
                done
                screen=$(printf '%s' "$pane_text" | grep -A 12 -F 'Background work is running' | tr '\n' '|' | first_chars 400 || true)
                jlog "rotate_exit_dialog" "$sid" "дорабатывающая: попытка $dialog_tries, подсвечено «${picked:-?}», клавиши «$keys» ($sent), задач в списке: $held, экран: $screen"
                if [ "$keys" = Escape ]; then
                    dialog_rounds=$((dialog_rounds + 1))
                    say "диалог не поддался $dialog_tries раз (круг $dialog_rounds) — сбросил Escape и подаю «/exit» заново"
                    agent_rotation_prompt "/exit" || say "«/exit» в панель не ушёл (в панели: $pane)"
                    dialog_tries=0
                fi
                if [ "$dialog_rounds" -ge "${ROTATE_DIALOG_ROUNDS:-3}" ]; then
                    say "диалог выхода дорабатывающей не поддался за ${dialog_rounds} круга — лестницу прекращаю"
                    jlog "rotate_dialog_capped" "$sid" "лестница ответов исчерпана: ${dialog_rounds} круга; снимок: $(сохранить_снимок "диалог-выхода")"
                    dialog_capped=1
                else
                    continue
                fi
            fi
        fi
        [ "$waited" -lt "$limit" ] || return 1
        sleep 3; waited=$((waited + 3))
    done
}

# Простой дорабатывающей — молчание её транскрипта, а не панели: строка «N shells still
# running» и счётчики фоновых задач перерисовывают панель, и простой панели не набирается.
# Фоновые shells — её собственные ожидания, выход гасит их по правилу шапки. Записи нет — 0:
# неизвестный простой «/exit» не даёт.
finishing_transcript_idle() {  # $1=транскрипт → секунд с последней записи
    local last sec
    last=$(последняя_запись_транскрипта "$1")
    [[ "$last" =~ ^[0-9]+$ ]] && [ "$last" -gt 0 ] || { printf '0'; return 0; }
    sec=$(( $(date +%s) - last ))
    [ "$sec" -lt 0 ] && sec=0
    printf '%s' "$sec"
}

# Простой смены в ожидании передачи: молчит панель ИЛИ транскрипт. Счётчики идущих
# помощников перерисовывают панель, и по ней одной ротация стояла весь срок 900 с при
# законченном ходе, а запуски помощников уходили в очередь.
handover_idle() {
    local panel transcript
    panel=$(простой_панели)
    transcript=$(finishing_transcript_idle "${SHIFT_TRANSCRIPT:-$TRANSCRIPT}")
    printf '%s' "$(( transcript > panel ? transcript : panel ))"
}

# Сколько фоновых shells остановит «/exit»: строка состояния Claude Code в панели $TMUX_SESSION.
background_shell_count() {
    tmux capture-pane -p -t "=$TMUX_SESSION:" 2>/dev/null \
        | grep -oE '[0-9]+ shells? still running' | tail -1 | grep -oE '^[0-9]+' || printf '0'
}

# Почему «/exit» дорабатывающей не подан, видно по журналу: строка пишется при смене
# тройки «помощников, ход закончен, простой набран», а не каждый прогон.
finishing_wait_log() {  # $1=sid $2=помощников $3=ход закончен $4=простой, сек
    local mark="$LOG_DIR/finishing-wait.last" idle_ok=0 triple
    [ "$4" -ge "${ROTATE_IDLE_SEC:-120}" ] && idle_ok=1
    triple="$1|$2|$3|$idle_ok"
    [ "$(cat "$mark" 2>/dev/null || true)" != "$triple" ] || return 0
    printf '%s\n' "$triple" > "$mark"
    jlog_data finishing_wait "$1" "дорабатывающая ждёт «/exit»: помощников $2, ход закончен $3, простой транскрипта $4с (порог ${ROTATE_IDLE_SEC:-120})" \
        "$(jq -cn --argjson h "$(число_или_null "$2")" --argjson t "$3" --argjson i "$4" --argjson ok "$idle_ok" \
            '{"помощников":$h, "ход_закончен":$t, "простой_сек":$i, "простой_набран":$ok}')"
}

# Можно ли закрыть окно, не вышедшее по «/exit»: за время ожидания выхода могли ожить помощник,
# фоновая работа или выкат, к окну мог сесть человек.
finishing_kill_allowed() {  # $1=tmux-сессия $2=sid → 0 можно
    judge_work
    [ "$JUDGE_HELPERS" = 0 ] && [ "$(helpers_of_kind_in_limit зависший)" = 0 ] || return 1
    ! exit_waits_work "$1" "$2" && [ "$EXIT_DEPLOY_LIVE" = 0 ] || return 1
    ! TMUX_SESSION="$1" person_at_window
}

# Один шаг ветки доработки для флага ROTATION_FLAG («дорабатывает», спека 14.6).
# Зовётся через доработка_шаг — в подоболочке: судья помощников здесь меряет ЕЁ
# транскрипт, и это не должно подменить замер смены у вызывающего. Преемника ветка
# не трогает никогда: все её команды tmux — с точным именем старой сессии.
доработка_шаг_тело() {
    local live_sid old_name old_sid ordered since role role_tmux now minutes tr pane helpers killed turn_done idle told successor successor_tr shells overdue=0
    old_name=$(rotation_flag_read tmux); old_sid=$(rotation_flag_read сессия)
    ordered=$(rotation_flag_read поручено); since=$(rotation_flag_read с_доработки)
    role=$(rotation_flag_read роль); role_tmux=$(rotation_flag_read tmux_роли)
    [ -n "$role" ] || role=оркестратор
    [ -n "$role_tmux" ] || role_tmux="$ROTATION_MAIN_SESSION"
    local ROTATE_ROLE="$role" ROLE_TMUX="$role_tmux" FLAG_FOR_SESSION="$old_sid"
    local -a FLAG_EXTRA=()
    if [ -z "$old_name" ] || [ -z "$old_sid" ]; then
        say "флаг «дорабатывает» без имени сессии или sid — снимаю"
        rotation_flag_clear "флаг дорабатывающей без полей"
        return 0
    fi
    # Флаг мог взять sid мёртвой сессии (транскрипт выбран по свежести): судить надо
    # ту, что живёт в панели старой, — её называет реестр Claude.
    if жив_tmux "$old_name"; then
        live_sid=$(agent_proc session-of-tmux "$old_name" 2>/dev/null || true)
        if [ -n "$live_sid" ] && [ "$live_sid" != "$old_sid" ]; then
            jlog "finishing_sid_fixed" "$live_sid" "sid дорабатывающей во флаге $old_sid — не из панели '$old_name'; судим $live_sid"
            old_sid="$live_sid"; FLAG_FOR_SESSION="$old_sid"
        fi
    fi
    now=$(date +%s)
    [[ "$since" =~ ^[0-9]+$ ]] || since="$now"
    minutes=$(( (now - since) / 60 ))
    tr="$PROJECT_TRANSCRIPTS/$old_sid.jsonl"
    SHIFT_TRANSCRIPT="$tr"; SESSION_ID="$old_sid"
    judge_work
    helpers="$JUDGE_HELPERS"
    [ -f "$tr" ] || helpers="?"
    killed=0
    [[ "$helpers" =~ ^[0-9]+$ ]] && killed=$(( helpers + JUDGE_HUNG ))
    # «зависший» по судье, а на деле стоящий в лимите, ждёт сброса окна; без условия
    # ACCOUNT_ROTATION — доработка идёт и в поздних прогонах cron.
    [[ "$helpers" =~ ^[0-9]+$ ]] && helpers=$(( helpers + $(helpers_of_kind_in_limit зависший) ))
    if ! жив_tmux "$old_name"; then
        say "дорабатывающей сессии '$old_name' нет — снимаю флаг"
        событие_доработки finishing_gone "$old_sid" "$role" "$role_tmux" "$minutes" "$killed"
        rotation_flag_clear "дорабатывающая ушла"
        return 0
    fi
    local TMUX_SESSION="$old_name"
    pane=$(pane_cmd)
    case "$pane" in
        bash|sh|zsh|dash|мертва)
            say "дорабатывающая '$old_name': панель стала «$pane» — закрываю сессию"
            tmux kill-session -t "=$old_name" 2>/dev/null || true
            событие_доработки finishing_closed "$old_sid" "$role" "$role_tmux" "$minutes" "$killed"
            rotation_flag_clear "дорабатывающая вышла"
            return 0 ;;
    esac
    turn_done=$(ход_завершён_сессии "$old_sid" "$ordered" "$tr")
    idle=$(finishing_transcript_idle "$tr")
    # Чем кончился ход, может не знать ни один признак. После предела конец хода — сама тишина:
    # помощников нет, транскрипт молчит SILENCE_MAX_MIN.
    if [ "$helpers" = 0 ] && [ "$minutes" -ge "$ROTATE_FINISHING_MAX_MIN" ] \
       && [ "$idle" -ge $(( ${SILENCE_MAX_MIN:-30} * 60 )) ]; then
        overdue=1
        [ "$turn_done" = 1 ] || say "дорабатывающая '$old_name': предел ${ROTATE_FINISHING_MAX_MIN} мин вышел, помощников нет, транскрипт молчит ${idle}с — считаю ход законченным"
        turn_done=1
    fi
    if [ "$helpers" = 0 ] && [ "$turn_done" = 1 ] && [ "$idle" -ge "${ROTATE_IDLE_SEC:-120}" ] \
       && ! exit_waits_work "$old_name" "$old_sid"; then
        shells=$(background_shell_count)
        say "дорабатывающая '$old_name': помощников нет, ход закончен, транскрипт молчит ${idle}с — ввожу «/exit»"
        jlog "rotate_exit_sent" "$old_sid" "дорабатывающая: помощников 0 (зависших ${JUDGE_HUNG}), простой транскрипта ${idle}с, фоновых shells остановит выход: ${shells}, доработка ${minutes} мин — «/exit» введён в панель"
        PANE_REFUSAL=""
        if ! agent_rotation_prompt "/exit"; then
            say "«/exit» дорабатывающей не ушёл (${PANE_REFUSAL:-в панели: $pane}) — повторю на следующем прогоне"
        elif довести_выход "$old_name" "$old_sid"; then
            tmux kill-session -t "=$old_name" 2>/dev/null || true
            событие_доработки finishing_done "$old_sid" "$role" "$role_tmux" "$minutes" "$killed"
            say "дорабатывающая '$old_name' закрыта через ${minutes} мин"
            rotation_flag_clear "дорабатывающая закрыта"
            return 0
        elif [ "$overdue" = 1 ] && finishing_kill_allowed "$old_name" "$old_sid"; then
            say "дорабатывающая '$old_name' на «/exit» не вышла, предел вышел — закрываю её окно"
            tmux kill-session -t "=$old_name" 2>/dev/null || true
            событие_доработки finishing_killed "$old_sid" "$role" "$role_tmux" "$minutes" "$killed"
            rotation_flag_clear "дорабатывающая закрыта по пределу"
            return 0
        else
            say "дорабатывающая '$old_name' не вышла за ${ROTATE_EXIT_WAIT_SEC:-180}с после «/exit» — повторю на следующем прогоне"
        fi
    else
        finishing_wait_log "$old_sid" "$helpers" "$turn_done" "$idle"
    fi
    # Преемник, не названный при подъёме («?»), называется здесь: его транскрипт рождается
    # с первым сообщением, а не при старте (спека 14.3 п. 9).
    successor=$(rotation_flag_read преемник)
    if [ -z "$successor" ] || [ "$successor" = "?" ]; then
        successor_tr=$(shift_transcript_in "$PROJECT_TRANSCRIPTS" "$old_sid")
        if [ -n "$successor_tr" ] && [ "$(stat -c '%Y' "$successor_tr" 2>/dev/null || echo 0)" -ge "${ordered:-0}" ]; then
            FLAG_EXTRA=(--successor "$(basename "$successor_tr" .jsonl)")
        fi
    fi
    # Флаг освежается каждым прогоном: протухший (сторож мёртв) хуки не исполняют.
    rotation_flag_put дорабатывает "$helpers" 0
    FLAG_EXTRA=()
    if [ "$minutes" -ge "$ROTATE_FINISHING_MAX_MIN" ]; then
        told=$(rotation_flag_read сказано)
        if [ -z "$told" ] || [ $(( now - told )) -ge $(( ${ROTATE_REFUSED_TELL_GAP_MIN:-180} * 60 )) ]; then
            # Служебное — под капот: решать владельцу нечего, никого не убиваем.
            rotation_flag_put дорабатывает "$helpers" 0 "" "$now"
            jlog "finishing_long" "$old_sid" "дорабатывает ${minutes} мин (предел ${ROTATE_FINISHING_MAX_MIN}), помощников $helpers ($(judge_helpers_text весть)); никого не убиваю, новая смена работает"
        fi
    fi
}

доработка_шаг() { ( доработка_шаг_тело ) || say "ветка доработки: шаг прерван (код $?)"; }

# Смена аккаунта дорабатывающую не ждёт: владелец 02.12 — переход при лимите «в любом
# случае». Дорабатывающая, чей «/exit» не прошёл, держала бы ротацию до своего конца, а смена
# всё это время стоит в лимите. Файлы её помощников остаются на диске; обрывается только ход.
доработку_прервать() {  # $1 = причина ротации
    local old_name old_sid since minutes
    old_name=$(rotation_flag_read tmux); old_sid=$(rotation_flag_read сессия)
    since=$(rotation_flag_read с_доработки)
    [[ "$since" =~ ^[0-9]+$ ]] || since=$(date +%s)
    minutes=$(( ($(date +%s) - since) / 60 ))
    say "ротация ТРЕБУЕТСЯ ($1): смена аккаунта дорабатывающую '${old_name:-?}' не ждёт — закрываю её"
    [ -z "$old_name" ] || tmux kill-session -t "=$old_name" 2>/dev/null || true
    событие_доработки finishing_aborted "${old_sid:-?}" "$(rotation_flag_read роль)" "$(rotation_flag_read tmux_роли)" "$minutes" 0
    rotation_flag_clear "дорабатывающая закрыта сменой аккаунта"
}

# Вопрос Claude Code в окне доживающей смены не видит никто: новая смена ждала бы её работу часами.
# Нетронутый запрос разрешения получает отказ, как в окне работающей: на нём доживающая держит
# ротацию и ворота выката. О прочем — весть новой смене, один раз на вопрос и без клавиш. Метка
# окна снимается, когда вопроса в нём нет.
finishing_question_step() {
    local found window print text mark rc
    if ! found=$(python3 "$HARNESS_SCRIPTS/lib/pane_question.py" finishing "$ROTATION_MAIN_SESSION" 2>&1); then
        say "окна доживающих на вопрос не проверены: ${found##*$'\n'}"
        return 0
    fi
    for mark in "$LOG_DIR"/finishing-question.*.told; do
        window="${mark##*/finishing-question.}"; window="${window%.told}"
        [ ! -e "$mark" ] || [[ $'\n'"$found" == *$'\n'"$window"$'\t'* ]] || rm -f "$mark"
    done
    while IFS=$'\t' read -r window print text <&3; do
        [ -n "$window" ] || continue
        # Человек закроет вопрос сам; ушёл, не ответив, — без метки вопрос судит следующий обход.
        if TMUX_SESSION="$window" person_at_window; then
            say "к окну «$window» подключён человек, вопрос в нём — жду его"
            continue
        fi
        mark="$LOG_DIR/finishing-question.$window.told"
        [ "$(cat "$mark" 2>/dev/null || true)" != "$print" ] || continue
        rc=0
        PANE_REFUSAL=""
        TMUX_SESSION="$window" pane_lock_run own_question_decline "$print" || rc=$?
        case "$rc" in
            0)  text="Прежняя смена «$window» стояла на запросе разрешения в своём окне — отклонил (Escape), она работает дальше."
                say "$text"
                jlog "finishing_question_declined" "${SESSION_ID:-?}" "$text"
                TMUX_SESSION="$window" agent_prompt "$DECLINED_WORDS" || say "весть прежней смене об отклонённом запросе не дошла"
                agent_prompt "[сторож сессий] $text" || say "весть новой смене об отклонённом запросе не дошла"
                continue ;;
            2|3) ;;  # не запрос разрешения, его касался человек, пауза либо Escape не помог
            *)  say "вопрос в окне «$window»: Escape не подан (${PANE_REFUSAL:-окно не ответило}) — повторю на следующем прогоне"
                continue ;;
        esac
        say "$text"
        if agent_prompt "[сторож сессий] $text"; then
            printf '%s\n' "$print" > "$mark"
            jlog "finishing_question" "${SESSION_ID:-?}" "$text"
        else
            say "весть о вопросе доживающей не дошла — повторю на следующем прогоне"
        fi
    done 3<<< "$found"
}

DECLINED_WORDS="[сторож сессий] Запрос разрешения в твоём окне отклонён: подтвердить его за человека нельзя, а ждать некому. Не повторяй ту же команду — сделай иначе или запиши блокер и бери другую работу."

own_question_now() {
    PANE_QUESTION_SETTLE_SEC=0 python3 "$HARNESS_SCRIPTS/lib/pane_question.py" own "$TMUX_SESSION" 2>/dev/null
}

# За окном смены человек: клиент подключён, и клавиша с него была недавно. Такой вопрос закроет он сам.
# Не по активности окна: её сдвигает любой вывод, и забытый клиент держал бы сторожа без предела.
person_at_window() {
    local seen
    seen=$(tmux list-clients -t "=$TMUX_SESSION" -F '#{client_activity}' 2>/dev/null | sort -n | tail -1) || true
    [[ "$seen" =~ ^[0-9]+$ ]] && [ $(( ($(date +%s) - seen) / 60 )) -lt "${AGENT_ATTACHED_IDLE_MIN:-10}" ]
}

# Escape в запрос разрешения, под локом нажатий: пауза, человек и вопрос сверяются заново, иначе Escape
# оборвал бы ход смены, на чей вопрос уже ответили. 0 — снят,
# 2 — вопрос уже не тот, пауза или человек, 3 — Escape не помог; иное — до нажатия не дошло.
own_question_decline() {  # $1 = отпечаток
    local now try
    ! pane_pause_held && ! person_at_window || return 2
    now=$(own_question_now) || return 1
    [[ "$now" == "отказ"$'\t'"$1"$'\t'* ]] || return 2
    pane_press_escape || return 1
    for try in 1 2 3 4 5; do
        sleep "${PANE_ENTER_DELAY:-0.7}"
        now=$(own_question_now) || continue
        [[ "$now" == *$'\t'"$1"$'\t'* ]] || return 0
    done
    return 3
}

# Вопрос в окне самой работающей смены: на нём она висит, и ввод в окно закрыт. Запрос разрешения,
# которого не касался человек, получает Escape — отказ, а не согласие за человека. Прочее — одна
# тревога на вопрос, без клавиш. Меню лимита — не вопрос: на другой аккаунт переводит limit-watch, а
# если перейти не на что, владельцу говорит весть о лимите (limit-watch либо лимитная ветка сторожа).
main_question_step() {
    local found way print words rc=0 mark="$LOG_DIR/main-question.told"
    MAIN_QUESTION=0
    ! pane_pause_held || return 0
    if ! found=$(python3 "$HARNESS_SCRIPTS/lib/pane_question.py" own "$TMUX_SESSION" 2>&1); then
        say "окно смены на вопрос не проверено: ${found##*$'\n'}"
        return 0
    fi
    IFS=$'\t' read -r way print words <<< "$found"
    [ -z "$found" ] || MAIN_QUESTION=1
    if [ -z "$found" ] || [ "$way" = лимит ]; then
        [ ! -e "$mark" ] || { rm -f "$mark"; alert_task --resolve session-warden:main-question; }
        [ -z "$found" ] || say "смена стоит на $words — клавиш не шлю, ведёт лимитная ветка"
        return 0
    fi
    if person_at_window; then
        say "смена стоит на $words, к окну подключён человек — жду его"
        return 0
    fi
    [ "$(cat "$mark" 2>/dev/null || true)" != "$print" ] || return 0
    if [ "$way" = отказ ]; then
        PANE_REFUSAL=""
        pane_lock_run own_question_decline "$print" || rc=$?
        # За снятым вопросом мог встать следующий из очереди: он тоже закрывает ввод в окно.
        case "$rc" in 0|2) [ -n "$(own_question_now || true)" ] || MAIN_QUESTION=0 ;; esac
        case "$rc" in
            0)  say "смена стояла на $words — отклонил (Escape)"
                jlog "main_question_declined" "${SESSION_ID:-?}" "смена стояла на $words — отклонён Escape"
                agent_prompt "$DECLINED_WORDS" \
                    || say "весть смене об отклонённом запросе не дошла"
                return 0 ;;
            2)  return 0 ;;
            3)  say "смена стоит на $words, Escape не помог — тревога" ;;
            *)  say "смена стоит на $words, Escape не подан (${PANE_REFUSAL:-окно не ответило}) — повторю на следующем прогоне"
                return 0 ;;
        esac
    else
        say "смена стоит на $words — клавиш не шлю, тревога"
    fi
    if tg_send "Смена стоит на $words. Сам за человека не отвечаю, ответить можно только в её окне." --вид авария --task session-warden:main-question; then
        printf '%s\n' "$print" > "$mark"
        jlog "main_question" "${SESSION_ID:-?}" "смена стоит на $words"
    else
        say "тревога о вопросе смены не ушла — повторю на следующем прогоне"
    fi
}

# Ветка доработки: каждый прогон сторожа и на паузе — по флагу КАЖДОЙ роли с этапом
# «дорабатывает» (rotation-waits-helpers*.json).
ветка_доработки() {
    local f stage
    for f in "$ROTATION_STATE_DIR"/rotation-waits-helpers*.json; do
        [ -e "$f" ] || continue
        stage=$(jq -r '.["этап"] // empty' "$f" 2>/dev/null || true)
        [ "$stage" = дорабатывает ] || continue
        (
            ROTATION_FLAG="$f"
            TMUX_SESSION=$(jq -r '.tmux_роли // empty' "$f" 2>/dev/null || true)
            [ -n "$TMUX_SESSION" ] || TMUX_SESSION="$ROTATION_MAIN_SESSION"
            доработка_шаг_тело
        ) || say "ветка доработки: флаг $f — шаг прерван (код $?)"
    done
}

# Приёмка передачи. БЕЗ MCP-серверов: telegram-плагин допускает одного
# потребителя getUpdates на токен и отобрал бы канал у живого диспетчера
# (улика devmap-selfheal.sh).
# «ничего не меняй»: проверка приёма — ЗАМЕР, а не работа. Без этой оговорки
# headless-агент видит устаревшую передачу и чинит её сам (улика приёмки
# 11.08.2026: пробный прогон переписал SESSION-HANDOFF прямо в проверке).
# Прибор, меняющий то, что измеряет, врёт дважды: правку никто не ревьюил,
# а следующий замер уже зелёный по построению.
# Модель — дешёвая (DEMON_MODEL): чтение трёх файлов не стоит opus-цены,
# а переключатель модели агента на headless-вызовы не действует.
# Код 79 — модель не запускалась: приём не проверен, но и не провален; сигнал о
# сборке личности дал носитель, второй тревоги владельцу не шлём.
# Права — только чтение (--permission-mode manual) и пустой каталог: из каталога проекта
# агент взял бы bypassPermissions его настроек, то есть открытую оболочку.
# $1 — сессия для журнала. 0 — принята или пропущена (личность не собрана), 1 — провалена.
приёмка_передачи() {
    local answer rc=0 sid="$1" empty
    empty=$(mktemp -d)
    answer=$(cd "$empty" && timeout 300 bash "${CLAUDE_DEMON_SH:-$PROJECT_DIR/scripts/claude-demon.sh}" session-warden -p --model "$(model_dlya дежурный)" \
        "прочитай $PROJECT_DIR/CLAUDE.md, $PROJECT_DIR/STATE.md и последний по дате файл $PROJECT_DIR/docs/handover/*; назови текущую задачу и следующий шаг. НИЧЕГО НЕ МЕНЯЙ: это проверка приёма, а не работа — файлы не правь, коммитов не делай" \
        --permission-mode manual --allowedTools "Read,Grep,Glob" \
        --mcp-config '{"mcpServers":{}}' --strict-mcp-config --output-format text 2>&1) || rc=$?
    rmdir "$empty" 2>/dev/null || say "каталог проверки приёма не пуст, оставлен: $empty"
    jlog "rotation_check" "$sid" "rc=$rc: $(printf '%s' "$answer" | first_chars 2000)"
    if [ "$rc" -eq 79 ]; then
        say "пропуск: личность не собрана — проверка приёма не выполнена (сигнал дал носитель)"
        return 0
    fi
    if [ "$rc" -ne 0 ] || [ -z "$(printf '%s' "$answer" | tr -d '[:space:]')" ]; then
        say "проверка приёма ПРОВАЛЕНА (rc=$rc, ответ пуст или ошибка) — сигнал владельцу"
        if весть_о_битой_передаче_нужна "$ACCOUNT_ROTATION" "${ACCOUNT_WHY:-}"; then
            tg_send "Ротация выполнена, агент поднят, но проверка приёма провалена (rc=$rc): headless-сессия не назвала задачу и шаг. Передача, вероятно, битая." --вид авария || say "и сигнал не ушёл"
        fi
        return 1
    fi
    say "приём подтверждён: новая сессия назвала задачу и шаг (ответ в rotation.jsonl)"
    return 0
}

# Перезагрузка машины вместо подъёма преемника: окно ротации открыто и помощников нет
# ни у одной смены (на этом пути смена одна). 0 — машина получила команду и не успела
# погаснуть за REBOOT_WAIT_SEC (дальше — обычный подъём преемника), 1 — не перезагружаем.
перезагрузка_вместо_подъёма() {
    local rb_paused=0 rb_tasks=0 rb_helpers=0 rb_busy=0 rb_busy_out="" rb_busy_rc=0
    local rb_need=0 rb_kernel="-" rb_hours="" rb_word="" rb_rc=0 rb_pause_rc=0
    [ "$(reboot_would_fit)" = 1 ] || return 1
    judge_work
    if [[ "$JUDGE_HELPERS" =~ ^[0-9]+$ ]]; then rb_helpers=$(( JUDGE_HELPERS + ${JUDGE_HUNG:-0} )); else rb_helpers="?"; fi
    работа_на_паузе || rb_pause_rc=$?
    case "$rb_pause_rc" in 0) rb_paused=1 ;; 1) rb_paused=0 ;; *) rb_paused="?" ;; esac
    фоновые_задачи_живы "${SHIFT_SESSION_ID:-$SESSION_ID}" && rb_tasks=1
    rb_busy_out=$(python3 "$HARNESS_SCRIPTS/boot_check.py" --занято 2>/dev/null) || rb_busy_rc=$?
    case "$rb_busy_rc" in 0) rb_busy=0 ;; 1) rb_busy="${rb_busy_out#занята: }" ;; *) rb_busy="?" ;; esac
    read -r rb_need rb_kernel < <(reboot_needed)
    rb_hours=$(awk '{print int($1 / 3600)}' /proc/uptime)
    rb_word=$(reboot_window_verdict "$(reboot_switch)" "${STACK_NEIGHBOURS:-}" "$rb_paused" выход "$rb_tasks" "$rb_helpers" "$rb_busy" "$rb_need" "$rb_hours" "${REBOOT_MIN_GAP_HOURS:-24}" "$(reboot_last_failed "$rb_kernel")") || rb_rc=$?
    say "перезагрузка при смене: $rb_word"
    [ "$rb_rc" = 0 ] || return 1
    reboot_for_rotation "$rb_kernel" "$REASON" || return 1
    # Машина гаснет — сторож гибнет вместе с ней, это и есть смена.
    sleep "${REBOOT_WAIT_SEC:-180}"
    jlog "reboot_not_happened" "$SESSION_ID" "команда принята, но за ${REBOOT_WAIT_SEC:-180}с машина не погасла — обычная смена с преемником"
    return 0
}

# Обновление контекста роли (спека 14.14, 14.15): ОДИН путь для всех входов ротации —
# решение сторожа, --rotate-now, смена аккаунта, заявка. Роль — данные (tmux-сессия и
# имя), оркестратор — её частный случай. Преемник — всегда новый процесс в новой
# tmux-сессии с прежним именем; старая дорабатывает помощников и закрывается сама.
# Возврат как у rotate_full: 0 — преемник поднят, 2 — дверь ротации отказала,
# 1 — иначе. TMUX_SESSION и флаг подменяются на время вызова (локальные переменные
# видны всем вызываемым функциям).
обновить_роль() {  # $1=tmux-сессия роли $2=роль $3=причина (контекст|компакт|обновление|needrestart|аккаунт|каталог|агент|владелец)
    local TMUX_SESSION="$1" ROLE_TMUX="$1" ROTATE_ROLE="$2" ROTATE_CAUSE="$3"
    local ROTATION_FLAG ROLE_IDLE_FROM PROMPT="" ordered_at waited=0 idle turn_done act
    local old_sid old_pid old_name="" spawned_at rc=0 successor old_helpers=0 handover HANDOVER_STUB_NOTE=""
    ROTATION_FLAG=$(флаг_роли_путь "$TMUX_SESSION")
    ROLE_IDLE_FROM=$(date +%s)
    # С этой секунды роль не берёт новых задач (хук очереди кладёт запуски в очередь).
    rotation_flag_put идёт "$JUDGE_HELPERS" "$ROTATION_WAITED_SEC" "$FORCE_ROTATE"
    jlog "rotation_flag_set" "$SHIFT_SESSION_ID" "этап идёт: помощников $JUDGE_HELPERS, ждали ${ROTATION_WAITED_SEC}с; роль $ROTATE_ROLE, причина $ROTATE_CAUSE"
    # Заявка исполнена: новый процесс подхватит всё, что она ждала.
    python3 "$HARNESS_SCRIPTS/lib/rotation_flag.py" --request-clear >/dev/null 2>&1 || true
    if ! жив_tmux "$TMUX_SESSION"; then
        say "tmux-сессии '$TMUX_SESSION' нет — ротировать нечего; сигнал владельцу"
        tg_send "Ротация нужна ($REASON), но tmux-сессии '$TMUX_SESSION' нет. Агент не запущен?" --вид авария || say "и сигнал не ушёл"
        return 1
    fi
    # Дверь — до сборки поручения: «аккаунт в лимите» известен только ей.
    дверь_ротации 0 || return $?
    handover=$(handover_on_rotation "${ACCOUNT_ROTATION:-0}" "${ROTATION_ACCOUNT_LIMITED:-0}" "$FORCE_ROTATE")
    [ "$handover" != слепок ] || снять_слепок "преемника поднимаю сразу"
    снять_вопрос_аварийно
    if [ "$handover" = модель ]; then
        PROMPT="[сторож сессий, автоматическая ротация — это не сообщение владельца] Пора менять сессию: $REASON. Заверши работу по регламенту: перезапиши STATE.md (что верно сейчас), допиши docs/handover/SESSION-HANDOFF-$(date +%Y-%m-%d).md, закоммить$(shift_report_words ' и отчитайся владельцу в канал'). Помощников не запускай — коммить и пиши передачу сам. Выходить не нужно и НЕ вызывай session-warden.sh --rotate-now: как только панель замолчит, подниму преемника — он возьмёт канал и задачи; ты молча доведёшь своих помощников и закроешься по моему «/exit»."
    fi
    ordered_at=$(date +%s)
    if [ -n "$PROMPT" ]; then
        PANE_REFUSAL=""
        if ! agent_prompt "$PROMPT"; then
            if [ -n "$PANE_REFUSAL" ]; then
                tg_send "Ротация нужна ($REASON), но команда в панель '$TMUX_SESSION' не ушла: $PANE_REFUSAL." --вид авария || say "и сигнал не ушёл"
            else
                tg_send "Ротация нужна ($REASON), но в tmux-панели '$TMUX_SESSION' не агент — команду не отправил (текст в оболочке исполнился бы). Проверьте сессию." --вид авария || say "и сигнал не ушёл"
            fi
            return 1
        fi
        jlog "rotate_command" "$SESSION_ID" "режим full: $REASON — поручение передачи подано в tmux, преемник поднимется сразу после"
        ordered_at=$(date +%s)
        # Ждём конец хода: помощники не держат — преемник берёт канал, они доживают в старой.
        while :; do
            sleep 30; waited=$((waited + 30))
            жив_tmux "$TMUX_SESSION" || break
            if shift_key_limited; then
                say "ключ смены в лимите (живой --в-лимите = 0) — хода не будет, ожидание прекращаю"
                break
            fi
            idle=$(handover_idle)
            # Метка ЭТОЙ сессии против последней записи её транскрипта: простой по транскрипту
            # набирает и молчащий инструмент, а общая метка осталась бы от прежнего хода.
            turn_done=$(ход_завершён_сессии "$SHIFT_SESSION_ID" "$ordered_at" "${SHIFT_TRANSCRIPT:-$TRANSCRIPT}")
            act=$(выход_из_ротации "ждём" "$idle" 0 "$waited" "${ROTATE_FINISH_TIMEOUT_SEC:-900}" "$turn_done" 0 0)
            case "$act" in
                выход) say "агент закончил ход после поручения и молчит ${idle}с — передача готова, поднимаю преемника"; break ;;
                принудительно) say "срок ${ROTATE_FINISH_TIMEOUT_SEC:-900}с вышел, а агент ещё в ходу (ход завершён: ${turn_done}, простой ${idle}с) — поднимаю преемника всё равно"; break ;;
            esac
        done
        if жив_tmux "$TMUX_SESSION"; then
            дверь_ротации "$ordered_at" || return $?
            перезагрузка_вместо_подъёма || true
        fi
    fi

    old_sid="${SHIFT_SESSION_ID:-$SESSION_ID}"
    if жив_tmux "$TMUX_SESSION"; then
        old_pid=$(tmux display-message -p -t "=$TMUX_SESSION:" '#{pane_pid}' 2>/dev/null || true)
        old_name="$TMUX_SESSION-old-$(date +%s)"
        очистить_окружение_сервера
        # Флаг — ДО переименования: хуки старой смены уже знают, что канал не её.
        FLAG_FOR_SESSION="$old_sid" rotation_flag_put_extra дорабатывает "$JUDGE_HELPERS" 0 \
            --tmux "$old_name" --ordered "$ordered_at" --finishing-since "$(date +%s)"
        spawned_at=$(date +%s)
        pane_lock_run переименовать_и_создать "$TMUX_SESSION" "$old_name" || rc=$?
        if [ "$rc" != 0 ]; then
            say "преемника создать не вышло (код $rc, ${PANE_REFUSAL:-${PANE_OUT:-нет подробностей}}) — старая смена остаётся"
            jlog "restart_failed" "$old_sid" "сессию преемника создать не вышло: ${PANE_REFUSAL:-${PANE_OUT:-?}}"
            rotation_flag_clear "преемник не создан"
            tg_send "Ротация нужна ($REASON), но создать сессию преемника не вышло (${PANE_REFUSAL:-${PANE_OUT:-нет подробностей}}). Старая смена продолжает работу." --несмотря-на-лимит --вид авария || say "и сигнал не ушёл"
            return 1
        fi
        if ! ввести_запуск_агента "$old_pid"; then
            jlog "restart_failed" "$old_sid" "преемник не поднялся за ${AGENT_START_TIMEOUT_SEC}с — старая смена возвращена"
            say "снимок панели: $(сохранить_снимок "агент-не-поднялся")"
            pane_lock_run вернуть_старую_роль "$TMUX_SESSION" "$old_name" || say "имя старой сессии вернуть не вышло — '$old_name' остаётся"
            rotation_flag_clear "преемник не поднялся"
            tg_send "Ротация: преемник не поднялся за ${AGENT_START_TIMEOUT_SEC}с, старая смена возвращена на место (tmux '$TMUX_SESSION') и продолжает работу." --несмотря-на-лимит --вид авария || say "и сигнал не ушёл"
            return 1
        fi
    else
        # Сессия закрылась сама, пока шла передача: подъём как обычно, дорабатывать некому.
        say "сессия '$TMUX_SESSION' закрылась сама, пока шла передача — поднимаю преемника без переименования"
        spawned_at=$(date +%s)
        if ! поднять_сессию_с_агентом; then
            jlog "restart_failed" "$old_sid" "агент не поднялся за ${AGENT_START_TIMEOUT_SEC}с после ротации"
            say "снимок панели: $(сохранить_снимок "агент-не-поднялся")"
            rotation_flag_clear "преемник не поднялся"
            tg_send "Агент остановлен после ротации и не поднялся за ${AGENT_START_TIMEOUT_SEC}с (tmux '$TMUX_SESSION'). Нужны ваши руки: sudo -u $AGENT_USER -H systemctl restart harness-agent" --несмотря-на-лимит --вид авария || say "и сигнал не ушёл"
            return 1
        fi
    fi
    rm -f "$LOG_DIR"/rotate-refused.*.told 2>/dev/null || true
    jlog "agent_restarted" "$old_sid" "преемник поднят после ротации (причина $ROTATE_CAUSE)"
    if [ -n "$old_name" ]; then
        TMUX_SESSION="$old_name" agent_prompt "[сторож сессий] Преемник поднят в «$ROLE_TMUX»: канал, входящие и STATE.md теперь его. Ты дорабатываешь: доведи своих помощников, пиши журналы задач и handover, коммить. Новых задач и помощников не бери, владельцу не пиши. «/exit» подам сам." \
            || say "весть дорабатывающей не дошла"
    fi
    # Пинок преемнику нужен безусловно: кулдаун гасит повтор для ТОЙ ЖЕ сессии, а эта новая.
    rm -f "$KICK_STAMP"
    подхватить_работу || tg_send "Агент поднят после ротации, но пинок «подхвати работу» не дошёл — сессия стоит у пустого приглашения. Напишите ей что угодно." --вид авария || say "и сигнал не ушёл"
    judge_work
    old_helpers="$JUDGE_HELPERS"
    if [ -n "$old_name" ]; then
        successor=$(найти_преемника "$old_sid" "$spawned_at")
        FLAG_FOR_SESSION="$old_sid" rotation_flag_put_extra дорабатывает "$old_helpers" 0 --successor "$successor"
    else
        rotation_flag_clear "старой смены нет — доработка не нужна"
    fi
    jlog_data role_refreshed "$old_sid" "роль $ROTATE_ROLE: преемник в '$ROLE_TMUX', старая '${old_name:-нет}'" \
        "$(jq -cn --arg r "$ROTATE_ROLE" --arg t "$ROLE_TMUX" --arg c "$ROTATE_CAUSE" \
            --argjson idle "$(( $(date +%s) - ROLE_IDLE_FROM ))" --argjson h "$(число_или_null "$old_helpers")" \
            '{"роль":$r, "tmux":$t, "причина":$c, "простой_роли_с":$idle, "помощников_у_старой":$h}')"
    # Помощников у старой может не быть вовсе: тогда она закрывается в этом же прогоне.
    [ -z "$old_name" ] || доработка_шаг
    приёмка_передачи "${SHIFT_SESSION_ID:-$SESSION_ID}" || return 1
    if весть_о_ротации_нужна "$ACCOUNT_ROTATION"; then
        jlog "rotation_done" "${SHIFT_SESSION_ID:-$SESSION_ID}" "ротация выполнена ($REASON): преемник поднят, приём передачи подтверждён; старая смена доводит помощников и закроется сама"
    fi
}
