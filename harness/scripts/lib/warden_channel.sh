#!/usr/bin/env bash
# shellcheck shell=bash
# Часть сторожа сессий (harness/demons/session-warden.sh) — журнал ротаций, вести владельцу, слова в панель, присмотр за ней.
# jlog, tg_send, сигналы (alert_task), проба личности смены, доставка текста агенту, пинок
# «подхвати работу» и panel_watch — агент выпал в оболочку или сессии нет.

# Запись события в журнал ротаций. jq собирает JSON сам — ручная склейка
# строк ломается на первой же кавычке в тексте.
jlog() {  # событие, сессия, детали
    jq -cn --arg ts "$(date -Is)" --arg ev "$1" --arg s "$2" --arg d "$3" \
        '{ts:$ts, event:$ev, session:$s, detail:$d}' >> "$ROTATION_LOG"
}

# То же событие с числами меры в поле data (спека 14.14): слова остаются в detail,
# числа — для отчёта владельцу, который берёт их jq, а не пересказом модели.
jlog_data() {  # событие, сессия, детали, JSON чисел
    jq -cn --arg ts "$(date -Is)" --arg ev "$1" --arg s "$2" --arg d "$3" --argjson data "$4" \
        '{ts:$ts, event:$ev, session:$s, detail:$d, data:$data}' >> "$ROTATION_LOG"
}

# Отправка владельцу. Успех ТОЛЬКО при ok:true (норма 01-SPEC §7) — лог
# «отправлено» без разбора ответа успехом не считается.
# Исход при лимите выбирается КЛЮЧОМ в месте вызова (владелец 17.10.2026):
# «--несмотря-на-лимит» — о смене сессии и о том, где нужны его руки;
# «--не-досылать» — весть, которая после обновления смысла не имеет; без ключа
# весть ложится в очередь досыла и уедет после обновления. Ключи идут ВТОРЫМ и
# далее доводами: tg_send "текст" --не-досылать.
tg_send() {
    local -x HARNESS_SENDER=harness/demons/session-warden.sh
    local text="$1" rc=0; shift || true
    # Звонящий, которому «ушло» и «придержано» не одно и то же, читает флаг: код 0
    # остаётся для всех прежних вызовов, у которых после `||` стоит жалоба на сбой.
    TG_SEND_HELD=0
    if [ -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        # Код берётся у САМОЙ двери: `rc=$?` после `if … fi` читает код
        # СОСТАВНОГО оператора, а `if` без `else` на ложном условии даёт 0.
        "$PROJECT_DIR/scripts/tg_send.sh" "$text" "$@" || rc=$?
        [ "$rc" = 0 ] && return 0
        # Код 3 — дверь придержала весть БЕЗ досыла (так позвали). Это
        # исполнение правила, а не сбой доставки: ни прямого curl, ни тревоги,
        # иначе обход двери сделал бы правило пустым.
        [ "$rc" = 3 ] && { TG_SEND_HELD=1; say "придержано дверью канала: ${HARNESS_CHANNEL_MUTE:-держится лимит подписки}"; return 0; }
        # Код 4 — отказ правил переписки (текст не годится, канал исправен): весть
        # уходит вложением через ту же дверь, в обход двери не ходим. Любой иной
        # код — сбой связи, вложение не поможет. Прямой путь ниже — только когда
        # двери нет вовсе.
        [ "$rc" = 4 ] || { say "канал не ответил (код $rc) — повторю позже"; return 1; }
        local doc="$LOG_DIR/весть-сторожа-$(date +%F-%H%M%S).md"
        printf '%s\n' "$text" > "$doc"
        say "текстом не прошло — шлю вложением $doc"
        "$PROJECT_DIR/scripts/tg_send.sh" "$@" --file "$doc" \
            --caption "Сторож сессий: весть во вложении" && return 0
        say "tg_send.sh отказал — сообщение не доставлено"
        return 1
    fi
    if [ -z "${TG_CHAT_ID:-}" ] || [ ! -s "${TG_TOKEN_FILE:-/nonexistent}" ]; then
        say "КАНАЛ НЕ НАСТРОЕН: TG_CHAT_ID/TG_TOKEN_FILE пусты — сообщение владельцу НЕ ушло"
        return 1
    fi
    # URL с токеном — через stdin (curl -K -), а не в argv: argv виден любому
    # в ps. Образец — scripts/tg_send.sh; здесь была копия с токеном наружу.
    local token; token=$(cat "$TG_TOKEN_FILE")
    printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" \
        | curl -s -m 20 -K - -X POST \
        --data-urlencode "chat_id=$TG_CHAT_ID" --data-urlencode "text=$text" \
        | jq -e '.ok == true' >/dev/null
}

# Зелёное («агент на месте») гасит задачу модели. Писателя может не быть
# (раскладка неполна) — сторож от этого не падает.
alert_task() {  # $@ = доводы писателя: --resolve <ключ>
    alert_task_rc "$@" || true
}
# С кодом писателя: отказ resolve не должен стирать память об отправленном.
alert_task_rc() {
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1
}

# ── Ключ события живой пробы личности (спека §6.2, K49) ─────────────────────
# Проба «назови метку» тратит вызовы модели, поэтому идёт не по расписанию, а
# когда изменилось то, от чего зависит личность: версия Claude Code, версия
# харнеса или байты носителей (по байтам, не по времени: touch ничего не меняет).
self_prompt_live_key() {
    local cli harness files f
    cli=$("${CLAUDE_BIN:-claude}" --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1 || true)
    harness=$(PYTHONPATH="$HARNESS_SCRIPTS/lib" python3 -c 'import config; print(open(config.version_file(), encoding="utf-8").read().strip())' 2>/dev/null | tr -d ' \n' || true)
    files=$(
        for f in "$PROJECT_DIR/scripts/claude-run.sh" "$PROJECT_DIR/scripts/self-prompt.py" \
                 "$PROJECT_DIR/scripts/lib/config.sh" "$PROJECT_DIR/scripts/claude-demon.sh" \
                 "$PROJECT_DIR/harness/config/launch-policy.yaml"; do
            [ -f "$f" ] && echo "$f"
        done
        find "$PROJECT_DIR/.claude/agents" -maxdepth 1 -name '*.md' -type f 2>/dev/null
        find "$PROJECT_DIR/harness/self" -type f 2>/dev/null
        # Эталон — там же, где его ищет сборщик (по умолчанию /etc/harness/self).
        find "${SELF_ETALON_DIR:-$(konf_koren)/self}" -type f 2>/dev/null
        true
    )
    # Порядок файлов не должен менять ключ, а путь — входить в него: перенос
    # содержимого из одного носителя в другой тоже событие.
    printf '%s+%s+%s\n' "${cli:-none}" "${harness:-none}" \
        "$(printf '%s\n' "$files" | LC_ALL=C sort | while IFS= read -r f; do
               [ -n "$f" ] && printf '%s %s\n' "${f#"$PROJECT_DIR"/}" "$(sha256sum < "$f" | cut -c1-64)"
           done | sha256sum | cut -c1-16)"
}

