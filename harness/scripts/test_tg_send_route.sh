#!/usr/bin/env bash
# Проба маршрута двери канала (tg_send.sh) на стенде с подставным Bot API.
#
# Зачем: вложения уходили владельцу, а журнал исходящих их не видел — замер
# «сколько документов получает владелец» был невозможен. Следующие фазы той же
# задачи дописывают сюда свои случаи, поэтому стенд общий.
#
# Почему настоящий curl и сервер, а не подставной curl в PATH (как у
# test_tg_send_door_codes.sh): вложение уходит multipart-формой, и только сервер
# видит, какой метод Bot API позван и с какой подписью.
#
# Живой канал не трогается: паспорт, LOG_DIR, чат и ключ — стенда, а
# TG_API_BASE ведёт на локальный порт. Дверь берётся из "$HERE": при подмене
# «из-копии» проба судит копию.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KOREN="$(cd "$HERE/.." && pwd)"
source "$HERE/lib/selftest_cases.sh"

LIVE_OUT_LOG=/var/log/harness/tg_out.jsonl
LIVE_HOOD_LOG=/var/log/harness/under-hood.jsonl

STAND=$(mktemp -d)
API_PID=""
cleanup() {
    [ -n "$API_PID" ] && kill "$API_PID" 2>/dev/null
    rm -rf "$STAND"
}
trap cleanup EXIT

# Соседи двери нужны настоящие: без scripts/lib/cards.py и
# harness/config/consent-ask-signs.yaml в выводе шум, который прячет отказ.
STAND_PROJECT="$STAND/proekt"
mkdir -p "$STAND_PROJECT" "$STAND/zhurnal"
ln -s "$HERE" "$STAND_PROJECT/scripts"
ln -s "$KOREN/harness" "$STAND_PROJECT/harness"
printf 'lines: []\n' > "$STAND_PROJECT/dev-map.yaml"

{
    printf 'TG_CHAT_ID="100500"\n'                       # не-секрет: выдуманный чат стенда
    printf 'TG_TOKEN_FILE="%s"\n' "$STAND/klyuch"        # не-секрет: путь, а не значение
    printf 'PROJECT_DIR="%s"\n' "$STAND_PROJECT"
    printf 'LOG_DIR="%s"\n' "$STAND/zhurnal"
    printf 'SECRETS_DIR="%s"\n' "$STAND"
    printf 'TMUX_SESSION="proba-marshruta"\n'
    printf 'AGENT_START_CMD="true"\n'
} > "$STAND/install.conf"
: > "$STAND/harness.conf"
python3 -c "import secrets,io,sys; io.open(sys.argv[1],'w').write('11'+secrets.token_hex(16)+'\n')" "$STAND/klyuch"

# ── подставной Bot API ──────────────────────────────────────────────────────
# Каждый запрос — строка «<метод>\t<caption или text>» в api.log. Форма —
# urlencoded или multipart (вложение); переводы строк — пробелом, чтобы один
# запрос был одной строкой. Рядом api.jsonl — тот же запрос целиком: метод, поля
# формы (с reply_markup) и размер каждого файла формы — по нему судится картинка
# (sendPhoto) и кнопка под ней. Есть файл-метка api.refuse-button — запрос с
# web_app получает 400 BUTTON_TYPE_INVALID, как от Telegram в групповом чате.
cat > "$STAND/api.py" <<'PYEOF'
import json
import os
import sys
import urllib.parse
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, HTTPServer

port_file, ready, log, jlog, refuse_button = sys.argv[1:6]


def form_fields(content_type, body):
    """(поля, {имя поля-файла: размер}) — файлы отдельно: их байты в журнал не идут."""
    if content_type.startswith("multipart/form-data"):
        head = f"Content-Type: {content_type}\r\n\r\n".encode()
        msg = BytesParser(policy=HTTP).parsebytes(head + body)
        fields, files = {}, {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name and part.get_filename() is None:
                # Без charset в части email отдал бы кириллицу ASCII-заменой: curl шлёт UTF-8.
                fields[name] = part.get_payload(decode=True).decode("utf-8")
            elif name:
                files[name] = len(part.get_payload(decode=True) or b"")
        return fields, files
    return {k: v[0] for k, v in urllib.parse.parse_qs(body.decode()).items()}, {}


class Handler(BaseHTTPRequestHandler):
    def reply(self, result):
        raw = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def refuse_button(self):
        raw = json.dumps({"ok": False, "error_code": 400,
                          "description": "Bad Request: BUTTON_TYPE_INVALID"}).encode()
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        fields, files = form_fields(self.headers.get("Content-Type", ""), self.rfile.read(length))
        method = self.path.rsplit("/", 1)[-1].split("?", 1)[0]
        said = fields.get("caption") or fields.get("text") or ""
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{method}\t{' '.join(said.splitlines())}\n")
        with open(jlog, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"method": method, "fields": fields, "files": files}, ensure_ascii=False) + "\n")
        if os.path.exists(refuse_button) and "web_app" in fields.get("reply_markup", ""):
            self.refuse_button()
            return
        # Реакция в Bot API отвечает true, а не сообщением — заготовка для фаз 4–5.
        self.reply(True if method == "setMessageReaction" else {"message_id": 7})

    do_GET = do_POST

    def log_message(self, *_):
        pass


server = HTTPServer(("127.0.0.1", 0), Handler)
with open(port_file, "w") as fh:
    fh.write(str(server.server_address[1]))
open(ready, "w").close()
server.serve_forever()
PYEOF

API_LOG="$STAND/api.log"
API_JSON="$STAND/api.jsonl"
REFUSE_BUTTON="$STAND/api.refuse-button"
: > "$API_LOG"
python3 "$STAND/api.py" "$STAND/api.port" "$STAND/api.ready" "$API_LOG" "$API_JSON" "$REFUSE_BUTTON" \
    > "$STAND/api.out" 2>&1 &
API_PID=$!
for _ in $(seq 1 40); do [ -e "$STAND/api.ready" ] && break; sleep 0.25; done
[ -e "$STAND/api.ready" ] || { echo "ПРОБА: Bot API стенда не поднялся"; cat "$STAND/api.out"; exit 1; }
API_BASE="http://127.0.0.1:$(cat "$STAND/api.port")"

LOG="$STAND/zhurnal"
OUT_LOG="$LOG/tg_out.jsonl"
OUTPUT="$STAND/vyvod.txt"

lines_in() { [ -f "$1" ] && wc -l < "$1" | tr -d ' ' || echo 0; }
api_calls() { grep -c "^$1	" "$API_LOG" 2>/dev/null || true; }
last_out() { tail -n 1 "$OUT_LOG" 2>/dev/null; }
field() { printf '%s' "$1" | jq -r --arg k "$2" '.[$k] // "«нет поля»"' 2>/dev/null || echo "«не JSON»"; }

