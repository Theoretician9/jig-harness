#!/usr/bin/env bash
# Проба статуса словами: `tg_send.sh --статус "<текст>"` несёт кнопку «Живая карта».
#
# Откуда взята. Владелец 13.12 18:5x (память/owner-orders-13-12-verbatim.md):
# «Тот статус, который ты пишешь словами, это вот на самом деле то, что нужно…
# Просто вместе с этим статусом отправляй кнопку живая карта». До правки дверь
# `--статус` отказывала тексту оркестратора, а кнопка висела только на собранном
# статусе — статус словами уходил без кнопки.
#
# Причина прежнего отказа (коммит 413a989b3, 03.11): ручной текст с тремя
# заголовками получал бы потолок собранного статуса — обход потолка вести. Её
# смысл держится иначе: статус словами судится ОБЫЧНЫМИ пределами вести, и в нём
# обязаны быть три части — Сделано, Делается, Дальше.
#
# Стенд свой: паспорт, harness.conf с PANEL_URL, LOG_DIR, подставной curl пишет
# reply_markup каждого вызова, подставной status-report.py пишет свои вызовы.
# Боевой канал не трогается. Дверь берётся из "$HERE": подмена «из-копии» судит копию.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/selftest_cases.sh"

STAND=$(mktemp -d)
trap 'rm -rf "$STAND"' EXIT

STAND_PROJECT="$STAND/proekt"
mkdir -p "$STAND_PROJECT/scripts/lib" "$STAND/zhurnal" "$STAND/bin"
for f in tg_send.sh check-channel-messages.py language-level.py status_widget.py; do
    cp "$HERE/$f" "$STAND_PROJECT/scripts/"
done
cp "$HERE/lib/config.sh" "$HERE/lib/config.py" "$HERE/lib/patterns.py" \
   "$STAND_PROJECT/scripts/lib/" 2>/dev/null || true

cat > "$STAND_PROJECT/scripts/limit_mark.py" <<'PY'
import sys
sys.exit(1)
PY
# Сборщик статуса стенда: пишет свои доводы; статус словами звать его не должен.
cat > "$STAND_PROJECT/scripts/status-report.py" <<'PY'
import os, sys
with open(os.environ["STAND_BUILDER_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
if "--отметить" in sys.argv:
    sys.exit(0)
print("✅ СДЕЛАНО\nсобрано кодом\n🔄 ДЕЛАЕТСЯ\nничего\n⏭ ДАЛЬШЕ\nничего")
PY

python3 -c "import secrets,io,sys; io.open(sys.argv[1],'w').write('11'+secrets.token_hex(16)+'\n')" "$STAND/klyuch"
pasport() {  # $1 = файл, $2 = чат
    {
        printf 'TG_CHAT_ID="%s"\n' "$2"                      # не-секрет: выдуманный чат стенда
        printf 'TG_TOKEN_FILE="%s"\n' "$STAND/klyuch"        # не-секрет: путь, а не значение
        printf 'PROJECT_DIR="%s"\n' "$STAND_PROJECT"
        printf 'LOG_DIR="%s"\n' "$STAND/zhurnal"
        printf 'TMUX_SESSION="proba-statusa"\n'
        printf 'AGENT_START_CMD="true"\n'
    } > "$1"
}
pasport "$STAND/install.conf" 100500
pasport "$STAND/install-group.conf" -100500
# Виджет и картинка выключены: собранный статус уходит текстом, его кнопка видна curl.
printf 'PANEL_URL="https://panel.stand.example"\nSTATUS_WIDGET="0"\nSTATUS_PICTURE="0"\n' > "$STAND/harness.conf"
printf 'PANEL_URL="http://panel.stand.example"\nSTATUS_WIDGET="0"\nSTATUS_PICTURE="0"\n' > "$STAND/harness-http.conf"

# Подставной curl: одна строка на вызов — reply_markup или «-». Читает stdin до
# конца, как настоящий `curl -K -`, иначе printf двери падает в EPIPE.
cat > "$STAND/bin/curl" <<'CURL'
#!/usr/bin/env bash
cat > /dev/null
markup="-"
for a in "$@"; do
    case "$a" in reply_markup=*) markup="${a#reply_markup=}" ;; esac
done
printf '%s\n' "$markup" >> "$STAND_CURL_LOG"
printf '{"ok":true,"result":{"message_id":1}}'
CURL
chmod +x "$STAND/bin/curl"

LOG="$STAND/zhurnal"
CURL_LOG="$LOG/curl.log"
BUILDER_LOG="$LOG/builder.log"
OUTPUT="$STAND/vyvod.txt"

lines_in() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }

send() {  # $1 = паспорт, $2 = harness.conf, дальше доводы двери; печатает код
    local install="$1" conf="$2" rc=0; shift 2
    : > "$CURL_LOG"; : > "$BUILDER_LOG"
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        -u PANEL_URL -u TG_CHAT_ID -u STATUS_WIDGET -u STATUS_PICTURE \
        PATH="$STAND/bin:$PATH" STAND_CURL_LOG="$CURL_LOG" STAND_BUILDER_LOG="$BUILDER_LOG" \
        HARNESS_HOME="$STAND" LOG_DIR="$LOG" PROJECT_DIR="$STAND_PROJECT" \
        HARNESS_INSTALL_CONF="$install" HARNESS_CONF="$conf" \
        HEARTBEAT_DIR="$LOG/heartbeat" CLAUDE_PROJECTS_DIR="$STAND/net" \
        bash "$STAND_PROJECT/scripts/tg_send.sh" "$@" > "$OUTPUT" 2>&1 || rc=$?
    printf '%s\n' "$rc"
}
sent_check() {  # case_check для кода двери; при провале — её вывод и отказ: без них разбор идёт вслепую
    case_check "$@"
    [ "$2" = "$3" ] || { cat "$OUTPUT"; tail -n 1 "$LOG/tg_failures.log"; } 2>/dev/null | sed 's/^/        дверь: /'
}
markup_of_call() { sed -n "${1}p" "$CURL_LOG"; }
has_live_map() { grep -qF 'Живая карта' "$CURL_LOG" && echo да || echo нет; }

MAIN="$STAND/install.conf"; GROUP="$STAND/install-group.conf"
HTTPS="$STAND/harness.conf"; HTTP="$STAND/harness-http.conf"
WORDS="Сделано: проба статуса словами зелёная, 12 случаев. Делается: сторож сессий просит статус словами. Дальше: живая проверка в канале."
PLAIN="Демон резервной копии жив, копия за 03:00 на месте."

echo "── условие стенда: собранный статус несёт кнопку ──"
sent_check "контроль: --статус без текста доставлен, код 0" "0" "$(send "$MAIN" "$HTTPS" --статус)"
case_check "контроль: сборщик позван" "да" "$(grep -q -- '--json' "$BUILDER_LOG" && echo да || echo нет)"
case_check "контроль: собранный статус несёт «Живая карта»" "да" "$(has_live_map)"

echo "── (1) статус словами: доставлен с кнопкой, сборщик не позван ──"
sent_check "БОЛЬНОЙ СЛУЧАЙ: --статус «<текст>» доставлен, код 0" "0" "$(send "$MAIN" "$HTTPS" --статус "$WORDS")"
case_check "curl позван один раз" "1" "$(lines_in "$CURL_LOG")"
case_check "БОЛЬНОЙ СЛУЧАЙ: под статусом словами кнопка «Живая карта»" "да" "$(has_live_map)"
case_check "кнопка ведёт на /puls панели" "да" \
    "$(markup_of_call 1 | grep -qF 'https://panel.stand.example/puls' && echo да || echo нет)"
case_check "сборщик статуса не позван (ни сборкой, ни меткой)" "0" "$(lines_in "$BUILDER_LOG")"
case_check "в канал ушёл текст оркестратора" "да" \
    "$(tail -n 1 "$LOG/tg_out.jsonl" | grep -qF 'сторож сессий просит' && echo да || echo нет)"

