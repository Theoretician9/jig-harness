#!/usr/bin/env bash
# Отправка владельцу для демонов, которые недоставленное повторяют следующим кругом.
#
# Код 4 tg_send.sh — отказ правил переписки (длина, самокомментарий): канал
# исправен, текст не годится, и тот же текст на следующем круге получит тот же
# отказ. Демоны принимали его за временный сбой и слали непроходной текст раз в
# минуту. Здесь отказ пишется событием ОДИН раз — замечания сторожа канала идут
# причиной, чтобы `events.py refusals` назвал и звонящего, и что поправить, — а
# звонящий по коду 4 закрывает весть, а не откладывает её.
#
#   source scripts/lib/channel_send.sh
#   channel_send <src> <доводы tg_send.sh…>                   → код tg_send.sh
#   channel_send_doc <src> <файл> <подпись> <текст> [ключи…]  → код последней отправки
#   channel_send_direct <src> <текст> [ключи двери…]          → 0 ушло, 1 не ушло, 3 канал заглушён
#
# Нужны PROJECT_DIR и LOG_DIR звонящего. CHANNEL_SEND_TIMEOUT — предел вызова двери, с.

# Журнала событий в неполной раскладке может не быть: под set -e весть владельцу терялась бы вместе с ним.
# shellcheck source=events.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/events.sh" || harness_event() { return 0; }

CHANNEL_RULES_REFUSED=4

channel_send() {
    local src="$1" err rc=0 reason
    shift
    err=$(mktemp)
    HARNESS_SENDER="$src" ${CHANNEL_SEND_TIMEOUT:+timeout "$CHANNEL_SEND_TIMEOUT"} \
        bash "$PROJECT_DIR/scripts/tg_send.sh" "$@" >/dev/null 2>"$err" || rc=$?
    if [ "$rc" = "$CHANNEL_RULES_REFUSED" ]; then
        # Замечания сторожа стоят до строки «tg_send: ОТКАЗ»; дальше — общий совет двери.
        reason=$(sed '/^tg_send: ОТКАЗ/,$d' "$err" | tr '\n' ' ' | cut -c1-300)
        HARNESS_LOG_DIR="$LOG_DIR" harness_event канал-отказы-правил "$src" channel.rules_refused error \
            "reason=${reason:-сторож канала не назвал причину}"
    fi
    rm -f "$err"
    return "$rc"
}

# Документ, которому мал потолок сообщения, уходит вложением через ту же дверь:
# обходить отказ правил нельзя, а подпись короткая и своя.
channel_send_doc() {
    local src="$1" doc="$2" caption="$3" text="$4" rc=0
    shift 4
    channel_send "$src" "$text" "$@" || rc=$?
    [ "$rc" = "$CHANNEL_RULES_REFUSED" ] || return "$rc"
    printf '%s\n' "$text" > "$doc"
    rc=0
    channel_send "$src" --file "$doc" --caption "$caption" "$@" || rc=$?
    return "$rc"
}

# Запасной путь: прямой запрос к Bot API, когда двери tg_send.sh нет физически. Отказ двери
# сюда не ведёт — обход отказа сделал бы правила канала пустыми. Вид решает маршрут той же
# таблицей, что у двери; таблица не прочиталась — весть идёт в чат. С ключом карточки (--task)
# весть тоже идёт в чат: карточку заводит дверь, а без неё работа осталась бы только под капотом.
CHANNEL_DIRECT_MAX=3900   # потолок Telegram 4096, остаток — пометке об обрезке

channel_send_direct() {
    local LC_ALL=C.UTF-8   # длина и срез — в знаках: под cron локаль C резала бы кириллицу по байтам
    local src="$1" text="$2" kind=авария card="" kinds token outcome=error rc=1 chars=${#2}
    shift 2
    while [ $# -gt 0 ]; do
        case "$1" in
            --вид) kind="${2:-авария}" ;;
            --task|--задача) card=1 ;;
        esac
        shift
    done
    if [ -n "${HARNESS_CHANNEL_MUTE:-}" ]; then
        echo "channel_send: канал заглушён ($HARNESS_CHANNEL_MUTE) — не отправлено" >&2
        return 3
    fi
    kinds="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/channel_kinds.py"
    if [ -z "$card" ] && [[ "$(python3 "$kinds" --разрешить "$kind" демон 2>/dev/null)" == *$'\t'капот ]] \
        && HARNESS_LOG_DIR="$LOG_DIR" HARNESS_SENDER="$src" python3 "$kinds" --записать "$kind" hood "$text"; then
        return 0
    fi
    # Отказ чтения молчит: его текст назвал бы путь файла ключа.
    token=$({ tr -d '[:space:]' < "${TG_TOKEN_FILE:-/nonexistent}"; } 2>/dev/null) || token=""
    if [ -z "${TG_CHAT_ID:-}" ] || [ -z "$token" ]; then
        echo "channel_send: КАНАЛ НЕ НАСТРОЕН (TG_CHAT_ID пуст либо файл TG_TOKEN_FILE пуст или не читается) — весть владельцу НЕ ушла" >&2
        return 1
    fi
    [ "$chars" -le "$CHANNEL_DIRECT_MAX" ] || text="${text:0:CHANNEL_DIRECT_MAX}
…(обрезано: знаков было $chars, полный текст — в журнале демона)"
    # URL с токеном — через stdin (curl -K -), не в argv: argv виден любому в ps.
    if printf 'url = "%s/bot%s/sendMessage"\n' "${TG_API_BASE:-https://api.telegram.org}" "$token" \
        | curl -s -m 20 -K - --data-urlencode "chat_id=$TG_CHAT_ID" --data-urlencode "text=$text" \
        | jq -e '.ok == true' >/dev/null 2>&1; then
        outcome=ok rc=0
    fi
    # Текста в событии нет: маска секретов живёт в двери, а двери здесь нет.
    HARNESS_LOG_DIR="$LOG_DIR" harness_event канал-прямой-путь "$src" channel.direct_send "$outcome" \
        "kind=$kind" "chars=$chars"
    return "$rc"
}
