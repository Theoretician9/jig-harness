#!/usr/bin/env bash
# Проба «код 4 канала — не повтор»: код 4 tg_send.sh (отказ правил
# переписки) — дефект текста, а не временный сбой. Звонящий пишет событие ОДИН
# раз и тот же текст не повторяет; документ уходит вложением.
#
# Что судится:
#   * scripts/lib/channel_send.sh — код 4: одно событие channel.rules_refused
#     с замечанием сторожа канала причиной; коды 0, 1 и 3 событий не пишут;
#     документ по коду 4 уходит вложением, по коду 1 — нет;
#   * channel_send_direct (двери нет физически) — адрес из TG_API_BASE, срез длинного
#     по знакам с пометкой, вид решает чат или капот, заглушённый канал молчит, событие;
#   * product-health.sh целиком на стенде (мёртвый адрес здоровья): код 4 —
#     вложение, второй прогон дверь не зовёт; код 4 и для вложения — состояние
#     запомнено, повтора нет; код 1 — состояние не запомнено (повтор честен);
#   * у остальных звонящих с повтором (acceptance-watch, checks-stream,
#     stack-watch, dispatcher-stall-watch) отправка идёт через channel_send;
#     их поведение на коде 4 судят их собственные пробы, acceptance-watch —
#     разбором (его стенд — волна 3 сторожей с эталоном побайтно).
#
# Стенд: свой каталог, подставная дверь канала (код — из файла стенда, на 4
# пишет замечание в stderr, как настоящая), `env -i`.
# Двери для мутаций: CHANNEL_SEND_LIB, HARNESS_PRODUCT_HEALTH,
#   HARNESS_ACCEPTANCE_WATCH, HARNESS_CHECKS_STREAM, HARNESS_STACK_WATCH,
#   HARNESS_DISPATCHER_STALL_WATCH.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
source "$HERE/lib/selftest_cases.sh"
DEMONS="$ROOT/harness/demons"
LIB="${CHANNEL_SEND_LIB:-$HERE/lib/channel_send.sh}"
PRODUCT_HEALTH="${HARNESS_PRODUCT_HEALTH:-$DEMONS/product-health.sh}"
declare -A CALLERS=(
    [acceptance-watch]="${HARNESS_ACCEPTANCE_WATCH:-$DEMONS/acceptance-watch.sh}"
    [checks-stream]="${HARNESS_CHECKS_STREAM:-$DEMONS/checks-stream.sh}"
    [stack-watch]="${HARNESS_STACK_WATCH:-$DEMONS/stack-watch.sh}"
    [dispatcher-stall-watch]="${HARNESS_DISPATCHER_STALL_WATCH:-$DEMONS/dispatcher-stall-watch.sh}"
)
JOURNAL_NAME="канал-отказы-правил.jsonl"
REMARK="длина 5000 знаков больше жёсткого потолка 1400"

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT

# Подставная дверь: ряд доводов на вызов; код текста — rc-text, вложения — rc-file.
door() {  # $1 = каталог проекта стенда
    mkdir -p "$1/scripts"
    cat > "$1/scripts/tg_send.sh" <<DOOR
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$1/calls"
rc=\$(cat "$1/rc-text")
[ "\${1:-}" = --file ] && rc=\$(cat "$1/rc-file")
if [ "\$rc" = 4 ]; then
    echo "$REMARK" >&2
    echo "tg_send: ОТКАЗ — сообщение нарушает правила переписки (владелец 11.09.2026)." >&2
    echo "  Перепиши: итог и числа в канал." >&2
fi
exit "\$rc"
DOOR
    chmod +x "$1/scripts/tg_send.sh"
}
lines() { if [ -f "$1" ]; then wc -l < "$1" | tr -d ' '; else echo 0; fi; }
event_field() {  # $1 = журнал, $2 = выражение jq
    jq -r "$2" "$1" 2>/dev/null | head -1
}

