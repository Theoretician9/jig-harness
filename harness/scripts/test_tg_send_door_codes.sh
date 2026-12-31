#!/usr/bin/env bash
# Проба кодов двери канала: отказ правил переписки и сбой связи — РАЗНЫЕ коды,
# а текст, который правил не пройдёт, не ложится в очередь досыла.
#
# Откуда взята. Ревью 18.10 (R1-04, R1-06):
# tg_send.sh отвечает 1 и на отказ
# сторожа текста, и на сбой связи — звонящий не знает, переписать текст или
# повторить позже. В день лимита длинная сводка ложится в очередь досыла с
# ответом 0, а досыл (sentinel, --досыл) потом вечно получает отказ по длине.
#
# Код отказа правил — 4: код 3 уже занят («придержано лимитом без досыла»,
# его читают session-warden, stack-watch, dispatcher-stall-watch).
#
# Стенд свой: паспорт, LOG_DIR, подставные curl и limit_mark.py. Боевой канал
# не трогается, ключ в паспорте сгенерирован здесь. Дверь берётся из "$HERE":
# при подмене «из-копии» проба судит копию.
set -uo pipefail
export LC_ALL=C.UTF-8

RULES_CODE=4
TRANSPORT_CODE=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/selftest_cases.sh"

unset HARNESS_SENDER HARNESS_REFUSAL_FALLBACK HARNESS_CHANNEL_MUTE
STAND=$(mktemp -d)
trap 'rm -rf "$STAND"' EXIT

STAND_PROJECT="$STAND/proekt"
mkdir -p "$STAND_PROJECT/scripts/lib" "$STAND/zhurnal" "$STAND/bin"
for f in tg_send.sh check-channel-messages.py language-level.py; do
    cp "$HERE/$f" "$STAND_PROJECT/scripts/"
done
cp "$HERE/lib/config.sh" "$HERE/lib/config.py" "$HERE/lib/patterns.py" \
   "$STAND_PROJECT/scripts/lib/" 2>/dev/null || true

mkdir -p "$STAND_PROJECT/harness/config"
cp "$HERE/../harness/config/consent-ask-signs.yaml" "$STAND_PROJECT/harness/config/"

# Подставной судья лимита: держится ли лимит, решает стенд (STAND_LIMIT=1).
cat > "$STAND_PROJECT/scripts/limit_mark.py" <<'PY'
import os, sys
holds = os.environ.get("STAND_LIMIT") == "1"
if "--час-сброса" in sys.argv:
    print("15:00" if holds else ""); sys.exit(0)
sys.exit(0 if holds and "--лимит-держится" in sys.argv else 1)
PY

{
    printf 'TG_CHAT_ID="100500"\n'                       # не-секрет: выдуманный чат стенда
    printf 'TG_TOKEN_FILE="%s"\n' "$STAND/klyuch"        # не-секрет: путь, а не значение
    printf 'PROJECT_DIR="%s"\n' "$STAND_PROJECT"
    printf 'LOG_DIR="%s"\n' "$STAND/zhurnal"
    printf 'SECRETS_DIR="%s"\n' "$STAND"
    printf 'TMUX_SESSION="proba-dveri"\n'
    printf 'AGENT_START_CMD="true"\n'
} > "$STAND/install.conf"
: > "$STAND/harness.conf"
python3 -c "import secrets,io,sys; io.open(sys.argv[1],'w').write('11'+secrets.token_hex(16)+'\n')" "$STAND/klyuch"

# Подставной curl: STAND_CURL_MODE=down — связи нет (код 7, как у curl), иначе ok:true.
# Читает stdin до конца, как настоящий `curl -K -`: дверь пишет в него адрес под
# pipefail, и заглушка, вышедшая до записи, роняла её printf в EPIPE — код 1 под нагрузкой.
cat > "$STAND/bin/curl" <<'CURL'
#!/usr/bin/env bash
cat > /dev/null
printf 'vyzvan\n' >> "$STAND_CURL_LOG"
for arg in "$@"; do case "$arg" in text=*) printf '%s\n' "${arg#text=}" >> "$STAND_TEXT_LOG" ;; esac; done
if [ "${STAND_CURL_MODE:-ok}" = down ]; then
    echo "curl: (7) Failed to connect to api.telegram.org port 443" >&2; exit 7
fi
printf '{"ok":true,"result":{"message_id":1}}'
CURL
chmod +x "$STAND/bin/curl"

LOG="$STAND/zhurnal"
CURL_LOG="$LOG/curl.log"
TEXT_LOG="$LOG/curl-text.log"
QUEUE="$LOG/панель-недоставленное.jsonl"
OUTPUT="$STAND/vyvod.txt"

lines_in() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }

send() {  # $1 = держится ли лимит (0/1), $2 = режим curl, дальше доводы двери; печатает код
    local limit="$1" mode="$2" rc=0; shift 2
    : > "$CURL_LOG"
    # Без файла метки дверь судью не зовёт: лимит стенда — это и файл, и ответ судьи.
    rm -f "$LOG/лимит-подписки.состояние"
    [ "$limit" != 1 ] || : > "$LOG/лимит-подписки.состояние"
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        PATH="$STAND/bin:$PATH" STAND_CURL_LOG="$CURL_LOG" STAND_TEXT_LOG="$TEXT_LOG" STAND_CURL_MODE="$mode" \
        STAND_LIMIT="$limit" HARNESS_HOME="$STAND" LOG_DIR="$LOG" PROJECT_DIR="$STAND_PROJECT" \
        HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
        HEARTBEAT_DIR="$LOG/heartbeat" CLAUDE_PROJECTS_DIR="$STAND/net" \
        bash "$STAND_PROJECT/scripts/tg_send.sh" "$@" > "$OUTPUT" 2>&1 || rc=$?
    printf '%s\n' "$rc"
}
said() { grep -qF -- "$1" "$OUTPUT" && echo да || echo нет; }

SHORT="Демон резервной копии жив, копия за 03:00 на месте."
LONG=$(python3 -c "print('Демон сорок два мёртв, перезапуск не помог. ' * 60)")

echo "── условие стенда: короткий текст правила проходит, длинный — нет ──"
rc=0; printf '%s' "$SHORT" | HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
    python3 "$STAND_PROJECT/scripts/check-channel-messages.py" >/dev/null 2>&1 || rc=$?
case_check "короткий текст проходит check-channel-messages" "0" "$rc"
rc=0; printf '%s' "$LONG" | HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
    python3 "$STAND_PROJECT/scripts/check-channel-messages.py" >/dev/null 2>&1 || rc=$?
case_check "длинный текст (${#LONG} зн.) отклоняется check-channel-messages" "1" "$rc"
case_check "контроль: короткий текст доставлен, код 0" "0" "$(send 0 ok "$SHORT")"
case_check "контроль: подставной curl позван один раз" "1" "$(lines_in "$CURL_LOG")"

echo "── (1) отказ правил — свой код, транспорт не позван ──"
OUT_BEFORE=$(lines_in "$LOG/tg_out.jsonl")
FAIL_BEFORE=$(lines_in "$LOG/tg_failures.log")
RC_RULES=$(send 0 ok "$LONG")
case_check "отказ правил записан в tg_failures.log" "$((FAIL_BEFORE + 1))" "$(lines_in "$LOG/tg_failures.log")"
case_check "код отказа правил = $RULES_CODE" "$RULES_CODE" "$RC_RULES"
case_check "отказ назван отказом правил переписки" "да" "$(said "нарушает правила переписки")"
case_check "транспорт не позван" "0" "$(lines_in "$CURL_LOG")"
case_check "журнал исходящих не вырос" "$OUT_BEFORE" "$(lines_in "$LOG/tg_out.jsonl")"

echo "── (2) сбой связи — код транспорта ──"
FAIL_BEFORE=$(lines_in "$LOG/tg_failures.log")
RC_NET=$(send 0 down "$SHORT")
case_check "код сбоя связи = $TRANSPORT_CODE" "$TRANSPORT_CODE" "$RC_NET"
case_check "сбой записан в tg_failures.log" "$((FAIL_BEFORE + 1))" "$(lines_in "$LOG/tg_failures.log")"
case_check "БОЛЬНОЙ СЛУЧАЙ: отказ правил и сбой связи различимы по коду" "разные" \
    "$([ "$RC_RULES" != "$RC_NET" ] && echo разные || echo "оба $RC_NET")"

echo "── (3) лимит держится: непроходной текст в очередь досыла не ложится ──"
rm -f "$QUEUE"
case_check "контроль: короткий текст при лимите придержан с досылом, код 0" "0" "$(send 1 ok "$SHORT")"
case_check "контроль: короткий текст лёг в очередь досыла" "1" "$(lines_in "$QUEUE")"
rm -f "$QUEUE"
RC_HELD=$(send 1 ok "$LONG")
case_check "БОЛЬНОЙ СЛУЧАЙ: длинный текст при лимите в очередь досыла НЕ лёг" "0" "$(lines_in "$QUEUE")"
case_check "звонящий получил код отказа правил, а не 0 «уйдёт досылом»" "$RULES_CODE" "$RC_HELD"
case_check "транспорт не позван" "0" "$(lines_in "$CURL_LOG")"
case_check "при --не-досылать длинный текст — тоже отказ правил, а не 3 «придержано»" "$RULES_CODE" \
    "$(send 1 ok --не-досылать "$LONG")"

