#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/tg-dispatcher.sh — ключ аккаунта подписки: убрать из сообщения, проверить, спросить кнопкой.
# Только функции: настройки, лок и цикл приёма — в точке входа, она же подключает файл.
# Решает lib/account_key_intake.py; здесь — порядок и Bot API. Ключ идёт только через stdin.

ACCOUNT_KEY_REFUSED="Ключи аккаунтов принимаю только от владельца. Не сохранил — удали сообщение с ключом."

# В группе ключ видели другие, поэтому отказ и владельцу. Ответ один для всех: кто прислал, судить незачем.
ACCOUNT_KEY_GROUP="Ключи аккаунтов в группе не принимаю: этот ключ видели другие. Не сохранил — отзови его и удали сообщение. Новый владелец присылает мне в личный чат."
ACCOUNT_KEY_ONLY="Отсюда беру только ключ аккаунта. Остальное пиши в рабочий чат."

ACCOUNT_KEY_HARNESS_OFF="Харнес выключен: ключ не сохранил. Включи и пришли ещё раз."

account_key_py() { python3 "$HERE/lib/account_key_intake.py" "$@" 2>>"$DISPATCH_LOG"; }

account_key_channel_is_group() { [ "${TG_CHAT_ID:0:1}" = "-" ]; }

# Зовётся до первой записи о сообщении в журнал: ниже MSG, TEXT и WORDS ключа уже не несут,
# исходное остаётся в KEY_MSG. Чистка не удалась — слова теряются, ключ наружу не идёт.
account_key_scrub() {
    local clean
    KEY_MSG=""
    [[ $MSG == *sk-ant-o* ]] || return 0
    clean=$(printf '%s' "$MSG" | account_key_py scrub) && [ -n "$clean" ] || {
        say "сообщение $MSG_ID: ключ аккаунта не отделён — слова отброшены"
        clean='{"text":"[сообщение с ключом аккаунта отброшено: разбор ключей недоступен]"}'
    }
    [ "$clean" != "$MSG" ] || return 0
    KEY_MSG="$MSG"
    MSG="$clean"
    TEXT=$(printf '%s' "$MSG" | jq -r '.text // empty')
    WORDS=$(слова_владельца "$MSG")
}

