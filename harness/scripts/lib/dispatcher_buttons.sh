#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/tg-dispatcher.sh — кнопки: отправить запрос согласия, разобрать нажатие.
# Только функции: настройки, лок и цикл приёма — в точке входа, она же подключает файл.

# Запрос без «отправлено» шлётся на каждом круге, пока не выйдет срок.
consent_send_pending() {
    local row nonce target resp text markup document
    while IFS= read -r row; do
        nonce=$(printf '%s' "$row" | jq -r '.nonce')
        target=$(printf '%s' "$row" | jq -r '.target')
        text=$(printf '%s' "$row" | jq -r '.text')
        markup=$(printf '%s' "$row" | jq -r '.reply_markup')
        document=$(printf '%s' "$row" | jq -r '.document // empty')
        if [ -n "$document" ]; then
            resp=$(bot_document "$document" "$text" "$markup") || resp=""
        else
            resp=$(bot_call sendMessage "chat_id=$TG_CHAT_ID" "text=$text" "reply_markup=$markup") || resp=""
        fi
        if ! printf '%s' "$resp" | python3 "$HERE/lib/consent_buttons.py" sent "$LOG_DIR" "$nonce" "$target" >/dev/null; then
            say "запрос согласия ${nonce:0:8} не отправлен (отправлю на следующем круге)"
        fi
    done < <(python3 "$HERE/lib/consent_buttons.py" unsent "$LOG_DIR" "${SECRETS_DIR:-}" 2>>"$DISPATCH_LOG")
}

# Вопрос с вложением — одно сообщение: кнопка без полного списка под ней была бы согласием вслепую.
# Вложение идёт потоком, а не файлом: файл сессия успела бы подменить до отправки.
bot_document() {  # $1 = текст вложения, $2 = подпись, $3 = кнопки
    printf '%s\n' "$1" \
        | curl -sS --max-time 30 -K <(printf 'url = "%s/sendDocument"\n' "$API") -X POST \
            --form-string "chat_id=$TG_CHAT_ID" --form-string "caption=$2" --form-string "reply_markup=$3" \
            -F "document=@-;filename=spisok.txt;type=text/plain" 2>/dev/null
}