# Дверь — только со стендовым TG_API_BASE и своим LOG_DIR. Печатает код двери.
# SEND_SESSION — звонит сессия (иначе демон); SEND_REPORT — отчёт смены (HARNESS_REPORT); SEND_PROJECT — проект стенда с
# подставным судьёй лимита; STAND_LIMIT=1 — лимит держится. SEND_CONF — свой harness.conf
# стенда (с PANEL_URL); SEND_CHAT — чат вместо чата паспорта (групповой «-100…»).
send() {
    local rc=0
    : > "$API_LOG"; : > "$API_JSON"
    # Без файла метки дверь судью не зовёт: лимит стенда — это и файл, и ответ судьи.
    rm -f "$LOG/лимит-подписки.состояние"
    [ "${STAND_LIMIT:-}" != 1 ] || : > "$LOG/лимит-подписки.состояние"
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        -u HARNESS_LOG_DIR -u HARNESS_SENDER -u TG_CHAT_ID -u PANEL_URL -u STATUS_WIDGET_PANEL_URL \
        ${SEND_SESSION:+CLAUDE_CODE_SESSION_ID=$SEND_SESSION} \
        ${SEND_REPORT:+HARNESS_REPORT=$SEND_REPORT} ${SEND_CHAT:+TG_CHAT_ID=$SEND_CHAT} \
        STAND_LIMIT="${STAND_LIMIT:-}" \
        TG_API_BASE="$API_BASE" HARNESS_HOME="$STAND" LOG_DIR="$LOG" PROJECT_DIR="${SEND_PROJECT:-$STAND_PROJECT}" \
        HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="${SEND_CONF:-$STAND/harness.conf}" \
        HEARTBEAT_DIR="$LOG/heartbeat" CLAUDE_PROJECTS_DIR="$STAND/net" \
        bash "$HERE/tg_send.sh" "$@" > "$OUTPUT" 2>&1 || rc=$?
    printf '%s\n' "$rc"
}

# Метка стенда: по ней видно, что строка — наша, и в боевом журнале её быть не должно.
# Цифр пять: маска двери, не дождавшись судьи секретов на занятой машине, прячет слова с шестью
# латинскими буквами и цифрами, и метка пропадала бы из журнала.
STAMP="стенд$(python3 -c 'import secrets; print(secrets.randbelow(90000) + 10000)')"
# Имя файла — уникальное слово: ищется во всей строке журнала, в любом виде пути.
NAME_WORD="imyafayla$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
DOC="$STAND/$NAME_WORD.md"
printf 'документ стенда\n' > "$DOC"

LIVE_HITS_BEFORE=$(grep -c -F -- "$STAMP" "$LIVE_OUT_LOG" 2>/dev/null || true)
LIVE_HOOD_BEFORE=$(grep -c -F -- "$STAMP" "$LIVE_HOOD_LOG" 2>/dev/null || true)

echo "── контроль: текст ──"
TEXT="Демон резервной копии жив, копия за 03:00 на месте, метка $STAMP."
OUT_BEFORE=$(lines_in "$OUT_LOG")
case_check "контроль: текст доставлен, код 0" "0" "$(send --вид авария "$TEXT")"
case_check "контроль: в Bot API стенда один sendMessage" "1" "$(api_calls sendMessage)"
case_check "контроль: текстовая ветка пишет в журнал ровно одну строку" \
    "$((OUT_BEFORE + 1))" "$(lines_in "$OUT_LOG")"
case_check "контроль: у строки текста method == text" "text" "$(field "$(last_out)" method)"
# Ключи строки — английские, как у строки капота (write_hood_row): у двух журналов
# одной двери одни имена полей. Отсутствие старых ключей судится отдельно: строка с
# обоими именами прошла бы проверку новых. Значение from_session — через tostring:
# «// запасное» в field() съело бы законный false.
keys_of() { printf '%s' "$1" | jq -r '[has("level"), has("from_session"), has("uroven"), has("iz_sessii")] | map(tostring) | join(" ")' 2>/dev/null || echo "«не JSON»"; }
flag_of() { printf '%s' "$1" | jq -r '.from_session | tostring' 2>/dev/null || echo "«не JSON»"; }
case_check "ф2: строка tg_out — ключи level и from_session есть, uroven и iz_sessii нет" \
    "true true false false" "$(keys_of "$(last_out)")"
case_check "ф2: демон — from_session == false" "false" "$(flag_of "$(last_out)")"

echo "── (0) вложение пишется в журнал исходящих ──"
CAPTION="Расход токенов за сутки — подробный отчёт, метка $STAMP"
OUT_BEFORE=$(lines_in "$OUT_LOG")
case_check "вложение с подписью доставлено, код 0" "0" "$(send --вид авария --file "$DOC" --caption "$CAPTION")"
case_check "в Bot API стенда один sendDocument" "1" "$(api_calls sendDocument)"
case_check "сервер получил подпись знак в знак" "$CAPTION" \
    "$(grep '^sendDocument	' "$API_LOG" | head -n 1 | cut -f 2-)"
case_check "БОЛЬНОЙ СЛУЧАЙ: журнал исходящих вырос ровно на 1" \
    "$((OUT_BEFORE + 1))" "$(lines_in "$OUT_LOG")"
NEW_LINE=$(tail -n +"$((OUT_BEFORE + 1))" "$OUT_LOG" 2>/dev/null | head -n 1)
case_check "у новой строки method == file" "file" "$(field "$NEW_LINE" method)"
case_check "ф2: строка вложения — ключи level и from_session, без uroven и iz_sessii" \
    "true true false false" "$(keys_of "$NEW_LINE")"
case_check "text новой строки равен подписи знак в знак" "$CAPTION" "$(field "$NEW_LINE" text)"
# Пустой журнал прошёл бы «имени нет» даром — поэтому судим только при строке.
case_check "имени файла нет во всём журнале исходящих (И-3)" "нет" \
    "$([ -n "$NEW_LINE" ] || { echo «строки нет»; exit; }; grep -qF -- "$NAME_WORD" "$OUT_LOG" && echo есть || echo нет)"
case_check "пути стенда нет во всём журнале исходящих (И-3)" "нет" \
    "$([ -n "$NEW_LINE" ] || { echo «строки нет»; exit; }; grep -qF -- "$STAND" "$OUT_LOG" && echo есть || echo нет)"

