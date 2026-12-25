#!/usr/bin/env bash
#
# server-hygiene.sh — обёртка cron над server_hygiene_check.py.
#
# Что держит: ежесуточную проверку потолков машины и сервисов (диск, своп,
# swappiness, mem_limit/restart/порты compose). Сама логика — в
# server_hygiene_check.py рядом; обёртка отвечает за конфиги, канал и метку.
#
# Откуда взята: собрана для стартового пакета; проверка — живой скрипт
# боевого сервера (улики в его шапке: своп 91% 08.08, полстека после
# перезагрузки 05.07, открытые наружу MySQL/Redis/RabbitMQ/Vault 03.08).
#
# Чем доказывается: больным случаем на приёмке — временно vm.swappiness=60
# → завтрашний прогон называет нарушение и шлёт его владельцу.
#
# Различение исходов — по коду выхода проверки:
#   0 — чисто: метка, тишина в канал (сводку каждое утро шлёт heartbeat-watch);
#   1 — НАРУШЕНИЯ хозяйства: проверка отработала (метка ставится), карточка смене;
#   4 — среди нарушений порт наружу или сертификат: весть владельцу аварией;
#   ≥2 — проверка сама сломана: метки НЕТ, сигнал владельцу сразу (плюс
#        heartbeat-watch назовёт демона по имени завтра утром).
set -euo pipefail

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { echo "server-hygiene: нет $INSTALL_CONF — установка не завершена (01-SPEC §0)"; exit 1; }
[ -r "$HARNESS_CONF" ] || { echo "server-hygiene: нет $HARNESS_CONF — скопируйте harness/config/harness.conf в $(konf_koren)/"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit
: "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}" "${LOG_DIR:?пуст LOG_DIR}"

# Один прогон за раз (Д-10, единый паттерн демонов). Лок — сервисный каталог.
LOCK_FILE="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}/server-hygiene.lock"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>>"$LOCK_FILE"
flock -n 9 || { say "прогон уже идёт (лок $LOCK_FILE) — выхожу"; exit 0; }

# Зелёное гасит задачу модели; нет писателя — сторож не падает.
alert_task() {  # $@ = доводы писателя: --resolve <ключ>
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1 || true
}

tg_send() {  # $1 = текст, $2 $3 = --task <ключ задачи модели>; успех только при ok:true (норма 01-SPEC §7)
    local -x HARNESS_SENDER=harness/demons/server-hygiene.sh
    local text="$1"; shift
    if [ -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        # Дверь зовётся БЕЗ ключей: при лимите она кладёт весть в очередь
        # досыла и отвечает нулём — нарушения гигиены (И-3) обязаны дойти,
        # пусть и после обновления.
        # Отказ двери тексту (потолок длины сторожа канала) — не повод её
        # обойти: отчёт — документ, он уходит вложением через ту же дверь.
        # Прямой путь ниже — только когда двери нет вовсе.
        # Ключ задачи идёт ДО текста: дверь судит длину по последнему доводу.
        "$PROJECT_DIR/scripts/tg_send.sh" "$@" "$text" && return 0
        local doc="$LOG_DIR/гигиена-$(date +%F).md"
        printf '%s\n' "$text" > "$doc"
        say "текстом не прошло — шлю вложением $doc"
        "$PROJECT_DIR/scripts/tg_send.sh" --file "$doc" \
            --caption "Гигиена сервера: отчёт во вложении" --вид авария && return 0
        say "tg_send.sh отказал — сообщение не доставлено"
        return 1
    fi
    if [ -z "${TG_CHAT_ID:-}" ] || [ ! -s "${TG_TOKEN_FILE:-/nonexistent}" ]; then
        say "КАНАЛ НЕ НАСТРОЕН — нарушения гигиены владельцу НЕ ушли"
        return 1
    fi
    local token; token=$(cat "$TG_TOKEN_FILE")
    # URL с токеном — через stdin (curl -K -), не в argv: argv виден любому в ps.
    printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" \
        | curl -s -m 20 -K - \
            -d chat_id="$TG_CHAT_ID" --data-urlencode "text=$text" \
        | jq -e '.ok == true' >/dev/null
}

CHECK="$(cd "$(dirname "$0")" && pwd)/server_hygiene_check.py"

# Самотест обёртки — это самотест самого осмотра, и он обязан пройти МИМО
# ветки «метка и канал»: 03.10 ключ --selftest молча проваливался в обычный
# прогон, ставил метку свежести и при находке написал бы владельцу — проба
# играла на боевом ([[the-probe-played-on-production]]).
if [ "${1:-}" = "--selftest" ]; then
    exec python3 "$CHECK" --selftest
fi
[ -f "$CHECK" ] || { say "нет $CHECK — раскладка харнеса неполна"; exit 2; }

# Полный проход по транскриптам — здесь, а не в воротах: их гигабайты, и ворота
# судят только новое с прошлой заметки. В карточку идёт счёт, а не вывод: имена
# ключей и строки остаются в журнале прохода.
# Предел мягкий: гейт сам кончает на нём, отдаёт найденное и пишет заметку, и
# следующая ночь продолжает. Обрыв снаружи — только для зависшего прохода; оба
# умещаются в предел_мин этого демона из process-library.yaml.
TRANSCRIPTS_LIMIT_S=200
judge_transcripts() {
    local gate="$PROJECT_DIR/scripts/check-secret-in-logs.py" out rc=0 count
    [ -f "$gate" ] || return 0
    out=$(nice -n 19 timeout -k 10 "$((TRANSCRIPTS_LIMIT_S * 5 / 4))" \
        python3 "$gate" --транскрипты --предел "$TRANSCRIPTS_LIMIT_S" 2>&1) || rc=$?
    printf '%s\n' "$out"
    case "$rc" in
        0) alert_task --resolve server-hygiene:transcript-secrets ;;
        1)
            count=$(printf '%s\n' "$out" | sed -n 's/.*В ТРАНСКРИПТАХ: \([0-9]\+\).*/\1/p')
            alert_task --key server-hygiene:transcript-secrets \
                --title "Секрет продукта в транскриптах сессий" \
                --text "Полный проход нашёл строк с секретом: ${count:-число не разобрано}. Имена ключей и строки: python3 scripts/check-secret-in-logs.py --транскрипты. Ничего не удалять; ротация ключа — решение владельца." \
                --watcher server-hygiene
            ;;
        *) say "транскрипты досмотрены не все (код $rc) — это не «чисто»" ;;
    esac
}