echo "── (4) подпись вложения судится теми же правилами, и при лимите тоже ──"
# Флаги по-русски: синонимы должны канонизироваться ДО проверки правил, иначе
# подпись под «--подпись» правил не увидит.
DOC="$STAND/dokument.md"
printf 'документ стенда\n' > "$DOC"
case_check "контроль: вложение с короткой подписью доставлено, код 0" "0" \
    "$(send 0 ok --файл "$DOC" --подпись "$SHORT")"
case_check "длинная подпись вложения — отказ правил" "$RULES_CODE" \
    "$(send 0 ok --файл "$DOC" --подпись "$LONG")"
case_check "транспорт не позван" "0" "$(lines_in "$CURL_LOG")"
rm -f "$QUEUE"
case_check "длинная подпись при лимите — отказ правил, а не 0 «уйдёт досылом»" "$RULES_CODE" \
    "$(send 1 ok --файл "$DOC" --подпись "$LONG")"
case_check "длинная подпись при лимите в очередь досыла НЕ легла" "0" "$(lines_in "$QUEUE")"

echo "── (5) журнал отказов называет правило и отправителя, а текста не несёт ──"
last_fail() { tail -n 1 "$LOG/tg_failures.log" | jq -r "$1 // \"нет\"" 2>/dev/null; }
MARKER="Приметное-слово"
DEMON=harness/demons/nightly-gates.sh
send_as() { HARNESS_SENDER="$1" send "${@:2}"; }  # отправитель, дальше доводы send
forget_told() { rm -f "$LOG"/tg_send.*.told; : > "$TEXT_LOG"; }
send 0 ok "$MARKER $LONG" > /dev/null
case_check "правило названо с числом и потолком" "да" \
    "$(grep -qE '^длина [0-9]+ > [0-9]+$' <<< "$(last_fail .rule)" && echo да || echo "нет: $(last_fail .rule)")"
case_check "без HARNESS_SENDER отправитель так и записан" "не назван" "$(last_fail .sender)"
case_check "смена без HARNESS_SENDER: запасной вести нет" "0" "$(lines_in "$CURL_LOG")"
send_as scripts/publish.sh 0 ok "$LONG" > /dev/null
case_check "отправитель не демон: назван, запасной вести нет" "scripts/publish.sh 0" "$(last_fail .sender) $(lines_in "$CURL_LOG")"
send 0 ok "$MARKER: признаю, был неаккуратен, урок на будущее." > /dev/null
case_check "разбор своих ошибок — своё правило" "разбор своих ошибок" "$(last_fail .rule)"
send 0 ok "$MARKER. Начинать делать? Ответь «да»." > /dev/null
case_check "вопрос о «да» — своё правило" "вопрос о «да» текстом" "$(last_fail .rule)"
case_check "текста вести в журнале отказов нет" "0" "$(grep -c "$MARKER" "$LOG/tg_failures.log")"

echo "── (6) отвергнутый сигнал демона: одна запасная весть ──"
forget_told
case_check "код звонящему — прежний отказ правил" "$RULES_CODE" "$(send_as "$DEMON" 0 ok "$MARKER $LONG" --вид авария)"
case_check "отправитель назван в журнале" "$DEMON" "$(last_fail .sender)"
case_check "БОЛЬНОЙ СЛУЧАЙ: владельцу ушла одна запасная весть" "1" "$(lines_in "$CURL_LOG")"
case_check "весть называет сигнал" "1" "$(grep -c 'Сигнал nightly-gates отвергнут' "$TEXT_LOG")"
case_check "текста отвергнутой вести в запасной нет" "0" "$(grep -c "$MARKER" "$TEXT_LOG")"
send_as "$DEMON" 0 ok "$LONG" > /dev/null
case_check "повтор отказа в тот же час второй вести не даёт" "0" "$(lines_in "$CURL_LOG")"
find "$LOG" -name 'tg_send.*.told' -exec touch -d '2 hours ago' {} +
send_as "$DEMON" 0 ok "$LONG" > /dev/null
case_check "отказ через два часа — снова весть" "1" "$(lines_in "$CURL_LOG")"
forget_told
send_as "$DEMON" 0 down "$LONG" > /dev/null
case_check "канал лёг: попытка одна" "1" "$(lines_in "$CURL_LOG")"
send_as "$DEMON" 0 ok "$LONG" > /dev/null
case_check "недоставленная запасная весть не считается сказанной" "1" "$(lines_in "$CURL_LOG")"
forget_told; rm -f "$QUEUE"
send_as "$DEMON" 1 ok "$LONG" > /dev/null
case_check "при лимите запасная весть ждёт досыла" "1" "$(cat "$QUEUE" 2>/dev/null | grep -c 'Сигнал nightly-gates')"
rm -f "$QUEUE"; forget_told
# Сторож, который отвергает всё: запасная весть не должна звать саму себя.
cp "$STAND_PROJECT/scripts/check-channel-messages.py" "$STAND/guard.py"
printf 'import sys\nsys.stdin.read(); sys.exit(1)\n' > "$STAND_PROJECT/scripts/check-channel-messages.py"
FAIL_BEFORE=$(lines_in "$LOG/tg_failures.log")
case_check "запасную весть тоже отвергли: код прежний" "$RULES_CODE" "$(send_as "$DEMON" 0 ok "$SHORT")"
case_check "БОЛЬНОЙ СЛУЧАЙ: два отказа, не цепочка" "$((FAIL_BEFORE + 2))" "$(lines_in "$LOG/tg_failures.log")"
case_check "сторож правила не назвал — так и записано" "сторож не назвал (код 1)" "$(last_fail .rule)"
cp "$STAND/guard.py" "$STAND_PROJECT/scripts/check-channel-messages.py"