# Ключ другой, чем в состоянии, и за сутки запусков меньше 4 → один запуск
# пробы фоном. Потолок нужен при скачущем ключе (версия мигает, носитель правят
# в цикле); состояние пишет сама проба, когда метки названы, поэтому красная
# проба повторяется на следующем обходе — до потолка. Сторожа не роняет ничто.
self_prompt_live_check() {
    local key state runs now recent
    key=$(self_prompt_live_key 2>/dev/null || true)
    [ -n "$key" ] || return 0
    state="${SELF_PROMPT_LIVE_STATE:-$LOG_DIR/self-prompt-live.state}"
    runs="$LOG_DIR/self-prompt-live.runs"
    [ "$(cat "$state" 2>/dev/null || true)" != "$key" ] || return 0
    now=$(date +%s)
    recent=$(awk -v lim="$((now - 86400))" '$1 + 0 >= lim' "$runs" 2>/dev/null | wc -l || true)
    [ "${recent:-0}" -lt 4 ] || return 0
    # Проба тратит вызовы модели, а сторож — исключение выключателя фоновых:
    # её пускает обёртка. Погашенный запуск не пишется в потолок — иначе
    # выключатель съедал бы суточные попытки молча.
    "$HARNESS_SCRIPTS/run-background.sh" --разрешён self-prompt-live || return 0
    printf '%s %s\n' "$now" "$key" >> "$runs" || return 0
    say "проба личности: ключ события сменился ($key) — запуск"
    # 8>&- — фоновая проба живёт минуты и не должна держать лок сторожа:
    # иначе следующие обходы видят «лок занят» и выходят без действий.
    ( setsid nohup "$HARNESS_SCRIPTS/run-background.sh" self-prompt-live -- \
        bash "${SELF_PROMPT_LIVE_SH:-$HARNESS_SCRIPTS/self-prompt-live.sh}" --ключ "$key" \
        >/dev/null 2>&1 8>&- < /dev/null & ) || true
    return 0
}

