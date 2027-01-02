#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/tg-dispatcher.sh — голосовые и вложения: передать обработчику, подобрать итог, скачать файл.
# Только функции: настройки, лок и цикл приёма — в точке входа, она же подключает файл.

# ── голос отдельным обработчиком ────────────────────────────────────────────
# Скачивание и расшифровка идут минуты, и цикл приёма на это время не принимал бы
# ничего. Приём кладёт сообщение в inbox/вложения/<message_id>.json, обработчик
# (voice-worker.sh, один на машину) пишет рядом <message_id>.done, а подбор на круге
# превращает итог во входящее под меткой приёма.
voice_lock_file() { echo "$LOG_DIR/locks/$SERVICE_LOCKS_SUBDIR/voice-worker.lock"; }

# Расшифровка уже во входящих по этому message_id?
voice_transcribed() {  # $1 = message_id
    [ -s "$INBOX_LOG" ] || return 1
    jq -e --arg mid "$1" 'select((.message_id|tostring) == $mid and (."вид" // "") == "расшифровка")' \
        "$INBOX_LOG" 2>/dev/null | grep -q .
}

# Известен ли этот message_id: в работе, ждёт подбора или уже расшифрован.
voice_known() {  # $1 = message_id
    local dir="$INBOX/вложения"
    if [ -e "$dir/$1.json" ] || [ -e "$dir/$1.done" ]; then return 0; fi
    voice_transcribed "$1"
}

voice_pending() {
    [ -n "$(find "$INBOX/вложения" -maxdepth 1 -name '*.json' -print -quit 2>/dev/null)" ]
}

# Обработчик поднимается, только если есть работа и лок свободен. Дескрипторы 3 и 9
# потомку закрыты: с fd 9 он держал бы лок диспетчера после его смерти.
voice_worker_start() {
    voice_pending || return 0
    ( flock -n 8 ) 8>> "$(voice_lock_file)" || return 0
    ( exec 3<&- 9>&-; setsid nohup bash "$HERE/voice-worker.sh" >> "$LOG_DIR/voice-worker.log" 2>&1 < /dev/null & )
}