RC=0
REPORT=$(INSTALL_CONF="$INSTALL_CONF" HARNESS_CONF="$HARNESS_CONF" python3 "$CHECK" 2>&1) || RC=$?
printf '%s\n' "$REPORT"
judge_transcripts

case "$RC" in
    0)
        say "гигиена чиста"
        touch "$HEARTBEAT_DIR/server-hygiene"
        alert_task --resolve server-hygiene:violations
        alert_task --resolve server-hygiene:exposed
        alert_task --resolve server-hygiene:check-broken
        ;;
    1|4)
        TEXT="Гигиена сервера: есть нарушения.
$REPORT"
        # Код 4 — порт наружу или сертификат: аномалия владельцу сразу, а не утром смене.
        if [ "$RC" = 4 ]; then
            say "нарушения найдены, среди них порт наружу или сертификат — владельцу"
            tg_send "$TEXT" --вид авария --task server-hygiene:exposed && SENT=1 || SENT=0
        else
            say "нарушения найдены — карточка смене"
            alert_task --resolve server-hygiene:exposed
            tg_send "$TEXT" --вид служебное --task server-hygiene:violations && SENT=1 || SENT=0
        fi
        if [ "$SENT" = 1 ]; then
            say "доставлено (ok:true)"
        else
            # Д-2: без этой строки утренняя сводка назвала бы демона мёртвым,
            # хотя проверка отработала — не доставил КАНАЛ. Метки всё равно
            # нет намеренно: недоставка должна быть видна, а не проглочена.
            say "нарушения найдены, но канал НЕ доставил — виноват канал, не проверка; нарушения видны только в логе"
            exit 1
        fi
        # Проверка отработала честно — метка ставится: страховка жива,
        # даже когда машина грязная.
        touch "$HEARTBEAT_DIR/server-hygiene"
        ;;
    *)
        # Код ≥2 — сломана САМА проверка, это не «нарушения»: метки НЕТ
        # (heartbeat-watch назовёт демона завтра), а владельцу — сигнал сразу:
        # пока проверка лежит, нарушения гигиены не ловит никто.
        say "проверка сама сломана (код $RC) — метку не ставлю, карточка смене"
        if tg_send "Гигиена сервера: проверка СЛОМАНА (код $RC), нарушения сейчас никто не ловит.
Traceback — в $LOG_DIR/server-hygiene.log; чинить: harness/demons/server_hygiene_check.py" --вид служебное --task server-hygiene:check-broken; then
            say "сигнал о поломке доставлен (ok:true)"
        else
            say "сигнал о поломке НЕ доставлен — виден только в логе"
        fi
        exit "$RC"
        ;;
esac