# ── Сигнал «смена поднята без личности» по отметке хука (спека §6.2, Н-5) ────
# Хук SessionStart идёт под claude, а alert-task.py отказывает зовам из-под
# claude, поэтому хук кладёт отметку «<epoch> <причина>», а сигнал шлёт сторож —
# он демон, не под claude. Что уже отправлено, помнит сам (epoch отправленной
# отметки в файле под $LOG_DIR): потолок шума держим здесь, а не на дедупликации
# писателя. Битая отметка сигнала не даёт — мусор не должен стать задачей модели.
shift_self_mark_file() { printf '%s' "${SHIFT_SELF_MARK:-$LOG_DIR/shift-without-self.mark}"; }

shift_self_mark_state() { printf '%s' "${SHIFT_SELF_MARK_SENT:-$LOG_DIR/shift-without-self.sent}"; }

shift_self_mark_check() {
    local mark sent line epoch reason last key=session-state:shift-without-self
    mark=$(shift_self_mark_file); sent=$(shift_self_mark_state)
    last=$(head -n1 "$sent" 2>/dev/null | tr -d '\0' || true)
    if [ ! -e "$mark" ]; then
        if [ -n "$last" ]; then
            alert_task_rc --resolve "$key" || return 0
            : > "$sent" 2>/dev/null || true
        fi
        return 0
    fi
    line=$(head -n1 "$mark" 2>/dev/null | tr -d '\0' || true)
    [[ "$line" =~ ^([0-9]+)\ (.+)$ ]] || return 0
    epoch="${BASH_REMATCH[1]}"; reason="${BASH_REMATCH[2]}"
    [ "$epoch" != "$last" ] || return 0
    say "смена поднята без личности: $reason — сигнал"
    alert_task --key "$key" --title "Смена поднята без личности" --text "$reason" --watcher session-warden
    printf '%s\n' "$epoch" > "$sent" 2>/dev/null || true
    return 0
}

# Сессия агента обязана пережить выход агента: пока она умирала вместе с ним,
# ротация выбрасывала из tmux приаттаченного владельца (улика 13.08.2026).
# Новые сессии поднимаются с оболочкой и переживают выход сами; эта опция
# закрывает и те, что уже подняты старым способом — включая живую сейчас.
беречь_сессию() {
    tmux has-session -t "=$TMUX_SESSION" 2>/dev/null || return 0
    tmux set-option -t "$TMUX_SESSION" remain-on-exit on 2>/dev/null || true
}

# Сколько секунд панель ничего не выводила. Пока агент работает, TUI
# перерисовывается непрерывно; замолчал — значит ход закончен и ждёт ввода.
# `#{pane_activity}` в tmux 3.4 пуст. `#{session_activity}` тоже НЕ живое: оно
# обновляется при переключении окон, а не при выводе. Замер 11.09.2026 на
# работающем агенте: session_activity дало простой 772 мин, window_activity — 0.
# Ценой этой ошибки было правило «ход закончен И панель молчит»: второе условие
# всегда истинно, и «/exit» подавался по одному признаку — ровно тот обрыв хода
# посреди работы, против которого правило и вводилось 13.08.2026.
простой_панели() {
    local last sec
    last=$(tmux display-message -p -t "=$TMUX_SESSION:" '#{window_activity}' 2>/dev/null || echo 0)
    [ -n "$last" ] || last=0
    sec=$(( $(date +%s) - last ))
    [ "$sec" -lt 0 ] && sec=0
    printf '%s' "$sec"
}