# ── библиотека ──────────────────────────────────────────────────────────────
lib_stand() {  # $1 = имя, $2 = код текста, $3 = код вложения → каталог
    local d="$T/lib-$1"
    mkdir -p "$d/log"; door "$d"
    echo "$2" > "$d/rc-text"; echo "$3" > "$d/rc-file"
    printf '%s' "$d"
}
lib_run() {  # $1 = каталог, $2 = функция, остальное — её доводы; печатает код
    local d="$1"; shift
    env -i PATH="$PATH" HOME="$d" PROJECT_DIR="$d" LOG_DIR="$d/log" \
        bash -c 'source "$1" || exit 99; shift; "$@"; echo $?' _ "$LIB" "$@" 2>/dev/null | tail -1
}

d=$(lib_stand r4 4 0)
case_check "Б1: код 4 — channel_send возвращает 4" 4 "$(lib_run "$d" channel_send demon/x.sh "текст")"
case_check "Б1: дверь звана один раз" 1 "$(lines "$d/calls")"
case_check "Б1: одно событие отказа правил" 1 "$(lines "$d/log/$JOURNAL_NAME")"
case_check "Б1: событие channel.rules_refused с исходом error от звонящего" "channel.rules_refused error demon/x.sh" \
    "$(event_field "$d/log/$JOURNAL_NAME" '"\(.event) \(.outcome) \(.src)"')"
case_check "Б1: причина — замечание сторожа канала" да \
    "$(event_field "$d/log/$JOURNAL_NAME" '.data.reason' | grep -qF "$REMARK" && echo да || echo нет)"
case_check "Б1: общий совет двери в причину не попал" нет \
    "$(event_field "$d/log/$JOURNAL_NAME" '.data.reason' | grep -qF 'ОТКАЗ' && echo да || echo нет)"

for rc in 0 1 3; do
    d=$(lib_stand "r$rc" "$rc" 0)
    case_check "Б2: код $rc — channel_send возвращает его" "$rc" "$(lib_run "$d" channel_send demon/x.sh "текст")"
    case_check "Б2: код $rc — события отказа нет" 0 "$(lines "$d/log/$JOURNAL_NAME")"
done

d=$(lib_stand doc4 4 0)
case_check "Б3: документ, текст отвергнут — вложение дошло (0)" 0 \
    "$(lib_run "$d" channel_send_doc demon/x.sh "$d/doc.md" "подпись" "длинный документ" --task x:y)"
case_check "Б3: два вызова двери — текст и вложение" 2 "$(lines "$d/calls")"
case_check "Б3: первый вызов — текст и ключи в прежнем порядке" "длинный документ --task x:y" "$(sed -n 1p "$d/calls")"
case_check "Б3: второй вызов — вложение с подписью и ключами" "--file $d/doc.md --caption подпись --task x:y" \
    "$(sed -n 2p "$d/calls")"
case_check "Б3: в файле вложения — текст" "длинный документ" "$(cat "$d/doc.md" 2>/dev/null)"

d=$(lib_stand doc1 1 0)
case_check "Б4: документ, сбой канала (1) — код 1" 1 \
    "$(lib_run "$d" channel_send_doc demon/x.sh "$d/doc.md" "подпись" "документ")"
case_check "Б4: сбой канала — вложением не шлём" 1 "$(lines "$d/calls")"

d=$(lib_stand doc44 4 4)
case_check "Б5: отказ и текста, и вложения — код 4" 4 \
    "$(lib_run "$d" channel_send_doc demon/x.sh "$d/doc.md" "подпись" "документ")"
case_check "Б5: каждый отказ — своё событие" 2 "$(lines "$d/log/$JOURNAL_NAME")"