echo "── (0) длинная подпись: в журнал — целиком ──"
LONG_CAPTION="$(python3 -c "
s = 'Расход токенов за сутки по сменам и помощникам, разбит по часам и задачам. '
print((s * 20)[:1180].rstrip())") метка $STAMP"
OUT_BEFORE=$(lines_in "$OUT_LOG")
case_check "условие: длинная подпись длиннее потолка подписи (1000)" "да" \
    "$([ "${#LONG_CAPTION}" -gt 1000 ] && echo да || echo "нет, ${#LONG_CAPTION}")"
case_check "вложение с длинной подписью доставлено, код 0" "0" \
    "$(send --вид авария --file "$DOC" --caption "$LONG_CAPTION")"
case_check "в Bot API стенда один sendDocument и хвост подписи sendMessage" "1 1" \
    "$(api_calls sendDocument) $(api_calls sendMessage)"
case_check "журнал исходящих вырос ровно на 1" "$((OUT_BEFORE + 1))" "$(lines_in "$OUT_LOG")"
NEW_LINE=$(tail -n +"$((OUT_BEFORE + 1))" "$OUT_LOG" 2>/dev/null | head -n 1)
case_check "у строки длинной подписи method == file" "file" "$(field "$NEW_LINE" method)"
# Сравнение — знак в знак, а в выводе — длина: 1200 знаков подписи прячут суть отказа.
LOGGED=$(field "$NEW_LINE" text)
case_check "text — подпись ЦЕЛИКОМ (${#LONG_CAPTION} зн.), а не укороченная" "совпадает" \
    "$([ "$LOGGED" = "$LONG_CAPTION" ] && echo совпадает || echo "${#LOGGED} зн.: ${LOGGED:0:60}")"

echo "── (1) вид у двери: маршрут по таблице channel-kinds.yaml ──"
HOOD="$LOG/under-hood.jsonl"
FAILS="$LOG/tg_failures.log"
QUEUE="$LOG/панель-недоставленное.jsonl"
all_calls() { wc -l < "$API_LOG" | tr -d ' '; }
hood_last() { tail -n 1 "$HOOD" 2>/dev/null | jq -r --arg k "$1" '.data[$k] // "«нет поля»"' 2>/dev/null || echo "«не JSON»"; }
out_says() { grep -qF -- "$1" "$OUTPUT" && echo да || echo нет; }

T="Ротация смены прошла, преемник на месте, метка $STAMP."
case_check "п.1: --вид авария доставлено, код 0" "0" "$(send --вид авария "$T")"
case_check "п.1: в Bot API стенда один sendMessage" "1" "$(api_calls sendMessage)"
case_check "п.1: строка tg_out несёт kind == авария" "авария" "$(field "$(last_out)" kind)"

OUT_BEFORE=$(lines_in "$OUT_LOG"); HOOD_BEFORE=$(lines_in "$HOOD")
case_check "п.2: --вид служебное — код 0" "0" "$(send --вид служебное "$T")"
case_check "п.2: БОЛЬНОЙ СЛУЧАЙ: ноль запросов к Bot API" "0" "$(all_calls)"
case_check "п.2: под капотом ровно одна новая строка" "$((HOOD_BEFORE + 1))" "$(lines_in "$HOOD")"
case_check "п.2: событие строки — hood.row" "hood.row" \
    "$(tail -n 1 "$HOOD" 2>/dev/null | jq -r '.event' 2>/dev/null)"
case_check "п.2: data.kind == служебное" "служебное" "$(hood_last kind)"
case_check "п.2: data.text — текст знак в знак" "$T" "$(hood_last text)"
case_check "п.2: data.method == hood" "hood" "$(hood_last method)"
case_check "п.2: дверь печатает «под капот»" "да" "$(out_says "под капот")"
case_check "п.2: журнал исходящих не вырос — в чат не ушло" "$OUT_BEFORE" "$(lines_in "$OUT_LOG")"

case_check "п.2: --вид отчёт — тоже под капот, ноль запросов" "0 0 отчёт" \
    "$(send --вид отчёт "$T") $(all_calls) $(hood_last kind)"

OUT_BEFORE=$(lines_in "$OUT_LOG"); HOOD_BEFORE=$(lines_in "$HOOD")
case_check "п.3: БОЛЬНОЙ СЛУЧАЙ: демон без вида — код 0, ноль запросов к Bot API" "0 0" \
    "$(send "$T") $(all_calls)"
case_check "п.3: демон без вида — весть цела под капотом с kind == служебное, tg_out не вырос" \
    "$((HOOD_BEFORE + 1)) служебное $T $OUT_BEFORE" \
    "$(lines_in "$HOOD") $(hood_last kind) $(hood_last text) $(lines_in "$OUT_LOG")"
# Признак беды без вида: ключ карточки бывает только у аварии, а пустой --вид — сломанная
# переменная звонящего. Обоих умолчание под капот не уводит.
case_check "п.3: демон без вида с --task — в чат аварией" "0 1 авария" \
    "$(send --task stand:trouble "$T") $(api_calls sendMessage) $(field "$(last_out)" kind)"
case_check "п.3: демон с пустым --вид — в чат аварией" "0 1 авария" \
    "$(send --вид "" "$T") $(api_calls sendMessage) $(field "$(last_out)" kind)"

FAIL_BEFORE=$(lines_in "$FAILS"); HOOD_BEFORE=$(lines_in "$HOOD")
case_check "п.4: --вид чепуха — код 4" "4" "$(send --вид чепуха "$T")"
case_check "п.4: --вид чепуха — ноль запросов" "0" "$(all_calls)"
case_check "п.4: --вид чепуха — причина видна на экране, а не только в журнале" "да" \
    "$(out_says "неизвестный вид «чепуха»")"
case_check "п.4: отказ записан в tg_failures.log" "да" \
    "$([ "$(lines_in "$FAILS")" -gt "$FAIL_BEFORE" ] && echo да || echo нет)"
case_check "п.4: --вид чепуха с --file — тоже код 4" "4" \
    "$(send --вид чепуха --file "$DOC" --caption "Отчёт стенда о виде, метка $STAMP")"
case_check "п.4: --вид чепуха с --file — ноль запросов" "0" "$(all_calls)"
case_check "п.4: под капот неизвестный вид не лёг" "$HOOD_BEFORE" "$(lines_in "$HOOD")"
case_check "ключ --вид без значения — отказ, ноль запросов" "1 0" "$(send "$T" --вид) $(all_calls)"

# Текст и вложение одним вызовом дверь делит на два вызова себя: вид обязан дойти до обоих,
# иначе авария демона целиком ложится под капот, а код двери — 0.
case_check "авария демона «текст + --file»: код 0, ушли и текст, и файл" "0 1 1" \
    "$(send --вид авария "$T" --file "$DOC" --caption "Подробности аварии стенда, метка $STAMP") $(api_calls sendMessage) $(api_calls sendDocument)"

# Потолок вложения — данные (ATTACHMENT_MAX_MB, умолчание 50 МБ — столько берёт Bot API
# документом; снимок он берёт до 10 МБ). Больше —
# отказ кодом 4 ДО запроса: «переделай файл», а не «повтори». Файлы стенда разреженные.
BIG_DOC="$STAND/bolshoy.bin"; truncate -s 21M "$BIG_DOC"
case_check "потолок: документ 21 МБ при умолчании 50 уходит — код 0, один запрос" "0 1" \
    "$(send --вид авария --file "$BIG_DOC" --caption "Большой файл стенда, метка $STAMP") $(api_calls sendDocument)"
HUGE_DOC="$STAND/ogromnyy.bin"; truncate -s 51M "$HUGE_DOC"
case_check "потолок: документ 51 МБ при умолчании 50 — код 4, ноль запросов" "4 0" \
    "$(send --вид авария --file "$HUGE_DOC" --caption "Огромный файл стенда, метка $STAMP") $(all_calls)"
case_check "потолок: причина называет размер и предел" "да" "$(out_says "51 МБ больше предела 50 МБ")"
case_check "потолок: образец harness.conf несёт то же умолчание" "ATTACHMENT_MAX_MB=50" \
    "$(grep '^ATTACHMENT_MAX_MB=' "$HERE/../harness/config/harness.conf")"
SMALL_CAP_CONF="$STAND/harness-attach.conf"; printf 'ATTACHMENT_MAX_MB=1\n' > "$SMALL_CAP_CONF"
MID_DOC="$STAND/sredniy.bin"; truncate -s 2M "$MID_DOC"
case_check "потолок — ключ harness.conf: 2 МБ при ATTACHMENT_MAX_MB=1 — код 4, ноль запросов" "4 0" \
    "$(SEND_CONF="$SMALL_CAP_CONF" send --вид авария --file "$MID_DOC" --caption "Средний файл стенда, метка $STAMP") $(all_calls)"
# Писатель настроек пускает дробь; сравнение чисел оболочки на ней падает, и предела не стало бы.
FRACTION_CONF="$STAND/harness-fraction.conf"; printf 'ATTACHMENT_MAX_MB=1.5\n' > "$FRACTION_CONF"
case_check "потолок дробью: 2 МБ при ATTACHMENT_MAX_MB=1.5 — код 4, ноль запросов" "4 0" \
    "$(SEND_CONF="$FRACTION_CONF" send --вид авария --file "$MID_DOC" --caption "Средний файл стенда, метка $STAMP") $(all_calls)"
BIG_PNG="$STAND/bolshoy.png"; truncate -s 11M "$BIG_PNG"
WIDE_CAP_CONF="$STAND/harness-wide.conf"; printf 'ATTACHMENT_MAX_MB=40\n' > "$WIDE_CAP_CONF"
case_check "потолок Bot API: снимок 11 МБ даже при пределе 40 — код 4, ноль запросов" "4 0" \
    "$(SEND_CONF="$WIDE_CAP_CONF" send --вид авария --photo "$BIG_PNG" --caption "Большой снимок стенда, метка $STAMP") $(all_calls)"

LONG=$(python3 -c "print('Демон сорок два мёртв, перезапуск не помог. ' * 60)")
case_check "условие п.12: длинную аварию правила отвергают, код 4" "4" "$(send --вид авария "$LONG")"
HOOD_BEFORE=$(lines_in "$HOOD")
case_check "п.12: длинное служебное — код 0, не 4" "0" "$(send --вид служебное "$LONG")"
case_check "п.12: ноль запросов" "0" "$(all_calls)"
case_check "п.12: строка под капотом" "$((HOOD_BEFORE + 1))" "$(lines_in "$HOOD")"

CAP="Сводка гигиены сервера за неделю, метка $STAMP"
case_check "вложение под капот: код 0" "0" "$(send --вид служебное --file "$DOC" --caption "$CAP")"
case_check "вложение под капот: ноль запросов" "0" "$(all_calls)"
case_check "вложение под капот: method == file, text == подпись" "file|$CAP" \
    "$(hood_last method)|$(hood_last text)"
case_check "вложение под капот: размер и sha256 файла" \
    "$(stat -c %s "$DOC") $(sha256sum "$DOC" | cut -d' ' -f1)" "$(hood_last size) $(hood_last sha256)"
case_check "вложение под капот: имени файла в журнале нет (И-3)" "нет" \
    "$([ -s "$HOOD" ] || { echo «журнала нет»; exit; }; grep -qF -- "$NAME_WORD" "$HOOD" && echo есть || echo нет)"

case_check "п.15: сессия без вида — доставлено" "0" "$(SEND_SESSION=proba-vida send "$T")"
case_check "п.15: сессия без вида — один sendMessage, kind == ответ" "1 ответ" \
    "$(api_calls sendMessage) $(field "$(last_out)" kind)"
case_check "ф2: сессия — from_session == true" "true" "$(flag_of "$(last_out)")"

# Подставной судья лимита — в своём проекте стенда: scripts — ссылки на настоящие,
# кроме limit_mark.py.
LIMIT_PROJECT="$STAND/proekt-limit"
mkdir -p "$LIMIT_PROJECT/scripts"
for f in "$HERE"/* "$HERE"/.[!.]*; do
    [ -e "$f" ] && ln -s "$f" "$LIMIT_PROJECT/scripts/$(basename "$f")"
done
rm -f "$LIMIT_PROJECT/scripts/limit_mark.py"
cat > "$LIMIT_PROJECT/scripts/limit_mark.py" <<'PY'
import os, sys
holds = os.environ.get("STAND_LIMIT") == "1"
if "--час-сброса" in sys.argv:
    print("15:00" if holds else ""); sys.exit(0)
sys.exit(0 if holds and "--лимит-держится" in sys.argv else 1)
PY
ln -s "$KOREN/harness" "$LIMIT_PROJECT/harness"
cp "$STAND_PROJECT/dev-map.yaml" "$LIMIT_PROJECT/"
case_check "условие п.11: лимит держится — авария придержана в очередь досыла" "0 0 да" \
    "$(STAND_LIMIT=1 SEND_PROJECT="$LIMIT_PROJECT" send --вид авария "$T") $(all_calls) $(out_says "ПРИДЕРЖАНО")"
QUEUE_BEFORE=$(lines_in "$QUEUE"); HOOD_BEFORE=$(lines_in "$HOOD")
case_check "п.8: лимит + служебное — код 0, ноль запросов" "0 0" \
    "$(STAND_LIMIT=1 SEND_PROJECT="$LIMIT_PROJECT" send --вид служебное "$T") $(all_calls)"
case_check "п.8: служебное легло под капот, очередь досыла не выросла" "$((HOOD_BEFORE + 1)) $QUEUE_BEFORE" \
    "$(lines_in "$HOOD") $(lines_in "$QUEUE")"
case_check "п.11: лимит + сводка — код 3, ноль запросов, очередь досыла не выросла" "3 0 $QUEUE_BEFORE" \
    "$(STAND_LIMIT=1 SEND_PROJECT="$LIMIT_PROJECT" send --вид сводка "$T") $(all_calls) $(lines_in "$QUEUE")"

# Последним: журнал под капотом только для чтения.
chmod 444 "$HOOD"
case_check "п.5: журнал под капотом не пишется — весть ушла в чат" "0 1" \
    "$(send --вид служебное "$T") $(api_calls sendMessage)"
case_check "п.5: ушла как авария" "авария" "$(field "$(last_out)" kind)"
case_check "п.5: текст начат пометкой о сломанном журнале" "да" \
    "$(field "$(last_out)" text | head -n 1 | grep -q 'журнал под капотом не пишется' && echo да || echo нет)"
chmod 644 "$HOOD"

echo "── (ф2) читатель таблицы: --разрешить <вид|\"\"> сессия|демон ──"
# Копия таблицы с умолчаниями, которых нет в боевой: умолчание, зашитое в код
# (сессия — ответ, демон — служебное), отсюда не проходит. Умолчания сессии и демона
# разные и с разными маршрутами — перепутанный звонящий виден.
KINDS_COPY="$STAND/kinds-kopiya.yaml"
python3 - "$KOREN/harness/config/channel-kinds.yaml" "$KINDS_COPY" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
data["умолчание"] = {"сессия": "вопрос", "демон": "отчёт"}
open(sys.argv[2], "w", encoding="utf-8").write(yaml.safe_dump(data, allow_unicode=True))
PY
KINDS_BAD="$STAND/kinds-negodnye.yaml"
printf 'виды:\n  служебное: {маршрут: куда-то}\nумолчание: {сессия: служебное, демон: служебное}\n' > "$KINDS_BAD"
KINDS_LIB="$HERE/lib/channel_kinds.py"
resolve() {  # $1 = таблица, остальное — доводы --разрешить; печатает «код|вывод»
    local table="$1" out rc=0; shift
    out=$(HARNESS_CHANNEL_KINDS="$table" python3 "$KINDS_LIB" --разрешить "$@" 2>/dev/null) || rc=$?
    printf '%s|%s' "$rc" "$out"
}
TAB=$'\t'
case_check "ф2 --разрешить: вид задан (служебное, сессия) — «служебное<TAB>капот»" \
    "0|служебное${TAB}капот" "$(resolve "$KINDS_COPY" служебное сессия)"
case_check "ф2 --разрешить: вид задан (авария, демон) — «авария<TAB>чат»" \
    "0|авария${TAB}чат" "$(resolve "$KINDS_COPY" авария демон)"
case_check "ф2 --разрешить: пустой вид демона — умолчание демона из таблицы" \
    "0|отчёт${TAB}капот" "$(resolve "$KINDS_COPY" "" демон)"
case_check "ф2 --разрешить: пустой вид сессии — умолчание сессии из таблицы" \
    "0|вопрос${TAB}чат" "$(resolve "$KINDS_COPY" "" сессия)"
case_check "ф2 --разрешить: БОЛЬНОЙ СЛУЧАЙ: неизвестный вид — код 4, вывода нет" \
    "4|" "$(resolve "$KINDS_COPY" чепуха демон)"
case_check "ф2 --разрешить: данные негодны (маршрут не из двух) — код 2" \
    "2|" "$(resolve "$KINDS_BAD" служебное демон)"
case_check "ф2 --разрешить: файла таблицы нет — код 2" \
    "2|" "$(resolve "$STAND/net-takoj.yaml" "" демон)"

echo "── (ф2) дверь: умолчание вида — из таблицы, не из кода ──"
OUT_BEFORE=$(lines_in "$OUT_LOG"); HOOD_BEFORE=$(lines_in "$HOOD")
case_check "ф2: демон без --вид, умолчание демона в копии — отчёт: код 0, ноль запросов" "0 0" \
    "$(HARNESS_CHANNEL_KINDS="$KINDS_COPY" send "$T") $(all_calls)"
case_check "ф2: демон без --вид — строка под капотом с kind == отчёт, tg_out не вырос" \
    "$((HOOD_BEFORE + 1)) отчёт $OUT_BEFORE" "$(lines_in "$HOOD") $(hood_last kind) $(lines_in "$OUT_LOG")"
case_check "ф2: сессия без --вид, умолчание сессии в копии — вопрос: в чат, kind == вопрос" "0 1 вопрос" \
    "$(HARNESS_CHANNEL_KINDS="$KINDS_COPY" SEND_SESSION=proba-vida send "$T") $(api_calls sendMessage) $(field "$(last_out)" kind)"
# Таблица не читается — весть не теряется: чат и вид «авария», кто бы ни звал.
case_check "ф2: таблицы нет, демон без --вид — в чат аварией" "0 1 авария" \
    "$(HARNESS_CHANNEL_KINDS="$STAND/net-takoj.yaml" send "$T") $(api_calls sendMessage) $(field "$(last_out)" kind)"
case_check "ф2: таблицы нет, сессия без --вид — в чат аварией" "0 1 авария" \
    "$(HARNESS_CHANNEL_KINDS="$STAND/net-takoj.yaml" SEND_SESSION=proba-vida send "$T") $(api_calls sendMessage) $(field "$(last_out)" kind)"
case_check "ф2: таблицы нет, --вид служебное — в чат аварией, а не под капот" "0 1 авария" \
    "$(HARNESS_CHANNEL_KINDS="$STAND/net-takoj.yaml" send --вид служебное "$T") $(api_calls sendMessage) $(field "$(last_out)" kind)"

echo "── статус вне сессии: слово смены, умолчание демона его не прячет ──"
HOOD_BEFORE=$(lines_in "$HOOD")
send --статус "Сделано: проба статуса. Делается: стенд. Дальше: итог, метка $STAMP." > /dev/null
case_check "демон, --статус без --вид: kind == ответ, под капот не лёг" "ответ $HOOD_BEFORE" \
    "$(field "$(last_out)" kind) $(lines_in "$HOOD")"

echo "── (ф2) дверь зовёт читателя таблицы для маршрута один раз ──"
# Счёт на ходу, а не только по тексту: вызов через переменную с путём прячется от
# grep, но не от счётчика. Проект стенда: scripts и scripts/lib — ссылки на
# настоящие, кроме channel_kinds.py — он пишет свой довод в счёт и зовёт настоящий.
COUNT_PROJECT="$STAND/proekt-schet"
CALLS="$STAND/kinds-zovy.txt"
mkdir -p "$COUNT_PROJECT/scripts/lib"
for f in "$HERE"/* "$HERE"/.[!.]*; do
    [ -e "$f" ] && [ "$(basename "$f")" != lib ] && ln -s "$f" "$COUNT_PROJECT/scripts/$(basename "$f")"
done
for f in "$HERE"/lib/* "$HERE"/lib/.[!.]*; do
    [ -e "$f" ] && [ "$(basename "$f")" != channel_kinds.py ] && ln -s "$f" "$COUNT_PROJECT/scripts/lib/$(basename "$f")"
done
cat > "$COUNT_PROJECT/scripts/lib/channel_kinds.py" <<PY
import runpy, sys
with open("$CALLS", "a", encoding="utf-8") as fh:
    fh.write((sys.argv[1] if len(sys.argv) > 1 else "«без доводов»") + "\n")
sys.argv[0] = "$KINDS_LIB"
runpy.run_path("$KINDS_LIB", run_name="__main__")
PY
ln -s "$KOREN/harness" "$COUNT_PROJECT/harness"
cp "$STAND_PROJECT/dev-map.yaml" "$COUNT_PROJECT/"
calls_route() { grep -cv -- '^--записать$' "$CALLS" 2>/dev/null || true; }
calls_write() { grep -c -- '^--записать$' "$CALLS" 2>/dev/null || true; }
: > "$CALLS"
case_check "ф2 счёт: --вид авария в чат — доставлено, зов читателя для маршрута ровно один" "0 1" \
    "$(SEND_PROJECT="$COUNT_PROJECT" send --вид авария "$T") $(calls_route)"
: > "$CALLS"
case_check "ф2 счёт: без --вид — доставлено, зов для маршрута ровно один" "0 1" \
    "$(SEND_PROJECT="$COUNT_PROJECT" send "$T") $(calls_route)"
: > "$CALLS"
case_check "ф2 счёт: --вид служебное — один зов для маршрута и один --записать" "0 1 1" \
    "$(SEND_PROJECT="$COUNT_PROJECT" send --вид служебное "$T") $(calls_route) $(calls_write)"
# По тексту: строки, где позван channel_kinds.py, кроме комментариев и --записать.
case_check "ф2 текст: в tg_send.sh один вызов channel_kinds.py вне --записать" "1" \
    "$(grep -v '^[[:space:]]*#' "$HERE/tg_send.sh" | grep 'channel_kinds\.py' | grep -cv -- '--записать' || true)"

echo "── (ф2) имена в двери — английские, не транслит ──"
OLD_NAMES='zapisat_ishodyashchee|ZHDU_KLYUCH|NE_DOSYLAT|JA_DOSYL|BEZ_UCHETA_LIMITA|SBROS_CHAS|iz_sessii|uroven'
case_check "ф2: в tg_send.sh нет старых имён ($OLD_NAMES)" "0" \
    "$(grep -cE -- "$OLD_NAMES" "$HERE/tg_send.sh" || true)"
# Отсутствие старых имён прошло бы и при другом транслите — новые названы поимённо.
case_check "ф2: в tg_send.sh есть record_outgoing, PENDING_KEY, NO_RESEND, IS_RESEND, IGNORE_LIMIT, RESET_AT" "" \
    "$(for n in 'record_outgoing()' PENDING_KEY NO_RESEND IS_RESEND IGNORE_LIMIT RESET_AT; do
           grep -qF -- "$n" "$HERE/tg_send.sh" || printf '%s ' "нет:$n"; done)"

echo "── (ф2) реестр мутаций знает читателя таблицы ──"
REGISTRY="$KOREN/harness/config/probe-mutations.yaml"
case_check "ф2 реестр: есть запись с механизмом scripts/lib/channel_kinds.py, мутациями и пробой двери или самотестом" "да" \
    "$(python3 - "$REGISTRY" <<'PY'
import sys, yaml
probes = (yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("пробы") or {}
def mechs(spec):
    m = spec.get("механизм")
    return m if isinstance(m, list) else [m]
hits = [key for key, spec in probes.items()
        if isinstance(spec, dict) and "scripts/lib/channel_kinds.py" in mechs(spec)
        and spec.get("мутация")
        and any(w in str(spec.get("доказательство") or "")
                for w in ("test_tg_send_route.sh", "channel_kinds.py --selftest"))
        # Прибор зовёт из копии путь КЛЮЧА, найденный в доказательстве: иначе
        # «мутацию некуда подставить», и запись не гоняется ни разу.
        and key.split("#")[0] in str(spec.get("доказательство") or "")]
print("да" if hits else f"нет (проб в реестре: {len(probes)})")
PY
)"
# Судятся записи двери, а не весь файл: мутация обратного чтения iz_sessii у
# channel_reply.py (старые строки журнала, И-1) законно несёт старое имя поля.
case_check "ф2 реестр: старых имён двери нет ни в одной записи двери" "0" \
    "$(python3 - "$REGISTRY" "$OLD_NAMES" <<'PY'
import re, sys, yaml
probes = (yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("пробы") or {}
door = [s for s in probes.values() if isinstance(s, dict)
        and "scripts/tg_send.sh" in (s.get("механизм") if isinstance(s.get("механизм"), list) else [s.get("механизм")])]
print(sum(1 for s in door for m in s.get("мутация") or [] if re.search(sys.argv[2], str(m)))
      if door else "нет записей двери")
PY
)"

echo "── (ф3) «сессия или отчёт» — одно определение на всю дверь ──"
# Отчёт смены (HARNESS_REPORT без CLAUDE_CODE_SESSION_ID) — та же сессия: вид «ответ»,
# и from_session в обоих журналах, иначе страж ответа не сочтёт его ответом.
case_check "MINOR 3: отчёт без --вид — в чат, kind == ответ (не авария демона)" "0 1 ответ" \
    "$(SEND_REPORT=1 send "$T") $(api_calls sendMessage) $(field "$(last_out)" kind)"
case_check "MINOR 2: отчёт — from_session == true в tg_out" "true" "$(flag_of "$(last_out)")"
case_check "MINOR 2: отчёт --вид служебное — под капот, data.from_session == true" "0 true" \
    "$(SEND_REPORT=1 send --вид служебное "$T") $(tail -n 1 "$HOOD" 2>/dev/null | jq -r '.data.from_session | tostring' 2>/dev/null || echo «не JSON»)"
case_check "MINOR 2: признак «сессия или отчёт» вычислен в tg_send.sh в одном месте" "1" \
    "$(grep -v '^[[:space:]]*#' "$HERE/tg_send.sh" | grep -c 'HARNESS_REPORT:-' || true)"

echo "── (4) картинка: --photo <png> --caption … --вид сводка ──"
# Сводка уходит картинкой (sendPhoto), а не документом: документ владелец открывает
# отдельно, картинку видит в ленте. Кнопка «Живая карта» едет под сводкой, как раньше
# под статусом (спека §6.2): статус ушёл под капот, другой двери к карте в ленте нет.
# Имя файла — то же уникальное слово: его не должно быть ни в одном журнале (И-3).
PNG="$STAND/$NAME_WORD.png"
python3 -c "import base64, sys; open(sys.argv[1], 'wb').write(base64.b64decode(
'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='))" "$PNG"
PNG_SIZE=$(stat -c %s "$PNG")
PANEL_CONF="$STAND/harness-panel.conf"
printf 'PANEL_URL="https://panel.stend.invalid"\n' > "$PANEL_CONF"
HELD="$LOG/придержано-лимитом.jsonl"
# Что сервер получил в запросе номер $2 (с 1) метода $1: $3 — photo (размер файла
# формы), caption или button («текст|url» кнопки web_app, иначе «нет кнопки»).
req() {
    python3 - "$API_JSON" "$@" <<'PY' 2>/dev/null || echo "«не разобрать»"
import json, sys
path, method, n, what = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
rows = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
rows = [r for r in rows if r["method"] == method]
if len(rows) < n:
    print("«нет запроса»"); sys.exit()
row = rows[n - 1]
if what == "photo":
    print(row["files"].get("photo", "«нет поля photo»"))
elif what == "caption":
    print(row["fields"].get("caption", "«нет подписи»"))
else:
    markup = row["fields"].get("reply_markup") or ""
    buttons = [b for line in (json.loads(markup)["inline_keyboard"] if markup else []) for b in line if "web_app" in b]
    print(f'{buttons[0]["text"]}|{buttons[0]["web_app"]["url"]}' if buttons else "нет кнопки")
PY
}
LIVE_MAP="Живая карта|https://panel.stend.invalid/puls"
CAP1="Сводка: сделано 3, аварий нет, метка $STAMP"

OUT_BEFORE=$(lines_in "$OUT_LOG")
case_check "(4).1: --photo --вид сводка — код 0" "0" "$(send --photo "$PNG" --caption "$CAP1" --вид сводка)"
case_check "(4).1: БОЛЬНОЙ СЛУЧАЙ: ровно один запрос, и это sendPhoto (не sendDocument, хвоста нет)" "1 1" \
    "$(all_calls) $(api_calls sendPhoto)"
case_check "(4).1: поле photo — файл целиком ($PNG_SIZE байт)" "$PNG_SIZE" "$(req sendPhoto 1 photo)"
case_check "(4).1: caption знак в знак" "$CAP1" "$(req sendPhoto 1 caption)"
case_check "(4).1: без PANEL_URL кнопки нет" "нет кнопки" "$(req sendPhoto 1 button)"
case_check "(4).1: журнал исходящих вырос ровно на 1" "$((OUT_BEFORE + 1))" "$(lines_in "$OUT_LOG")"
case_check "(4).1: строка tg_out — method photo, kind сводка, text — подпись" "photo|сводка|$CAP1" \
    "$(field "$(last_out)" method)|$(field "$(last_out)" kind)|$(field "$(last_out)" text)"
case_check "(4).1: имени картинки нет в журнале исходящих (И-3)" "нет" \
    "$([ "$(lines_in "$OUT_LOG")" -gt "$OUT_BEFORE" ] || { echo «строки нет»; exit; }; grep -qF -- "$NAME_WORD" "$OUT_LOG" && echo есть || echo нет)"
case_check "(4).1: «--фото» — тот же --photo: код 0, один sendPhoto" "0 1" \
    "$(send --фото "$PNG" --caption "$CAP1" --вид сводка) $(api_calls sendPhoto)"

case_check "(4).2: личный чат, https-панель — код 0, один sendPhoto" "0 1" \
    "$(SEND_CONF="$PANEL_CONF" send --photo "$PNG" --caption "$CAP1" --вид сводка) $(api_calls sendPhoto)"
case_check "(4).2: БОЛЬНОЙ СЛУЧАЙ: под картинкой кнопка web_app «Живая карта» на <панель>/puls" \
    "$LIVE_MAP" "$(req sendPhoto 1 button)"
case_check "(4).2: групповой чат — код 0, один sendPhoto" "0 1" \
    "$(SEND_CONF="$PANEL_CONF" SEND_CHAT=-100500 send --photo "$PNG" --caption "$CAP1" --вид сводка) $(api_calls sendPhoto)"
case_check "(4).2: групповой чат — кнопки нет (web_app там отвергается)" "нет кнопки" "$(req sendPhoto 1 button)"
# Сводка текстом (художник без convert) — та же весть: кнопка едет и под ней.
case_check "(4).2: сводка текстом, личный чат — код 0, один sendMessage" "0 1" \
    "$(SEND_CONF="$PANEL_CONF" send --вид сводка "$CAP1") $(api_calls sendMessage)"
case_check "(4).2: сводка текстом — кнопка «Живая карта» под ней" "$LIVE_MAP" "$(req sendMessage 1 button)"
case_check "(4).2: весть другого вида (авария) кнопку не несёт" "0 нет кнопки" \
    "$(SEND_CONF="$PANEL_CONF" send --вид авария "$CAP1") $(req sendMessage 1 button)"

touch "$REFUSE_BUTTON"
OUT_BEFORE=$(lines_in "$OUT_LOG")
case_check "(4).3: кнопку отвергли (400 BUTTON_TYPE_INVALID) — картинка всё равно доставлена, код 0" "0" \
    "$(SEND_CONF="$PANEL_CONF" send --photo "$PNG" --caption "$CAP1" --вид сводка)"
case_check "(4).3: два sendPhoto: первый с кнопкой, повтор без неё" "2|$LIVE_MAP|нет кнопки" \
    "$(api_calls sendPhoto)|$(req sendPhoto 1 button)|$(req sendPhoto 2 button)"
case_check "(4).3: повтор несёт ту же картинку и подпись" "$PNG_SIZE|$CAP1" \
    "$(req sendPhoto 2 photo)|$(req sendPhoto 2 caption)"
case_check "(4).3: в журнале исходящих одна строка, method photo" "$((OUT_BEFORE + 1)) photo" \
    "$(lines_in "$OUT_LOG") $(field "$(last_out)" method)"
rm -f "$REFUSE_BUTTON"

QUEUE_BEFORE=$(lines_in "$QUEUE"); HELD_BEFORE=$(lines_in "$HELD")
case_check "(4).4: лимит + картинка-сводка — код 3, ноль запросов, очередь досыла не выросла" "3 0 $QUEUE_BEFORE" \
    "$(STAND_LIMIT=1 SEND_PROJECT="$LIMIT_PROJECT" send --photo "$PNG" --caption "$CAP1" --вид сводка) $(all_calls) $(lines_in "$QUEUE")"
# Придержанная строка — о вложении, а не текст «--photo»: дверь узнала флаг до лимита.
case_check "(4).4: придержано одной строкой, и в ней не флаг вместо вести" "$((HELD_BEFORE + 1)) не флаг" \
    "$(lines_in "$HELD") $(tail -n 1 "$HELD" 2>/dev/null | jq -r '.text' 2>/dev/null | grep -q '^--' && echo флаг || echo не флаг)"
case_check "(4).5: лимит + --несмотря-на-лимит — картинка ушла: код 0, один sendPhoto" "0 1" \
    "$(STAND_LIMIT=1 SEND_PROJECT="$LIMIT_PROJECT" send --photo "$PNG" --caption "$CAP1" --вид сводка --несмотря-на-лимит) $(api_calls sendPhoto)"

HOOD_BEFORE=$(lines_in "$HOOD")
CAP6="Снимок графика диска за сутки, метка $STAMP"
case_check "(4).6: картинка служебная — под капот: код 0, ноль запросов" "0 0" \
    "$(send --вид служебное --photo "$PNG" --caption "$CAP6") $(all_calls)"
case_check "(4).6: строка под капотом — method photo, text — подпись" "$((HOOD_BEFORE + 1))|photo|$CAP6" \
    "$(lines_in "$HOOD")|$(hood_last method)|$(hood_last text)"
case_check "(4).6: размер и sha256 картинки" \
    "$PNG_SIZE $(sha256sum "$PNG" | cut -d' ' -f1)" "$(hood_last size) $(hood_last sha256)"
case_check "(4).6: имени картинки в журнале под капотом нет (И-3)" "нет" \
    "$([ -s "$HOOD" ] || { echo «журнала нет»; exit; }; grep -qF -- "$NAME_WORD" "$HOOD" && echo есть || echo нет)"

NAKED_RC=$(send --photo "$PNG" --вид сводка)
case_check "(4).7: картинка без подписи — отказ «без внятной подписи», ноль запросов" "отказ да 0" \
    "$([ "$NAKED_RC" != 0 ] && echo отказ || echo "код 0") $(out_says "без внятной подписи") $(all_calls)"
NAKED_RC=$(send --photo "$PNG" --caption "ответ" --вид сводка)
case_check "(4).7: подпись-отписка «ответ» — тот же отказ, ноль запросов" "отказ да 0" \
    "$([ "$NAKED_RC" != 0 ] && echo отказ || echo "код 0") $(out_says "без внятной подписи") $(all_calls)"

case_check "(4).8: --вид чепуха с --photo — код 4, ноль запросов" "4 0" \
    "$(send --вид чепуха --photo "$PNG" --caption "$CAP1") $(all_calls)"

echo "── (5) звонящие: служебное сторожа — под капот, авария — в чат ──"
# Код звонящих — вырезкой из живых файлов: судится сам зов с его ключами, дверь настоящая.
# HARNESS_CALLERS_ROOT — другое дерево звонящих (красный прогон на прежней редакции).
CALLERS="${HARNESS_CALLERS_ROOT:-$KOREN}"
WARDEN="$CALLERS/harness/demons/session-warden.sh"
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"
warden_text "$WARDEN" > "$STAND/warden-text.sh"; WARDEN="$STAND/warden-text.sh"
SENTINEL="$CALLERS/harness/demons/sentinel.sh"
STREAM="$CALLERS/harness/demons/checks-stream.sh"
CALL_LOG="$STAND/zvonok"
mkdir -p "$CALL_LOG"
fn_of() { awk -v head="$2() {" 'index($0, head) == 1 { on = 1 } on { print } on && /^}/ { exit }' "$1"; }
hood_src() { tail -n 1 "$HOOD" 2>/dev/null | jq -r '.src' 2>/dev/null; }
call() {  # $1 = код звонящего; LOG_DIR двери — стенда, метки звонящего — в CALL_LOG
    : > "$API_LOG"; : > "$API_JSON"
    printf '%s\n' 'say() { :; }; jlog() { :; }; alert_task() { printf "%s\n" "$*" >> "$CALL_LOG/kartochki"; }' \
        "source \"$HERE/lib/repeat_alarm.sh\"" "$1" > "$STAND/zvonok.sh"
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        -u HARNESS_LOG_DIR -u HARNESS_SENDER -u TG_CHAT_ID -u PANEL_URL -u STATUS_WIDGET_PANEL_URL \
        TG_API_BASE="$API_BASE" HARNESS_HOME="$STAND" LOG_DIR="$LOG" CALL_LOG="$CALL_LOG" PROJECT_DIR="$STAND_PROJECT" \
        HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
        HEARTBEAT_DIR="$LOG/heartbeat" CLAUDE_PROJECTS_DIR="$STAND/net" \
        bash "$STAND/zvonok.sh" > "$OUTPUT" 2>&1 || true
}
verdict() { printf '%s %s' "$(all_calls)" "$(( $(lines_in "$HOOD") - HOOD_BEFORE ))"; }  # «в чат под капот»

REVIVED=$(awk '/jlog "agent_revived".*сессии не было/ { on = 1; next } on && /^        else$/ { exit } on { print }' "$WARDEN")
case_check "(5) условие: вырезки звонящих не пусты" "да" \
    "$([ -n "$REVIVED" ] && [ -n "$(fn_of "$WARDEN" tg_send)" ] && [ -n "$(fn_of "$SENTINEL" сказать_раз)" ] \
       && [ -n "$(fn_of "$WARDEN" report_revival)" ] && [ -n "$(fn_of "$SENTINEL" доложить_подъём)" ] \
       && [ -n "$(fn_of "$STREAM" tell_owner_once)" ] && echo да || echo нет)"
HOOD_BEFORE=$(lines_in "$HOOD")
call "$(fn_of "$WARDEN" tg_send)
$(fn_of "$WARDEN" report_revival)
подхватить_работу() { :; }
DEAD_STAMP=\"\$CALL_LOG/agent-pane.told\"; AGENT_DEAD_COOLDOWN_MIN=120; AGENT_START_CMD='claude $STAMP'
$REVIVED"
case_check "БОЛЬНОЙ СЛУЧАЙ (5).1: сторож «поднял заново» — ноль запросов, строка под капотом" "0 1" "$(verdict)"
case_check "(5).1: отправитель строки назван" "harness/demons/session-warden.sh" "$(hood_src)"
case_check "(5).1: карточка заведена, метка аварии «агента нет» не занята" "да нет" \
    "$(grep -q -- '--key session-warden:no-agent' "$CALL_LOG/kartochki" 2>/dev/null && echo да || echo нет) $([ -e "$CALL_LOG/agent-pane.told" ] && echo да || echo нет)"

HOOD_BEFORE=$(lines_in "$HOOD")
call "$(fn_of "$WARDEN" tg_send)
$(fn_of "$WARDEN" подавлен_кулдауном)
$(fn_of "$WARDEN" сказать_владельцу_о_молчании)
PULSE_OWNER_MIN=60; TRANSCRIPT=
сказать_владельцу_о_молчании 200 5"
case_check "(5).2: авария сторожа «смена не отчитывается» — в чат, под капотом ничего" "1 0" "$(verdict)"
case_check "(5).2: вид в журнале исходящих — авария" "авария" "$(field "$(last_out)" kind)"

UNIT_LOOP=$(awk '/^for unit in \$UNITS; do/ { on = 1 } on { print } on && /^done$/ { exit }' "$SENTINEL")
unit_call() {  # $1 = код systemctl restart
    HOOD_BEFORE=$(lines_in "$HOOD")
    call "$(fn_of "$SENTINEL" tg_send)
$(fn_of "$SENTINEL" сказать_раз)
$(fn_of "$SENTINEL" доложить_подъём)
состояние_юнита() { echo failed; }; решение_по_юниту() { echo поднять; }
sudo() { return $1; }; systemctl() { return $1; }
SENTINEL_COOLDOWN_MIN=120; RC=0; UNITS=harness-dispatcher
$UNIT_LOOP"
}
unit_call 0
case_check "(5).3: юнит перезапущен сам — под капот" "0 1" "$(verdict)"
unit_call 1
case_check "(5).3: тот же юнит следом НЕ поднялся — авария в чат, строка капота её не глушит" "1 0" "$(verdict)"

stream_call() {  # $1 = текст, $2 = вид
    HOOD_BEFORE=$(lines_in "$HOOD")
    call "source \"\$PROJECT_DIR/scripts/lib/channel_send.sh\"
$(fn_of "$STREAM" tell_owner_once)
tell_owner_once '$1' $2"
}
stream_call "Поток проверок не шёл: лимит подписки, метка $STAMP." служебное
case_check "(5).4: поток проверок, лимит — под капот" "0 1" "$(verdict)"
case_check "(5).4: channel_send называет отправителя" "harness/demons/checks-stream.sh" "$(hood_src)"
stream_call "Поток проверок упал, код 1, метка $STAMP." авария
case_check "(5).4: падение в те же сутки — в чат, служебное его места не заняло" "1 0" "$(verdict)"

echo "── стенд не тронул боевой журнал ──"
# Не mtime: боевой журнал пишут живые демоны во время прогона. Судим по метке стенда.
if [ -f "$LIVE_OUT_LOG" ]; then
    case_check "метки стенда в боевом $LIVE_OUT_LOG не прибавилось" "$LIVE_HITS_BEFORE" \
        "$(grep -c -F -- "$STAMP" "$LIVE_OUT_LOG" 2>/dev/null || true)"
else
    echo "  ПРОПУСК боевого журнала нет ($LIVE_OUT_LOG) — случай не судим"
fi
if [ -f "$LIVE_HOOD_LOG" ]; then
    case_check "метки стенда в боевом $LIVE_HOOD_LOG не прибавилось" "$LIVE_HOOD_BEFORE" \
        "$(grep -c -F -- "$STAMP" "$LIVE_HOOD_LOG" 2>/dev/null || true)"
else
    echo "  ПРОПУСК боевого журнала нет ($LIVE_HOOD_LOG) — случай не судим"
fi

if [ "$CASES_FAILED" -eq 0 ]; then
    printf '\nПРОБА ЗЕЛЁНАЯ: случаев %d\n' "$CASES_PATHS"; exit 0
fi
printf '\nПРОБА КРАСНАЯ: неудач %d из %d\n' "$CASES_FAILED" "$CASES_PATHS"; exit 1