# Кто пишет прямо сейчас: id свежайшего транскрипта проекта ("" — каталог ещё
# не найден или пуст). Каталог ищет основной поток (PROJECT_TRANSCRIPTS), эта
# функция зовётся уже после него — из ожидания смены.
свежий_id() {
    [ -n "${PROJECT_TRANSCRIPTS:-}" ] || return 0
    local f
    f=$(find "$PROJECT_TRANSCRIPTS" -mindepth 1 -maxdepth 1 -name '*.jsonl' -type f -printf '%T@ %p\n' 2>/dev/null \
        | sort -nr | head -1 | cut -d' ' -f2- || true)
    [ -n "$f" ] && basename "$f" .jsonl
}

# Текст агенту в tmux — ТОЛЬКО при живом claude/node в панели (Б-4б):
# в голой оболочке «Продолжай текущую задачу» исполнился бы как команды bash.
# Оба входа идут под общим локом двери. agent_prompt — служебный толчок (пауза
# владельца его держит), agent_rotation_prompt — «/exit» смены сессии: ротация
# паузой не гасится, иначе начатый выход застрял бы на полдороге.
agent_prompt() {  # текст
    local cmd; cmd=$(pane_cmd)
    case "$cmd" in
        claude|node) pane_kick_service "$1"; return $? ;;
    esac
    PANE_REFUSAL="в панели '$cmd', не claude/node"
    say "в панели '$cmd', не claude/node — текст агенту НЕ шлю (оболочка исполнила бы его как команды)"
    return 1
}

agent_rotation_prompt() {  # текст
    local cmd; cmd=$(pane_cmd)
    # «/exit» и «/clear» обрывают помощников процесса. Через эту функцию идут
    # ВСЕ такие команды сторожа — ворота стоят здесь, а не в каждом вызывающем.
    case "$1" in
        /exit|/clear)
            if ! rotation_helpers_gate; then
                PANE_REFUSAL="помощники"
                say "«$1» в панель НЕ подан: ${ROTATION_GATE_WORD:-идут помощники}"
                jlog "rotate_exit_held" "${SESSION_ID:-?}" "«$1» не подан: ${ROTATION_GATE_WORD:-идут помощники}"
                return 1
            fi ;;
    esac
    case "$cmd" in
        claude|node) pane_command text "$1"; return $? ;;
    esac
    say "в панели '$cmd', не claude/node — текст агенту НЕ шлю (оболочка исполнила бы его как команды)"
    return 1
}

# Возраст метки в секундах; пустая строка — в этой загрузке события не было. Метка
# старше загрузки говорит о сессии, которой уже нет, и новую глушить не должна.
# Время работы — из /proc/uptime: в контейнере LXC это его собственная загрузка,
# а btime ядра — загрузка хозяина. Не прочлось — судим по одному возрасту.
mark_age_this_boot() {  # $1 = файл метки
    local age uptime=""
    [ -f "$1" ] || return 0
    age=$(( $(date +%s) - $(stat -c '%Y' "$1") ))
    { read -r uptime _ < "${WARDEN_UPTIME_FILE:-/proc/uptime}"; } 2>/dev/null || true
    uptime="${uptime%%.*}"
    if [[ "$uptime" =~ ^[0-9]+$ ]] && [ "$age" -gt "$uptime" ]; then return 0; fi
    echo "$age"
}

# Возраст последнего пинка в секундах; пустая строка — пинка в этой загрузке не было.
возраст_пинка() { mark_age_this_boot "$KICK_STAMP"; }