# ── запасной путь ───────────────────────────────────────────────────────────
mkdir -p "$T/bin"
cat > "$T/bin/curl" <<'CURL'
#!/usr/bin/env bash
cat >> "$STAND/curl-url"
printf '%s\n' "$@" >> "$STAND/curl-argv"
for arg; do case "$arg" in text=*) printf '%s' "${arg#text=}" > "$STAND/curl-text" ;; esac; done
echo x >> "$STAND/curl-calls"
cat "$STAND/curl-answer"
CURL
chmod +x "$T/bin/curl"
direct_stand() {  # $1 = имя, $2 = ответ API → каталог
    local d="$T/direct-$1"
    mkdir -p "$d/log"
    echo "probe-token" > "$d/token"
    printf '%s' "$2" > "$d/curl-answer"
    printf '%s' "$d"
}
direct_run() {  # $1 = каталог, $2 = глушение, остальное — доводы channel_send_direct; печатает код
    local d="$1" mute="$2"; shift 2
    env -i PATH="$T/bin:$PATH" HOME="$d" STAND="$d" PROJECT_DIR="$d" LOG_DIR="$d/log" LC_ALL=C \
        TG_CHAT_ID=1 TG_TOKEN_FILE="$d/token" TG_API_BASE="http://127.0.0.1:9" HARNESS_CHANNEL_MUTE="$mute" \
        bash -c 'set -euo pipefail; source "$1"; shift; rc=0; channel_send_direct "$@" || rc=$?; echo $rc' \
        _ "$LIB" "$@" 2>/dev/null | tail -1
}
OK='{"ok":true,"result":{"message_id":1}}'
DIRECT_JOURNAL="канал-прямой-путь.jsonl"

d=$(direct_stand ok "$OK")
case_check "Д1: авария — код 0" 0 "$(direct_run "$d" "" demon/x.sh "весть" --вид авария)"
case_check "Д1: адрес — из TG_API_BASE" 'url = "http://127.0.0.1:9/botprobe-token/sendMessage"' "$(cat "$d/curl-url" 2>/dev/null)"
case_check "Д1: событие — исход, отправитель, вид и знаки" "channel.direct_send ok demon/x.sh авария 5" \
    "$(event_field "$d/log/$DIRECT_JOURNAL" '"\(.event) \(.outcome) \(.src) \(.data.kind) \(.data.chars)"')"

d=$(direct_stand long "$OK")
LONG=$(python3 -c 'print("я" * 5000)')
case_check "Д2: длинный текст при локали C — код 0" 0 "$(direct_run "$d" "" demon/x.sh "$LONG")"
case_check "Д2: срез по знакам, не длиннее потолка Telegram, с пометкой" "3900 True True" \
    "$(python3 -c 'import sys
t = open(sys.argv[1], encoding="utf-8").read()
print(t.count("я", 0, 3900), len(t) <= 4096, "обрезано: знаков было 5000" in t)' "$d/curl-text" 2>&1 | tail -1)"

d=$(direct_stand refused '{"ok":false}')
case_check "Д3: Telegram не подтвердил — код 1" 1 "$(direct_run "$d" "" demon/x.sh "весть")"
case_check "Д3: событие с исходом error" error "$(event_field "$d/log/$DIRECT_JOURNAL" .outcome)"

d=$(direct_stand mute "$OK")
case_check "Д4: канал заглушён — код 3" 3 "$(direct_run "$d" "идёт установка" demon/x.sh "весть")"
case_check "Д4: канал заглушён — запроса нет" 0 "$(lines "$d/curl-calls")"

d=$(direct_stand hood "$OK")
case_check "Д5: служебное — код 0" 0 "$(direct_run "$d" "" demon/x.sh "весть" --не-досылать --вид служебное)"
case_check "Д5: служебное — строка под капотом, запроса нет" "1 0" "$(lines "$d/log/under-hood.jsonl") $(lines "$d/curl-calls")"
case_check "Д6: служебное с карточкой — в чат: карточку завести некому" "0" \
    "$(direct_run "$d" "" demon/x.sh "весть" --task x:y --вид служебное)"
case_check "Д6: запрос к Bot API был" 1 "$(lines "$d/curl-calls")"

# Каталог вместо файла ключа: «не читается» и для root, которому права не помеха.
d=$(direct_stand unreadable "$OK"); rm "$d/token"; mkdir "$d/token"
case_check "Д7: ключ не читается — код 1, запроса без ключа нет" "1 0" \
    "$(direct_run "$d" "" demon/x.sh "весть") $(lines "$d/curl-calls")"