# bash printf отдаёт многострочный текст построчно: часть нашлась в первой строке, читатель
# трубы вышел, остальное пишется в закрытую трубу. Медленный писатель делает это всегда.
send_with_slow_writer() (
    printf() {
        [[ "$1" = '%s' && "${2:-}" = *$'\n'* ]] || { builtin printf "$@"; return; }
        builtin printf '%s\n' "${2%%$'\n'*}"; sleep 0.2; builtin printf '%s' "${2#*$'\n'}"
    }
    export -f printf
    send "$@"
)
sent_check "БОЛЬНОЙ СЛУЧАЙ 23.12: статус тремя строками при медленном писателе доставлен, код 0" "0" \
    "$(send_with_slow_writer "$MAIN" "$HTTPS" --статус "${WORDS//. /.$'\n'}")"
case_check "curl позван один раз" "1" "$(lines_in "$CURL_LOG")"
# Под systemd SIGPIPE игнорируется, и писатель закрытой трубы не умирает, а жалуется.
send_ignoring_sigpipe() ( trap '' PIPE; send_with_slow_writer "$@" )
sent_check "БОЛЬНОЙ СЛУЧАЙ 26.12: то же при игнорируемом SIGPIPE — доставлен, код 0" "0" \
    "$(send_ignoring_sigpipe "$MAIN" "$HTTPS" --статус "${WORDS//. /.$'\n'}")"

echo "── (2) без кнопки: обычный текст, групповой чат, панель без https ──"
sent_check "контроль: обычный текст доставлен" "0" "$(send "$MAIN" "$HTTPS" "$PLAIN")"
case_check "обычный текст — без кнопки" "-" "$(markup_of_call 1)"
sent_check "контроль: статус словами в групповой чат доставлен" "0" "$(send "$GROUP" "$HTTPS" --статус "$WORDS")"
case_check "групповой чат — без кнопки (web_app только в личном)" "-" "$(markup_of_call 1)"
sent_check "контроль: статус словами при http-панели доставлен" "0" "$(send "$MAIN" "$HTTP" --статус "$WORDS")"
case_check "панель без https — без кнопки" "-" "$(markup_of_call 1)"

echo "── (3) смысл прежнего отказа: потолок статуса тексту не достаётся ──"
sent_check "статус без трёх частей — отказ" "4" "$(send "$MAIN" "$HTTPS" --статус "$PLAIN")"
case_check "отказ назвал три части" "да" "$(grep -qF 'Сделано / Делается / Дальше' "$OUTPUT" && echo да || echo нет)"
case_check "транспорт не позван" "0" "$(lines_in "$CURL_LOG")"
# Каждая часть нужна сама по себе: двух из трёх мало.
sent_check "статус без «Сделано» — отказ" "4" \
    "$(send "$MAIN" "$HTTPS" --статус "Делается: проба. Дальше: живая проверка.")"
sent_check "статус без «Делается» — отказ" "4" \
    "$(send "$MAIN" "$HTTPS" --статус "Сделано: проба зелёная. Дальше: живая проверка.")"
sent_check "статус без «Дальше» — отказ" "4" \
    "$(send "$MAIN" "$HTTPS" --статус "Сделано: проба зелёная. Делается: живая проверка.")"
HEADED=$(python3 -c "
body = '\n'.join(f'строка {i}: сделано то и это, проверено числом' for i in range(60))
print(('✅ СДЕЛАНО\n' + body)[:1850] + '\n🔄 ДЕЛАЕТСЯ\nпроба\n⏭ ДАЛЬШЕ\nвыкат')")
printf 'PANEL_URL="https://panel.stand.example"\nSTATUS_WIDGET="0"\nSTATUS_PICTURE="0"\nSTATUS_STRUCT_MAX_CHARS="3000"\n' \
    > "$STAND/harness-wide.conf"
case_check "условие: текст ${#HEADED} зн. с тремя заголовками, выше 1800 и ниже потолка статуса 3000" "да" \
    "$([ "${#HEADED}" -gt 1800 ] && [ "${#HEADED}" -lt 3000 ] && echo да || echo нет)"
sent_check "БОЛЬНОЙ СЛУЧАЙ 03.11: ручной текст с заголовками судится потолком вести 1800 — отказ" "4" \
    "$(send "$MAIN" "$STAND/harness-wide.conf" --статус "$HEADED")"
case_check "в отказе потолок вести 1800" "да" "$(grep -qF 'потолке 1800' "$OUTPUT" && echo да || echo нет)"
case_check "транспорт не позван" "0" "$(lines_in "$CURL_LOG")"
sent_check "два текста после --статус — отказ вызова" "1" "$(send "$MAIN" "$HTTPS" --статус "$WORDS" "$WORDS")"

if [ "$CASES_FAILED" -eq 0 ]; then
    printf '\nПРОБА ЗЕЛЁНАЯ: случаев %d\n' "$CASES_PATHS"; exit 0
fi
printf '\nПРОБА КРАСНАЯ: неудач %d из %d\n' "$CASES_FAILED" "$CASES_PATHS"; exit 1