подхватить_работу() {
    # Новая смена — прежний флаг ожидания ей не принадлежит; снимается на любом
    # пути пинка (полный перезапуск, --kick, дозор, подъём выпавшего агента).
    local had_flag=0 queue_out="" queue_numbers="" queue_note=""
    [ ! -e "$ROTATION_FLAG" ] || had_flag=1
    # Флаг «дорабатывает» принадлежит СТАРОЙ смене, а пинок идёт преемнику: снять его
    # значило бы вернуть старой канал и запуски помощников (спека 14.3 п. 6).
    [ "$(rotation_flag_read этап)" = дорабатывает ] || rotation_flag_clear "новая смена получает пинок"
    # Пинок зовут несколько рук сразу: сторож после ротации, sentinel после
    # загрузки, пусковой скрипт после подъёма юнитом. Кулдаун — чтобы свежая
    # сессия не получила три одинаковых поручения подряд и не начала работу
    # трижды. Уже пнули только что — считаем, что работа подхвачена.
    if пинок_подавлен "$(возраст_пинка)"; then
        say "пинок отдан недавно (кулдаун ${KICK_COOLDOWN_SEC:-120}с) — повтор не подаю"
        return 0
    fi
    # Пауза: TUI после запуска ещё рисуется и первые нажатия теряет.
    sleep "${AGENT_WAKE_DELAY:-5}"
    # Ждём именно агента: пусковой скрипт зовёт пинок сразу после создания
    # сессии, а claude в ней поднимается не мгновенно. Без ожидания пинок
    # уходил бы в оболочку, где agent_prompt его законно отвергает, — и
    # сессия оставалась бы у пустого приглашения при исправном коде.
    local waited=0
    while [ "$waited" -lt "${AGENT_START_TIMEOUT_SEC:-60}" ]; do
        case "$(pane_cmd)" in claude|node) break ;; esac
        sleep 5; waited=$((waited + 5))
    done
    # Порядок слов здесь — не стиль, а поведение смены. Владелец 13.09.2026:
    # «после лимита запуск должен быть мягкий, ты должен спокойно завершить
    # свою работу ты которую делал, по тем же принципам что мы делали, а не
    # хвататься за то что пишу». Прежний текст ставил входящие ПЕРЕД работой,
    # и поднятая сессия начинала с последнего сообщения вместо своего шага.
    # Срочное всё равно не потеряется: его поднимает свод входящих весами.
    #
    # Запуски помощников, отложенные хуком на время ротации, выпускаются сюда
    # списком: смена-преемник перезапускает их сама. Помечаются выпущенными
    # только после доставки пинка — не дошёл, значит остались в очереди.
    if [ -f "$HARNESS_SCRIPTS/hooks/rotation_queue_guard.py" ]; then
        queue_out=$(python3 "$HARNESS_SCRIPTS/hooks/rotation_queue_guard.py" --release 2>/dev/null) || queue_out=""
        queue_numbers=$(rotation_queue_numbers "$queue_out")
        queue_note=$(rotation_queue_note "$queue_out")
    else
        say "хука очереди нет на диске — отложенные запуски помощников не выпускаю"
    fi
    [ "$had_flag" = 0 ] && [ -z "$queue_note" ] || queue_note="$queue_note Разбери накопленное во входящих."
    # Весть о переходе — отдельным первым сообщением, ДО пинка: слепок прошлой смены читают
    # раньше STATE.md. Не дошла — пинок всё равно идёт, а слепок назван в журнале сторожа.
    [ -z "${HANDOVER_STUB_NOTE:-}" ] || pane_command text "$HANDOVER_STUB_NOTE" || say "весть о слепке в панель не ушла"
    if pane_command text "Ты — новая сессия после перезапуска. Прочитай STATE.md, последний docs/handover/SESSION-HANDOFF-*.md и CLAUDE.md$(shift_report_words ', назови владельцу в канал текущую задачу и следующий шаг') — и ПРОДОЛЖАЙ ТЕКУЩИЙ ШАГ с того места, где он оборвался. Входящие ($LOG_DIR/inbox/) разбери на ближайшем рубеже шага, не бросая его на полпути: срочное свод поднимет сам.$queue_note"; then
        date +%s > "$KICK_STAMP"
        [ -z "$queue_numbers" ] || python3 "$HARNESS_SCRIPTS/hooks/rotation_queue_guard.py" --mark $queue_numbers 2>/dev/null \
            || say "отложенные запуски не помечены выпущенными — выпущу снова"
        jlog "work_resumed" "${SESSION_ID:-?}" "новой сессии отдан пинок «подхвати работу»"
        say "новой сессии отдан пинок подхватить работу"
    else
        say "пинок «подхвати работу» НЕ отдан — сессия поднята, но стоит у пустого приглашения"
        return 1
    fi
}