# Раскладка неполна: рядом нет ни events.sh, ни config.py, ни channel_kinds.py; зов без «||» под set -e.
d=$(direct_stand alone "$OK"); mkdir "$d/lib"; cp "$LIB" "$d/lib/channel_send.sh"
out=$(env -i PATH="$T/bin:$PATH" HOME="$d" STAND="$d" PROJECT_DIR="$d" LOG_DIR="$d/log" TG_CHAT_ID=1 TG_TOKEN_FILE="$d/token" \
    TG_API_BASE="http://127.0.0.1:9" bash -c 'set -euo pipefail; source "$1"; channel_send_direct demon/x.sh "весть"; echo дошёл' \
    _ "$d/lib/channel_send.sh" 2>/dev/null)
case_check "Д8: соседей библиотеки нет — авария ушла, демон жив" "1 дошёл" "$(lines "$d/curl-calls") $out"

for answer in '{"ok":false,"error_code":429,"parameters":{"retry_after":5}}' '<html>500 Internal Server Error</html>' ''; do
    d=$(direct_stand "net-${#answer}" "$answer")
    case_check "Д9: ответ «${answer:0:30}» — код 1, событие error" "1 error" \
        "$(direct_run "$d" "" demon/x.sh "весть") $(event_field "$d/log/$DIRECT_JOURNAL" .outcome)"
    case_check "Д9: ключа нет ни в журналах, ни в доводах" 0 "$(cat "$d/log"/* "$d/curl-argv" | grep -c probe-token)"
done

# ── product-health целиком ──────────────────────────────────────────────────
ph_stand() {  # $1 = имя, $2 = код текста, $3 = код вложения → каталог
    local d="$T/ph-$1"
    mkdir -p "$d/log" "$d/hb"; door "$d"
    echo "$2" > "$d/rc-text"; echo "$3" > "$d/rc-file"
    mkdir -p "$d/tree/harness/demons" "$d/tree/scripts/lib"
    cp "$PRODUCT_HEALTH" "$d/tree/harness/demons/product-health.sh"
    cp "$HERE/lib/config.sh" "$HERE/lib/say.sh" "$HERE/lib/config.py" "$HERE/lib/events.sh" "$HERE/lib/events.py" "$HERE/lib/patterns.py" "$HERE/lib/roots.py" \
        "$d/tree/scripts/lib/"
    [ ! -f "$LIB" ] || cp "$LIB" "$d/tree/scripts/lib/channel_send.sh"
    cat > "$d/install.conf" <<CONF
PROJECT_NAME="стенд"
PROJECT_DIR="$d"
AGENT_USER="$(id -un)"
SECRETS_DIR="$d"
TG_TOKEN_FILE="$d/no-token"
TG_CHAT_ID=""
HEARTBEAT_DIR="$d/hb"
LOG_DIR="$d/log"
CONF
    # Порт 9 (discard) не слушает никто: служба «не отвечает» без своего сервера.
    printf 'PRODUCT_HEALTH_URL="http://127.0.0.1:9/health"\n' > "$d/harness.conf"
    printf '%s' "$d"
}
ph_run() {  # $1 = каталог; печатает код выхода
    local d="$1" rc=0
    env -i PATH="$PATH" HOME="$d" HARNESS_INSTALL_CONF="$d/install.conf" HARNESS_CONF="$d/harness.conf" \
        timeout 60 bash "$d/tree/harness/demons/product-health.sh" >> "$d/run.out" 2>&1 < /dev/null || rc=$?
    echo "$rc"
}

d=$(ph_stand r4 4 0)
case_check "П1: текст отвергнут, вложение дошло — выход 0" 0 "$(ph_run "$d")"
case_check "П1: дверь звана дважды (текст, вложение)" 2 "$(lines "$d/calls")"
case_check "П1: второй вызов — вложение" да "$(sed -n 2p "$d/calls" | grep -q '^--file ' && echo да || echo нет)"
case_check "П1: состояние запомнено (dead)" dead "$(cat "$d/log/product-health.state" 2>/dev/null)"
case_check "П1: событие отказа правил от product-health" "harness/demons/product-health.sh" \
    "$(event_field "$d/log/$JOURNAL_NAME" '.src')"