# Нажатие кнопки. Решение пишет судья ДО ответа и правки (а persist_offset зовёт
# цикл после): сбой между ними даёт повтор нажатия, а не потерянное решение.
# Любой сбой вызовов — в лог; возврат всегда 0, иначе set -e уронит канал.
handle_callback() {  # $1 = update
    local cb cb_id verdict edit_text chat message_id resp kick target key_nonce key_chat choice speaker speaker_no out actor="${TG_OWNER_ID:-}"
    local -a edit
    cb=$(printf '%s' "$1" | jq -c '.callback_query')
    cb_id=$(printf '%s' "$cb" | jq -r '.id // empty')
    # Префикс a: — выбор аккаунта (свой судья и свой журнал), остальное — согласие.
    # Канал и владелец — разные ключи: в группе chat.id группы ≠ from.id человека.
    # Кнопки аккаунта и виджета собеседник с полными правами жмёт наравне с владельцем.
    case "$(printf '%s' "$cb" | jq -r '.data // empty')" in
        w:*|a:*) actor=$(printf '%s' "$cb" | python3 "$HERE/lib/consent_buttons.py" actor "$LOG_DIR" "$TG_CHAT_ID" "$actor" 2>>"$DISPATCH_LOG") || actor="${TG_OWNER_ID:-}" ;;
        k:*) key_chat=$(account_key_chat "$cb")   # вопрос о ключе стоит в личном чате и при канале-группе
             actor=$(printf '%s' "$cb" | jq -c --arg chat "$TG_CHAT_ID" '.message.chat.id = $chat' \
                 | python3 "$HERE/lib/consent_buttons.py" actor "$LOG_DIR" "$TG_CHAT_ID" "$actor" 2>>"$DISPATCH_LOG") || actor="${TG_OWNER_ID:-}" ;;
    esac
    case "$(printf '%s' "$cb" | jq -r '.data // empty')" in
        w:*) verdict=$(printf '%s' "$cb" | TG_CHAT_ID="$TG_CHAT_ID" TG_OWNER_ID="$actor" TG_TOKEN_FILE="$TG_TOKEN_FILE" TG_API_BASE="${TG_API_BASE:-}" python3 "$HERE/lib/widget_buttons.py" press "$LOG_DIR" 2>>"$DISPATCH_LOG") || verdict='{}'; say "кнопка виджета: $(printf '%s' "$verdict" | jq -r '.log // "без пояснения"' 2>/dev/null)"; return 0 ;;  # ответ на нажатие даёт судья: второй answerCallbackQuery Bot API отверг бы
        a:*) verdict=$(printf '%s' "$cb" | python3 "$HERE/lib/account_buttons.py" judge "$LOG_DIR" "$TG_CHAT_ID" "$actor" 2>>"$DISPATCH_LOG") ;;
        k:*) verdict=$(printf '%s' "$cb" | python3 "$HERE/lib/account_buttons.py" key-judge "$LOG_DIR" "$key_chat" "$actor" 2>>"$DISPATCH_LOG") ;;
        *)   verdict=$(printf '%s' "$cb" | python3 "$HERE/lib/consent_buttons.py" judge "$LOG_DIR" "$TG_CHAT_ID" "${SECRETS_DIR:-}" "${TG_OWNER_ID:-}" 2>>"$DISPATCH_LOG") ;;
    esac || verdict='{"answer":"Сбой, нажми ещё раз","log":"судья нажатий упал"}'
    printf '%s' "$verdict" | jq -e . >/dev/null 2>&1 || verdict='{"answer":"Сбой, нажми ещё раз","log":"судья нажатий ответил не JSON"}'
    say "кнопка: $(printf '%s' "$verdict" | jq -r '.log // "без пояснения"')"
    if [ -n "$cb_id" ]; then
        resp=$(bot_call answerCallbackQuery "callback_query_id=$cb_id" \
                   "text=$(printf '%s' "$verdict" | jq -r '.answer')") || resp=""
        printf '%s' "$resp" | jq -e '.ok == true' >/dev/null 2>&1 || say "answerCallbackQuery не прошёл: ${resp:0:120}"
    fi
    # Вопрос о ключе аккаунта: ответ исполняется фоном, «Нет» ждёт идущее «Да».
    for choice in connect decline; do
        key_nonce=$(printf '%s' "$verdict" | jq -r --arg c "$choice" '.[$c] // empty')
        [ -z "$key_nonce" ] || ( exec 3<&- 9>&-; account_key_answer "$choice" "$key_chat" "$(printf '%s' "$cb" | jq -r '.message.message_id')" "$key_nonce" ) &
    done
    # Нажатие владельца будит смену так же, как его сообщение: иначе решение лежит
    # в журнале, а смена о нём не знает.
    kick=$(printf '%s' "$verdict" | jq -r '.kick // empty') || kick=""
    [ -z "$kick" ] || agent_kick "$kick" || say "пинок о нажатии не прошёл"
    # «Да» на вопрос о собеседнике исполняет диспетчер: id кладётся в файл агента (паспорт root-овый,
    # писать в него нечем), список перечитывается. «Нет» — тишина на сутки от нажатия.
    # Запись не вышла — владельцу «Не записал», отметка старится, следующее слово спросит снова.
    speaker=$(printf '%s' "$verdict" | jq -r '.speaker // empty')
    speaker_no=$(printf '%s' "$verdict" | jq -r '.speaker_no // empty')
    if [[ $speaker =~ ^[0-9]{1,15}$ ]]; then
        if out=$(python3 "$HERE/lib/consent_buttons.py" speaker-add "${HARNESS_PANEL_STATE:-$PANEL_STATE_DIR}/group-speakers" "$speaker" 2>&1); then
            say "собеседник $speaker добавлен в group-speakers"
            sobesedniki_prochitat
        else
            say "собеседник $speaker не записан: ${out:0:200}"
            touch -d '2 days ago' "$LOG_DIR/speaker-ask-$speaker.told"
            verdict=$(printf '%s' "$verdict" | jq -c --arg why "Не записал: ${out:0:200}" '.edit = $why')
        fi
    fi
    if [[ $speaker_no =~ ^[0-9]{1,15}$ ]]; then touch "$LOG_DIR/speaker-ask-$speaker_no.told"; fi
    edit_text=$(printf '%s' "$verdict" | jq -r '.edit // empty')
    if [ -n "$edit_text" ]; then
        chat=$(printf '%s' "$cb" | jq -r '.message.chat.id // empty')
        message_id=$(printf '%s' "$cb" | jq -r '.message.message_id // empty')
        # У документа текста нет, только подпись: editMessageText Telegram на нём отвергает.
        edit=(editMessageText text)
        ! printf '%s' "$cb" | jq -e '.message.document' >/dev/null 2>&1 || edit=(editMessageCaption caption)
        resp=$(bot_call "${edit[0]}" "chat_id=$chat" "message_id=$message_id" "${edit[1]}=$edit_text") || resp=""
        printf '%s' "$resp" | jq -e '.ok == true' >/dev/null 2>&1 || say "${edit[0]} не прошёл: ${resp:0:120}"
    fi
    # Выбор аккаунта уже записан судьёй; переключает дверь фоном и ждать её нельзя:
    # она ждёт, пока помощники закончат. Без дескрипторов 3 и 9 потомок не держит лок диспетчера.
    # Аварийная кнопка — та же дверь с «--аварийно»: сторож сменит сессию без передачи дел.
    target=$(printf '%s' "$verdict" | jq -r '.target // empty')
    if [ -n "$target" ]; then
        choice=--хочу
        [ "$(printf '%s' "$verdict" | jq -r '.emergency // false')" != true ] || choice=--аварийно
        ( exec 3<&- 9>&-; setsid nohup python3 "$PROJECT_DIR/scripts/account-switch.py" "$choice" "$target" \
            >> "$LOG_DIR/account-switch.out" 2>&1 < /dev/null & )
        say "выбран аккаунт $target ($choice) — дверь переключения позвана"
    fi
    return 0
}