voice_pickup() {
    local dir="$INBOX/вложения" done_file base mid json_file ok stage reason audio note tmp when f
    [ -d "$dir" ] || return 0
    while IFS= read -r done_file; do
        [ -n "$done_file" ] || continue
        base="${done_file%.done}"; mid="${base##*/}"; json_file="$base.json"
        if [ ! -r "$json_file" ]; then
            say "голос $mid: итог без исходного сообщения — убираю $done_file"
            rm -f "$done_file"; continue
        fi
        if voice_transcribed "$mid"; then
            say "голос $mid: дубль — расшифровка уже во входящих, пару убираю"
            rm -f "$json_file" "$done_file"; continue
        fi
        TS=$(jq -r '.inbox_ts' "$json_file")
        MSG=$(jq -c 'del(.inbox_ts)' "$json_file")
        MSG_ID="$mid"; CHAT="$TG_CHAT_ID"
        ok=$(jq -r '.ok' "$done_file"); stage=$(jq -r '."этап" // ""' "$done_file")
        reason=$(jq -r '."причина" // ""' "$done_file"); audio=$(jq -r '."аудио" // ""' "$done_file")
        note=$(jq -r '."пометка" // ""' "$done_file")
        when="$(date +%s.%N)"
        tmp="$INBOX/$TS.txt.tmp"
        if [ "$ok" = true ]; then
            TEXT=$(jq -r '."текст"' "$done_file"); WORDS="$TEXT"
            otdelit_sekret "$TS"
            printf '%s\n' "$WORDS" > "$tmp" && mv "$tmp" "$INBOX/$TS.txt"
            inbox_zhurnal "$WORDS" расшифровка
            delivery_mark attachment_done ok "message_id=$MSG_ID" "ts=$TS" "когда=$when"
            delivery_mark queued ok "message_id=$MSG_ID" "ts=$TS" "когда=$when"
            say "голосовое расшифровано: ${WORDS:0:120}"
            ack "$CHAT" "расшифровал голосовое: «${WORDS:0:600}»"
            KICK_TEXT="${WORDS:0:600}"
            [ ${#WORDS} -gt 600 ] && KICK_TEXT="$KICK_TEXT… (обрезано, полностью — в файле)"
            KICK="Владелец прислал ГОЛОСОВОЕ, расшифровка: $KICK_TEXT — полная версия в $INBOX/$TS.txt, прочитай и перенеси в $INBOX/обработано/. Аудио: $audio${note:+. Служебно, владельцу не пересказывай: $note}"
        else
            WORDS=$(слова_владельца "$MSG")
            printf '%s\n' "$MSG" > "$tmp" && mv "$tmp" "$INBOX/$TS.txt"
            inbox_zhurnal "$WORDS" расшифровка
            delivery_mark attachment_done error "message_id=$MSG_ID" "ts=$TS" "когда=$when" "почему=$stage"
            delivery_mark queued ok "message_id=$MSG_ID" "ts=$TS" "когда=$when"
            if [ "$stage" = "расшифровка" ]; then
                # Хвост причины: сама ошибка стоит в конце трейсбека, голова — путь и обвязка.
                say "голосовое НЕ расшифровано: $(tail_of "$reason" 200)"
                ack "$CHAT" "голосовое скачал, но расшифровать не смог: $(tail_of "$reason" 300). Продиктуйте текстом или я разберусь с контуром."
                KICK="Владелец прислал голосовое, но расшифровать не удалось: $(tail_of "$reason" 300). Файл: $audio — разберись с контуром голосовых (scripts/transcribe_voice.py --selftest) и ответь владельцу; сопроводительный JSON в $INBOX/$TS.txt, перенеси в $INBOX/обработано/."
            else
                say "вложение НЕ скачано: $reason"
                KICK="Владелец прислал вложение (голосовое)${WORDS:+ с подписью: ${WORDS:0:600}}, но скачать его не удалось: ${reason:0:300}. Координаты в $INBOX/$TS.txt — разберись и перенеси в $INBOX/обработано/."
                case "$reason" in
                    *"file is too big"*)
                        ack "$CHAT" "Файл до меня НЕ дошёл: файл больше 20 МБ — Telegram не отдаёт ботам такие. Пришли ссылку на облако или разбей на части меньше 20 МБ." ;;
                    *)
                        ack "$CHAT" "Файл до меня НЕ дошёл: ${reason:0:200}" ;;
                esac
            fi
        fi
        rm -f "$json_file" "$done_file"
        say "в очередь: $INBOX/$TS.txt (message_id=$MSG_ID)"
        dostavit_agentu "$TS" "$WORDS" "$KICK"
    done < <(find "$dir" -maxdepth 1 -name '*.done' -printf '%T@ %p\n' 2>/dev/null | sort -n | cut -d' ' -f2-)
}

# Вложение — файлом в $INBOX/файлы/: путь (или причина отказа) в DL, код в DL_RC. Владелец
# и собеседник качают одним шагом. Через python3, а не прямым запуском: exec-бит теряется
# при копировании (та же улика, что в razlozhit-harnes.sh про scp с Windows), и вложения
# молча перестали бы качаться.
# Код 4 — в файле ключ аккаунта: на диск он не лёг, в DL итог для account_key_settle.
skachat_vlozhenie() {  # $1 = файл с JSON сообщения, $2 = true: ключ аккаунта от этого человека принимаем
    local -a key_flag=()
    DL_RC=0
    if [ "${2:-}" = true ] && ! harness_off_now; then key_flag=(--принять-ключ); fi
    DL=$(python3 "$HERE/download_attachment.py" "$1" "${key_flag[@]}" 2>&1) || DL_RC=$?
    if [ "$DL_RC" != 4 ] || [ ${#key_flag[@]} != 0 ]; then return 0; fi
    if [ "${2:-}" = true ]; then
        DL=$(printf '%s' "$DL" | jq -c --arg t "$ACCOUNT_KEY_HARNESS_OFF" '.say = $t')
    elif account_key_channel_is_group; then
        DL=$(printf '%s' "$DL" | jq -c --arg t "$ACCOUNT_KEY_GROUP" '.say = $t')
    fi
}

# Отказ скачивания словами человека: Telegram не отдаёт ботам файлы больше 20 МБ.
prichina_nedokachki() {  # $1 = вывод download_attachment.py
    case "$1" in
        *"file is too big"*) echo "файл больше 20 МБ — Telegram не отдаёт ботам такие. Пришли ссылку на облако или разбей на части меньше 20 МБ." ;;
        *) echo "${1:0:200}" ;;
    esac
}
