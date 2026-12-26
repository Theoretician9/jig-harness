#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/tg-dispatcher.sh — ответы через Bot API: ack, квитанция «принял», повтор при отказе сети,
# весть со сроком, когда смена стоит на лимите.
# Только функции: настройки, лок и цикл приёма — в точке входа, она же подключает файл.

# Ack и отказ — прямым sendMessage: диспетчеру нельзя зависеть от tg_send.sh
# (тот может быть занят длинной отправкой), а провал ack не должен ронять цикл.
ack() {  # chat_id, текст
    # URL с токеном — через stdin (curl -K -), не в argv: argv виден любому в ps
    # (К-7, тот же приём, что в tg_send.sh).
    printf 'url = "%s/sendMessage"\n' "$API" \
        | curl -sS --max-time 10 -K - -X POST \
            --data-urlencode "chat_id=$1" \
            --data-urlencode "text=$2" >/dev/null 2>&1 \
        || say "ack не ушёл (сеть?) — цикл продолжает"
}

# Квитанция «принял» на входящее владельца — отметка-реакция на ЕГО сообщении, а не
# отдельный текст (слово владельца 26.11: служебное уходит под капот). Отказ API на
# реакцию (чат запрещает реакции, эмодзи не из списка) — прежний текст «принял: …»:
# квитанция должна дойти в любом случае. Событие delivery.ack пишется с полем
# method=reaction|text: метка сообщения (= имя файла во входящих), время приёма и
# отправки, id сообщения Telegram (для реакции его нет) или причина отказа. Без записи
# «владелец получил принял» нельзя было ни проверить, ни услышать сбой: ack() молчит
# об ответе Bot API. Текст ответа API не пишется — только message_id и description;
# stderr curl в журнал не идёт (там может быть адрес с токеном).
post_reaction() {  # chat_id, message_id → ответ Bot API; rc = rc curl
    # reaction — JSON-массив; собирает jq, чтобы эмодзи не ломало кавычки.
    printf 'url = "%s/setMessageReaction"\n' "$API" \
        | curl -sS --max-time 10 -K - -X POST \
            --data-urlencode "chat_id=$1" \
            --data-urlencode "message_id=$2" \
            --data-urlencode "reaction=$(jq -cn --arg e "${ACK_REACTION_EMOJI:-👍}" '[{type:"emoji",emoji:$e}]')" 2>/dev/null
}

post_text() {  # chat_id, текст → ответ Bot API; rc = rc curl
    printf 'url = "%s/sendMessage"\n' "$API" \
        | curl -sS --max-time 10 -K - -X POST \
            --data-urlencode "chat_id=$1" \
            --data-urlencode "text=$2" 2>/dev/null
}

# Повтор — только при отказе СЕТИ (curl rc≠0: таймаут 28, нет маршрута…). Ответ Bot API
# с ошибкой повторять нельзя: сообщение могло дойти, и владелец получил бы «принял»
# дважды. Квитанция идёт в фоне, пауза цикл не держит. Ответ — в stdout, rc — последний;
# поэтому say здесь — в stderr: её строка в stdout склеилась бы с ответом, и удачная
# со второй попытки реакция сочлась бы отказом (вдогонку — лишний текст).
retry_net() {  # попыток, команда… → ответ; повтор только при rc≠0
    local tries=$1 try rc=0 resp; shift
    for ((try = 1; try <= tries; try++)); do
        rc=0
        resp=$("$@") || rc=$?
        [ "$rc" -ne 0 ] || break
        [ "$try" -lt "$tries" ] || break
        say "квитанция: сеть не ответила (curl rc=$rc), повтор $try из $((tries - 1))" >&2
        sleep "${KVITANCIYA_PAUZA_S:-3}"
    done
    printf '%s' "$resp"
    return "$rc"
}