before=$(lines "$d/calls"); ph_run "$d" >/dev/null
case_check "П2: второй прогон той же беды дверь не зовёт" "$before" "$(lines "$d/calls")"

d=$(ph_stand r44 4 4)
case_check "П3: отвергнуты и текст, и вложение — выход 1 (владелец не извещён)" 1 "$(ph_run "$d")"
case_check "П3: состояние всё же запомнено — тот же текст не повторяется" dead "$(cat "$d/log/product-health.state" 2>/dev/null)"
before=$(lines "$d/calls"); ph_run "$d" >/dev/null
case_check "П3: второй прогон дверь не зовёт" "2 2" "$before $(lines "$d/calls")"
case_check "П3: отказ правил назван в журнале сторожа" да "$(grep -q 'правилами канала' "$d/run.out" && echo да || echo нет)"

d=$(ph_stand r1 1 0)
case_check "П4: сбой канала (1) — выход 1" 1 "$(ph_run "$d")"
case_check "П4: сбой канала — состояние не запомнено" нет "$( [ -e "$d/log/product-health.state" ] && echo есть || echo нет)"
case_check "П4: сбой канала — вложением не шлём, события отказа нет" "1 0" "$(lines "$d/calls") $(lines "$d/log/$JOURNAL_NAME")"
ph_run "$d" >/dev/null
case_check "П4: следующий прогон повторяет (честный повтор сбоя)" 2 "$(lines "$d/calls")"

# ── остальные звонящие с повтором ───────────────────────────────────────────
# Разбор предмета: в каждом файле — подключение библиотеки и вызов channel_send.
for name in acceptance-watch checks-stream stack-watch dispatcher-stall-watch; do
    f="${CALLERS[$name]}"
    case_check "С: $name подключает channel_send.sh" да \
        "$(grep -qE '^[^#]*source .*scripts/lib/channel_send\.sh' "$f" && echo да || echo нет)"
    case_check "С: $name шлёт через channel_send" да \
        "$(grep -qE '^[^#]*\bchannel_send(_doc)? ' "$f" && echo да || echo нет)"
done
# Код 4 у приёмки обязан запомнить состав очереди, как и доставка.
rules_branch=$(awk '/channel_send .*Приёмка: /,/esac/' "${CALLERS[acceptance-watch]}" \
    | awk '/"\$CHANNEL_RULES_REFUSED"\)/,/;;/')
case_check "С: acceptance-watch на коде 4 запоминает состав очереди" да \
    "$(grep -qE '^[^#]*\bremember_queue\b' <<< "$rules_branch" && echo да || echo нет)"
# Запись исполняется, а не ищется строкой: функция вынута из демона и звана на своём файле.
remember_body=$(sed -n '/^remember_queue() {$/,/^}$/p' "${CALLERS[acceptance-watch]}")
remember_run() {  # $1 = режим прогона демона; печатает, что осталось в файле состава
    printf 'прежний' > "$T/queue-mark"
    env -i PATH="$PATH" REZHIM="$1" SOSTAV=новый SLED="$T/queue-mark" \
        bash -c "$remember_body"$'\nremember_queue' > /dev/null 2>&1
    cat "$T/queue-mark"
}
case_check "С: remember_queue вынута из acceptance-watch" да "$([ -n "$remember_body" ] && echo да || echo нет)"
case_check "С: remember_queue в боевом прогоне пишет состав" новый "$(remember_run --применить)"
case_check "С: remember_queue в сухом прогоне состав не трогает" прежний "$(remember_run '')"

echo
if [ "$CASES_FAILED" = 0 ]; then
    echo "ИТОГ: зелёный — путей $CASES_PATHS"
    exit 0
fi
echo "ИТОГ: КРАСНЫЙ — провалено $CASES_FAILED из $CASES_PATHS"
exit 1