# ── `--досмотр-выхода <сессия>`: дозор после сдачи ротации ──────────────────
# Улика 12.08.2026, 23:50–00:10 (снимок владельца). «/exit» подан в 23:50:32,
# сессия не закрылась ни к 23:53, ни к 23:58 — сторож поднял тревогу и вышел.
# А между 23:58 и 00:10 выход ВСЁ-ТАКИ случился: панель, созданная командой,
# закрылась вместе с агентом. Поднять преемника стало некому — cron приходит
# раз в 15 минут, и всё это время сообщение владельца лежало в inbox, а он
# видел «сессии агента не было совсем».
#
# Продлевать досмотр в самой ротации — лечить симптом: любой срок когда-нибудь
# окажется короче. Дыра здесь не в сроке, а в том, что уходя сторож не оставлял
# за собой никого. Теперь оставляет: дозор смотрит каждые 20с и поднимает
# преемника в тот же момент, когда панель освободилась.
агента_нет() {
    tmux has-session -t "=$TMUX_SESSION" 2>/dev/null || return 0
    case "$(pane_cmd)" in claude|node) return 1 ;; *) return 0 ;; esac
}

# ── 6б. Агент выпал в оболочку — самостоятельное состояние ──────────────────
# Не «не смогли доставить», а «работать некому». Порядок: засечь время →
# уважить приаттаченного владельца → по порогу поднять агента той же командой,
# что и ротация (AGENT_START_CMD) → сказать владельцу, но не чаще кулдауна.
#
# Удачный подъём — служебное, но агент, которого поднимают раз за разом, работает
# урывками: порог подъёмов за сутки идёт владельцу и карточкой. Служебная строка
# DEAD_STAMP не ставит — эта метка глушит аварию «агента нет».
report_revival() { # $1 = что было и что сделано
    local verdict; verdict=$(repeat_verdict agent-revived)
    say "агента поднял сам (повторы за сутки: $verdict)"
    case "$verdict" in
        тихо*)
            tg_send "$1" --вид служебное || say "строка о поднятом агенте не записана" ;;
        тревога*)
            if tg_send "Агент падает по кругу: за сутки поднимал его ${verdict#* } раз, причина не найдена. Последний случай: $1" \
                --вид авария --task session-warden:agent-flapping; then
                repeat_told agent-revived
            else
                say "весть о падениях по кругу не ушла — повторю на следующем подъёме"
            fi ;;
    esac
}
panel_watch() {
    early_exit_alarm
    pane_log_trim "$LOG_DIR" "${AGENT_PANE_LOG_MAX_KB:-5120}"
    PANE_STATE="$LOG_DIR/agent-pane.since"
    DEAD_STAMP="$LOG_DIR/agent-pane.told"
    if tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
        PANE_NOW=$(pane_cmd)
        CLIENTS=$(tmux list-clients -t "$TMUX_SESSION" 2>/dev/null | grep -c . || true)
        # Часы «агента нет с» заводятся ДО решения. Пока их заводила только ветка
        # «ждём», приаттаченный клиент останавливал и часы: отсчёт начинался заново
        # после его отключения, и порог не наступал никогда.
        pane_is_agent "$PANE_NOW" || [ -s "$PANE_STATE" ] || date +%s > "$PANE_STATE"
        SINCE=0
        [ -f "$PANE_STATE" ] && SINCE=$(cat "$PANE_STATE" 2>/dev/null || echo 0)
        # Простой панели: tmux помнит время последней активности сессии. Живой
        # человек за клиентом её обновляет, забытый ssh-клиент — нет.
        PANE_ACTIVITY=$(tmux display-message -p -t "$TMUX_SESSION" '#{window_activity}' 2>/dev/null || echo 0)
        PANE_IDLE_MIN=$(( ( $(date +%s) - ${PANE_ACTIVITY:-0} ) / 60 ))
        [ "$PANE_IDLE_MIN" -lt 0 ] && PANE_IDLE_MIN=0
        case "$(решение_по_панели "$PANE_NOW" "${CLIENTS:-0}" "$SINCE" "$(date +%s)" "$PANE_IDLE_MIN" "$OWNER_WAITING")" in
            ok)
                [ -f "$PANE_STATE" ] && rm -f "$PANE_STATE" "$DEAD_STAMP"
                say "в панели '$PANE_NOW' — агент на месте"
                alert_task --resolve session-warden:no-agent
                alert_task --resolve session-warden:early-exit
                if repeat_over agent-revived; then
                    alert_task --resolve session-warden:agent-flapping
                fi
                ;;
            человек)
                say "в панели '$PANE_NOW', но к сессии подключён владелец (клиентов: $CLIENTS, простой ${PANE_IDLE_MIN} мин) — не вмешиваюсь"
                ;;
            сказать)
                # Человек в панели работает — команду туда не шлём. Но агента нет
                # дольше порога, и молчать об этом нельзя: харнес стоит.
                MIN_OUT=$(( ( $(date +%s) - SINCE ) / 60 ))
                say "агента нет ${MIN_OUT} мин, но в панели работает человек (простой ${PANE_IDLE_MIN} мин) — не вмешиваюсь, говорю в канал"
                if ! подавлен_кулдауном "$(mark_age_this_boot "$DEAD_STAMP")" $(( AGENT_DEAD_COOLDOWN_MIN * 60 )); then
                    tg_send "Агента нет ${MIN_OUT} мин: в tmux-панели '$PANE_NOW'. Сам не поднимаю — в панели кто-то работает (последняя активность ${PANE_IDLE_MIN} мин назад), команда испортила бы ваш ввод. Поднять: sudo -u $AGENT_USER -H systemctl restart harness-agent" --вид авария \
                        && date +%s > "$DEAD_STAMP" \
                        || say "сигнал о простое агента не ушёл"
                fi
                ;;
            ждём)
                [ -s "$PANE_STATE" ] || date +%s > "$PANE_STATE"
                say "в панели '$PANE_NOW' (не claude) — засёк время, порог ${AGENT_DEAD_MIN} мин"
                ;;
            поднять)
                MIN_OUT=$(( ( $(date +%s) - SINCE ) / 60 ))
                say "агент выпал в оболочку: в панели '$PANE_NOW' уже ${MIN_OUT} мин, клиентов нет — поднимаю"
                if start_agent; then
                    jlog "agent_revived" "${SESSION_ID:-?}" "панель '$PANE_NOW' ${MIN_OUT} мин, поднят $AGENT_START_CMD"
                    подхватить_работу || true
                    rm -f "$PANE_STATE"
                    report_revival "Агент выпадал в оболочку (в панели было '$PANE_NOW' ${MIN_OUT} мин) — поднял сам командой «$AGENT_START_CMD». Если это вы выходили из сессии: выход из tmux — Ctrl+B затем D, а Ctrl+C закрывает агента."
                else
                    jlog "agent_revive_failed" "${SESSION_ID:-?}" "команда «$AGENT_START_CMD» не подняла claude"
                    tg_send "Агент выпал в оболочку, и поднять его командой «$AGENT_START_CMD» не удалось за ${AGENT_START_TIMEOUT_SEC}с. Нужны ваши руки: sudo -u $AGENT_USER -H tmux attach -t $TMUX_SESSION" \
                        --вид авария --task session-warden:no-agent || say "и сигнал не ушёл"
                    WARDEN_RC=1
                fi
                ;;
        esac
    else
        # Сессии нет вовсе — с тех пор как её создают КОМАНДОЙ, это обычный вид
        # смерти агента: вышел — закрылась панель, а с ней и сессия. Юнит её не
        # вернёт (штатный выход = rc 0, у юнита Restart=on-failure), значит это
        # работа сторожа. Раньше здесь была только строчка в лог — самый глухой
        # вид простоя из возможных.
        say "tmux-сессии '$TMUX_SESSION' нет — агента нет вовсе, поднимаю сессию с агентом"
        if start_agent; then
            jlog "agent_revived" "${SESSION_ID:-?}" "сессии не было — поднята вместе с агентом ($AGENT_START_CMD)"
            подхватить_работу || true
            # Карточка — прямо писателю: ключ --task дверь берёт только у аварии.
            alert_task --key session-warden:no-agent --watcher session-warden --title "Сессии агента не было совсем — поднята заново" \
                --text "Панель закрылась вместе с агентом, сторож поднял её командой «$AGENT_START_CMD»; причину назвать"
            report_revival "Сессии агента не было совсем (панель закрылась вместе с ним) — поднял заново командой «$AGENT_START_CMD»."
        else
            jlog "agent_revive_failed" "${SESSION_ID:-?}" "сессии не было, поднять её с агентом не удалось"
            refusal_hint
            WARDEN_RC=1
        fi
    fi
}