# Смена стоит на лимите подписки, и одно «принял» обещало бы скорый ответ. Владельцу — весть
# со сроком: одна на эпизод (срок сброса), повтор через LIMIT_REPLY_REPEAT_MIN или при новом
# сроке. Метку «сказано» ставит только принятая Telegram весть; замок — от двух квитанций разом.
# Адресат — личный чат владельца: у канала-группы это TG_OWNER_ID, подписку в группе не обсуждаем.
limit_reply() {
    local told="$LOG_DIR/limit-reply.told" episode chat="${TG_CHAT_ID:-}"
    [ "${chat:0:1}" != "-" ] || chat="${TG_OWNER_ID:-}"
    [ -n "$chat" ] || return 0
    python3 "$HERE/limit_mark.py" --лимит-держится >/dev/null 2>&1 || return 0
    episode=$(python3 "$HERE/limit_mark.py" --сброс-стоящей 2>/dev/null) || episode="срок неизвестен"
    (
        flock -w 30 7 || exit 0
        [ "$(cat "$told")" = "$episode" ] \
            && [ -n "$(find "$told" -mmin "-${LIMIT_REPLY_REPEAT_MIN:-360}")" ] && exit 0
        post_text "$chat" "Сообщение дошло, но смена сейчас стоит. $(python3 "$HERE/limit_mark.py" --весть-о-лимите)" \
            | jq -e '.ok == true' >/dev/null 2>&1 || { say "весть о лимите не ушла"; exit 0; }
        printf '%s\n' "$episode" > "$told"
    ) 7>>"$told"
}

kvitanciya() {  # chat_id, метка(TS), message_id, текст
    local resp="" rc=0 tg_id="" err="" outcome=ok method=reaction text_tries=3
    if [ -n "$3" ]; then
        resp=$(retry_net 3 post_reaction "$1" "$3") || rc=$?
    fi
    # Сеть не ответила на три реакции (до 36 с) — текст одной попыткой: ещё три растянули
    # бы квитанцию до 72 с, дальше срока сверки check-ack-receipts.py (60 с).
    [ "$rc" -eq 0 ] || text_tries=1
    # Успех реакции — .ok, не .result.message_id: ответ setMessageReaction — result:true.
    if [ -z "$3" ] || [ "$(printf '%s' "$resp" | jq -r '.ok' 2>/dev/null)" != true ]; then
        [ -z "$3" ] || say "квитанция на $3: реакция не встала, шлю текстом"
        method=text
        rc=0
        resp=$(retry_net "$text_tries" post_text "$1" "$4") || rc=$?
        tg_id=$(printf '%s' "$resp" | jq -r '.result.message_id // empty' 2>/dev/null || true)
        if [ -z "$tg_id" ]; then
            outcome=error
            err=$(printf '%s' "$resp" | jq -r '.description // empty' 2>/dev/null || true)
            err="${err:-нет ответа Bot API (curl rc=$rc)}"
            say "квитанция на $3 не ушла: ${err:0:120}"
        fi
    fi
    HARNESS_LOG_DIR="$LOG_DIR" harness_event доставка scripts/tg-dispatcher.sh delivery.ack "$outcome" \
        "ts=$2" "message_id=$3" "sent_at=$(date +%s.%N)" "tg_message_id=$tg_id" "error=$err" "method=$method"
}

# «Принял» не ждёт ответа Bot API: толчок сообщения идёт следом, а не после curl.
# Без дескрипторов 3 и 9 потомок не держит лок диспетчера после его смерти.
kvitanciya_async() { ( exec 3<&- 9>&-; kvitanciya "$@" ) & }
# То же на слово владельца: только ему следом уходит весть о лимите.
owner_receipt_async() { ( exec 3<&- 9>&-; kvitanciya "$@"; limit_reply ) & }

# Ссылка входа в панель шлётся БЕЗ предпросмотра: Telegram открывает ссылки
# сам, чтобы нарисовать карточку, и одноразовый вход сгорел бы до владельца
# (находка C4 ревью спеки панели 11.09.2026).
отправить_без_предпросмотра() {  # chat_id, текст
    printf 'url = "%s/sendMessage"\n' "$API" \
        | curl -sS --max-time 10 -K - -X POST \
            --data-urlencode "chat_id=$1" \
            --data-urlencode "text=$2" \
            --data-urlencode "disable_web_page_preview=true" >/dev/null 2>&1 \
        || say "ссылка панели не ушла (сеть?)"
}

# ── кнопки согласия ─────────────────────────────────────────────────────────
# Решения (что слать, принять ли нажатие) принимает lib/consent_buttons.py;
# здесь только ходьба в Bot API. Ответ API возвращается, а не выбрасывается:
# «отправлено» пишется лишь по нему.
bot_call() {  # $1=метод, дальше пары имя=значение
    local method="$1" kv; local -a args=()
    shift
    for kv in "$@"; do args+=(--data-urlencode "$kv"); done
    printf 'url = "%s/%s"\n' "$API" "$method" \
        | curl -sS --max-time 10 -K - -X POST "${args[@]}" 2>/dev/null
}