# Чужое сообщение несёт ключ или похожий на него файл. Файл не качается: судим по имени и подписи.
account_key_foreign() {
    [ -z "$KEY_MSG" ] || return 0
    printf '%s' "$MSG" | jq -e '.document and ((.document.file_size // 0) <= 4096)
        and ([.document.file_name, .caption] | map(. // "") | join(" ") | test("oauth|token|claude|ключ|токен"; "i"))' \
        >/dev/null 2>&1
}

# Отложенный ключ: живой вызов идёт до минуты, поэтому в фоне, цикл приёма его не ждёт.
account_key_offer() {  # $1=chat_id, $2=message_id сообщения с ключом, $3=номер кнопки, $4=подпись
    local verdict text markup resp="" try
    verdict=$(account_key_py check "$LOG_DIR" "$3" "$4") \
        || verdict='{"text":"Проверить ключ не смог: сбой у меня. Пришли ещё раз позже.","wipe":false}'
    text=$(printf '%s' "$verdict" | jq -r '.text')
    markup=$(printf '%s' "$verdict" | jq -r '.reply_markup // empty')
    if [ -z "$markup" ]; then
        ack "$1" "$text"
    else
        for try in 1 2 3; do
            resp=$(bot_call sendMessage "chat_id=$1" "text=$text" "reply_markup=$markup") || resp=""
            printf '%s' "$resp" | jq -e '.ok == true' >/dev/null 2>&1 && break
            say "вопрос о ключе аккаунта не ушёл, попытка $try"
            sleep 5
        done
        if ! printf '%s' "$resp" | python3 "$HERE/lib/account_buttons.py" key-offered "$LOG_DIR" "$3" \
                "$(printf '%s' "$verdict" | jq -r '.label')" "$(printf '%s' "$verdict" | jq -r '.org')" >>"$DISPATCH_LOG" 2>&1; then
            say "вопрос о ключе аккаунта не записан"
            account_key_py drop "$3" >/dev/null || say "отложенный ключ аккаунта не удалён"
            ack "$1" "Кнопку подключения записать не удалось — пришли ключ ещё раз."
            return 0
        fi
        account_key_py newest "$LOG_DIR" "$3" >/dev/null || say "прежний вопрос о ключе аккаунта не закрыт"
    fi
    say "ключ аккаунта из сообщения $2 проверен, ответ отправлен"
    [ "$(printf '%s' "$verdict" | jq -r '.wipe')" = true ] || return 0
    resp=$(bot_call deleteMessage "chat_id=$1" "message_id=$2") || resp=""
    printf '%s' "$resp" | jq -e '.ok == true' >/dev/null 2>&1 \
        || ack "$1" "Удали сообщение с ключом сам: у меня нет на это права."
}

# Итог разбора ключа (take или загрузчик вложений). 0 — сообщение исчерпано, 1 — в нём есть слова для смены.
account_key_settle() {  # $1=chat_id, $2=message_id, $3=JSON итога
    local say_text label nonce
    say_text=$(printf '%s' "$3" | jq -r '.say // empty')
    label=$(printf '%s' "$3" | jq -r '.label // empty')
    [ -z "$say_text" ] || ack "$1" "$say_text"
    while IFS= read -r nonce; do
        [ -n "$nonce" ] || continue
        ( exec 3<&- 9>&-; account_key_offer "$1" "$2" "$nonce" "$label" ) &
    done < <(printf '%s' "$3" | jq -r '.nonces[]?')
    say "ключ аккаунта в сообщении $2: ${say_text:-отложено $(printf '%s' "$3" | jq -r '.nonces | length')}"
    printf '%s' "$3" | jq -e '.only' >/dev/null 2>&1
}

# Ключ в словах владельца или собеседника с полными правами. Ответ — как у account_key_settle.
account_key_take() {  # $1=chat_id
    local verdict
    if harness_off_now; then
        ack "$1" "$ACCOUNT_KEY_HARNESS_OFF"
        return 1
    fi
    verdict=$(printf '%s' "$KEY_MSG" | account_key_py take) \
        || verdict='{"say":"Ключ не сохранил: сбой у меня. Пришли ещё раз позже."}'
    account_key_settle "$1" "$MSG_ID" "$verdict"
}

# Ключ в словах, пришедших в группу: отказ любому. 0 — кроме ключа в сообщении ничего нет.
account_key_refuse() {  # $1=chat_id
    local verdict
    verdict=$(printf '%s' "$KEY_MSG" | account_key_py refuse "$ACCOUNT_KEY_GROUP") \
        || verdict=$(jq -cn --arg t "$ACCOUNT_KEY_GROUP" '{say:$t}')
    account_key_settle "$1" "$MSG_ID" "$verdict"
}

# Канал — группа, а ключ прислан боту в личный чат: владельца и собеседника с полными правами
# узнаёт тот же судья, что в группе. 0 — сообщение исчерпано; прочее из личного чата идёт прежним путём.
account_key_private() {  # $1=chat_id
    local who tmp
    account_key_channel_is_group || return 1
    printf '%s' "$MSG" | jq -e '.chat.id == .from.id' >/dev/null 2>&1 || return 1
    [ -n "$KEY_MSG" ] || printf '%s' "$MSG" | jq -e '.document and ((.document.file_size // 0) <= 4096)' >/dev/null 2>&1 || return 1
    who=$(printf '%s' "$MSG" | jq -c --arg chat "$TG_CHAT_ID" '.chat.id = $chat' | python3 "$HERE/lib/consent_buttons.py" \
        sender "$TG_CHAT_ID" "${TG_OWNER_ID:-}" "${TG_GROUP_SPEAKERS:-}" "$LOG_DIR" 2>>"$DISPATCH_LOG") || return 1
    [ "$who" = "{}" ] || printf '%s' "$who" | jq -e '.full == true' >/dev/null 2>&1 || return 1
    if [ -n "$KEY_MSG" ]; then
        account_key_take "$1" || ack "$1" "$ACCOUNT_KEY_ONLY"
        return 0
    fi
    tmp="$INBOX/$(date +%s.%N).json.tmp"
    printf '%s' "$MSG" > "$tmp"
    skachat_vlozhenie "$tmp" true
    rm -f "$tmp"
    if [ "$DL_RC" != 4 ]; then
        ack "$1" "Ключа аккаунта в файле не нашёл. $ACCOUNT_KEY_ONLY"
    elif ! account_key_settle "$1" "$MSG_ID" "$DL"; then
        ack "$1" "$ACCOUNT_KEY_ONLY"
    fi
}

# Где стоит вопрос о ключе: в канале-личке — сам канал, при канале-группе — личный чат нажавшего.
account_key_chat() {  # $1=callback_query
    printf '%s' "$1" | jq -r --arg chat "$TG_CHAT_ID" \
        'if ($chat | startswith("-")) and .message.chat.id == .from.id then .from.id else $chat end'
}

# Ключ, оставшийся без вопроса, и вопрос без ответа дольше суток. Python зовётся, только если ждёт хоть один.
account_key_sweep() {
    local line
    compgen -G "${SECRETS_DIR:-}/account-key-wait-*" >/dev/null || return 0
    while IFS= read -r line; do
        say "уборка ключей аккаунта: $line"
        ack "$TG_CHAT_ID" "$line"
    done < <(account_key_py sweep "$LOG_DIR" | jq -r '.say[]?')
}

# Ответ на вопрос о ключе: дверь профилей делает живой вызов, поэтому в фоне. Не подключилось —
# вопрос с кнопкой остаётся на месте, причина уходит отдельным сообщением.
account_key_answer() {  # $1=connect|decline, $2=chat_id, $3=message_id вопроса, $4=номер кнопки
    local verdict text
    verdict=$(account_key_py "$1" "$LOG_DIR" "$4") \
        || verdict='{"text":"Ответ исполнить не вышло: сбой у меня. Нажми ещё раз.","done":false}'
    text=$(printf '%s' "$verdict" | jq -r '.text')
    [ -n "$text" ] || return 0
    say "ответ на вопрос о ключе аккаунта: $text"
    if printf '%s' "$verdict" | jq -e '.done' >/dev/null 2>&1; then
        bot_call editMessageText "chat_id=$2" "message_id=$3" "text=$text" >/dev/null || ack "$2" "$text"
    else
        ack "$2" "$text"
    fi
}