echo "── (7) отправители, которые сами шлют отвергнутое вложением ──"
forget_told
send_as harness/demons/server-hygiene.sh 0 ok "$LONG" > /dev/null
case_check "текст уйдёт вложением — запасной вести нет" "0" "$(lines_in "$CURL_LOG")"
send_as harness/demons/server-hygiene.sh 0 ok --файл "$DOC" --подпись "$LONG" > /dev/null
case_check "отвергнуто и вложение — запасная весть есть" "1" "$(lines_in "$CURL_LOG")"
# Список двери сверяется с кодом: демон, начавший слать вложением, иначе давал бы две вести.
IN_CODE=$( { grep -lE -e '--file "\$doc"' -e 'channel_send_doc harness' "$HERE"/../harness/demons/*.sh
             grep -hoE 'HARNESS_SENDER=harness/demons/[a-z-]+\.sh' "$HERE/lib/warden_channel.sh"; } \
           | sed 's@.*/@@; s@\.sh$@@' | sort -u | paste -sd' ' -)
case_check "список отправителей вложением = найденные в коде" "$IN_CODE" \
    "$(sed -n 's/^DOC_SENDERS="\(.*\)"$/\1/p' "$HERE/tg_send.sh" | tr ' ' '\n' | sort | paste -sd' ' -)"

echo "── (8) настоящий текст ночных ворот с 72 красными проходит дверь ──"
mkdir -p "$STAND_PROJECT/harness/demons"
cp "$HERE/../harness/demons/nightly-gates.sh" "$STAND_PROJECT/harness/demons/"
cp "$HERE/lib/say.sh" "$STAND_PROJECT/scripts/lib/"
grep -oE '^ *проверка "[^"$]+"' "$HERE/gates.sh" | sed 's/^ *проверка "//; s/"$//' | head -72 > "$STAND/names.txt"
gates_said() {  # $1 = сколько красных, $2 = сколько зелёных → файл вывода ворот
    head -"$1" "$STAND/names.txt" | sed 's/^/  ПЛОХО · /; s/$/ (код 1)/' > "$STAND/gates.txt"
    echo "=== итог: зелёных $2, красных $1 ===" >> "$STAND/gates.txt"
}
night() {
    forget_told; : > "$CURL_LOG"
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        PATH="$STAND/bin:$PATH" STAND_CURL_LOG="$CURL_LOG" STAND_TEXT_LOG="$TEXT_LOG" HARNESS_HOME="$STAND" LOG_DIR="$LOG" \
        PROJECT_DIR="$STAND_PROJECT" HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
        HEARTBEAT_DIR="$LOG/heartbeat" NIGHTLY_GATES_SNAPSHOT=1 NIGHTLY_GATES_CMD="cat $STAND/gates.txt" \
        bash "$STAND_PROJECT/harness/demons/nightly-gates.sh" > "$OUTPUT" 2>&1
}
gates_said 72 542
case_check "условие: в выводе 72 красных имени из ворот" "72" "$(grep -c '^  ПЛОХО' "$STAND/gates.txt")"
night
case_check "БОЛЬНОЙ СЛУЧАЙ: дверь приняла весть о 72 красных" "да" "$(said "дверь приняла весть")"
case_check "владелец видит число красных" "1" "$(grep -c 'красных 72' "$TEXT_LOG")"
case_check "в вести десять имён и счёт остальных" "1" "$(grep -c '^Красные: .* и ещё 62$' "$TEXT_LOG")"
gates_said 3 611
night
case_check "три красных — все имена, без «ещё»" "Красные: $(head -3 "$STAND/names.txt" | paste -sd, -)" \
    "$(grep '^Красные: ' "$TEXT_LOG")"

if [ "$CASES_FAILED" -eq 0 ]; then
    printf '\nПРОБА ЗЕЛЁНАЯ: случаев %d\n' "$CASES_PATHS"; exit 0
fi
printf '\nПРОБА КРАСНАЯ: неудач %d из %d\n' "$CASES_FAILED" "$CASES_PATHS"; exit 1
