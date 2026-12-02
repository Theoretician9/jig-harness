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
# запрос был одной строкой.
cat > "$STAND/api.py" <<'PYEOF'
import json
import sys
import urllib.parse
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, HTTPServer

port_file, ready, log = sys.argv[1], sys.argv[2], sys.argv[3]


def form_fields(content_type, body):
    if content_type.startswith("multipart/form-data"):
        head = f"Content-Type: {content_type}\r\n\r\n".encode()
        msg = BytesParser(policy=HTTP).parsebytes(head + body)
        fields = {}
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name and part.get_filename() is None:
                # Без charset в части email отдал бы кириллицу ASCII-заменой: curl шлёт UTF-8.
                fields[name] = part.get_payload(decode=True).decode("utf-8")
        return fields
    return {k: v[0] for k, v in urllib.parse.parse_qs(body.decode()).items()}


class Handler(BaseHTTPRequestHandler):
    def reply(self, result):
        raw = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        fields = form_fields(self.headers.get("Content-Type", ""), self.rfile.read(length))
        method = self.path.rsplit("/", 1)[-1].split("?", 1)[0]
        said = fields.get("caption") or fields.get("text") or ""
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{method}\t{' '.join(said.splitlines())}\n")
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
: > "$API_LOG"
python3 "$STAND/api.py" "$STAND/api.port" "$STAND/api.ready" "$API_LOG" > "$STAND/api.out" 2>&1 &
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
send() {
    local rc=0
    : > "$API_LOG"
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        TG_API_BASE="$API_BASE" HARNESS_HOME="$STAND" LOG_DIR="$LOG" PROJECT_DIR="$STAND_PROJECT" \
        HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$STAND/harness.conf" \
        HEARTBEAT_DIR="$LOG/heartbeat" CLAUDE_PROJECTS_DIR="$STAND/net" \
        bash "$HERE/tg_send.sh" "$@" > "$OUTPUT" 2>&1 || rc=$?
    printf '%s\n' "$rc"
}

# Метка стенда: по ней видно, что строка — наша, и в боевом журнале её быть не должно.
STAMP="stend$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
# Имя файла — уникальное слово: ищется во всей строке журнала, в любом виде пути.
NAME_WORD="imyafayla$(python3 -c 'import secrets; print(secrets.token_hex(6))')"
DOC="$STAND/$NAME_WORD.md"
printf 'документ стенда\n' > "$DOC"

LIVE_HITS_BEFORE=$(grep -c -F -- "$STAMP" "$LIVE_OUT_LOG" 2>/dev/null || true)

echo "── контроль: текст ──"
TEXT="Демон резервной копии жив, копия за 03:00 на месте, метка $STAMP."
OUT_BEFORE=$(lines_in "$OUT_LOG")
case_check "контроль: текст доставлен, код 0" "0" "$(send "$TEXT")"
case_check "контроль: в Bot API стенда один sendMessage" "1" "$(api_calls sendMessage)"
case_check "контроль: текстовая ветка пишет в журнал ровно одну строку" \
    "$((OUT_BEFORE + 1))" "$(lines_in "$OUT_LOG")"
case_check "контроль: у строки текста method == text" "text" "$(field "$(last_out)" method)"

echo "── (0) вложение пишется в журнал исходящих ──"
CAPTION="Расход токенов за сутки — подробный отчёт, метка $STAMP"
OUT_BEFORE=$(lines_in "$OUT_LOG")
case_check "вложение с подписью доставлено, код 0" "0" "$(send --file "$DOC" --caption "$CAPTION")"
case_check "в Bot API стенда один sendDocument" "1" "$(api_calls sendDocument)"
case_check "сервер получил подпись знак в знак" "$CAPTION" \
    "$(grep '^sendDocument	' "$API_LOG" | head -n 1 | cut -f 2-)"
case_check "БОЛЬНОЙ СЛУЧАЙ: журнал исходящих вырос ровно на 1" \
    "$((OUT_BEFORE + 1))" "$(lines_in "$OUT_LOG")"
NEW_LINE=$(tail -n +"$((OUT_BEFORE + 1))" "$OUT_LOG" 2>/dev/null | head -n 1)
case_check "у новой строки method == file" "file" "$(field "$NEW_LINE" method)"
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
    "$(send --file "$DOC" --caption "$LONG_CAPTION")"
case_check "в Bot API стенда один sendDocument и хвост подписи sendMessage" "1 1" \
    "$(api_calls sendDocument) $(api_calls sendMessage)"
case_check "журнал исходящих вырос ровно на 1" "$((OUT_BEFORE + 1))" "$(lines_in "$OUT_LOG")"
NEW_LINE=$(tail -n +"$((OUT_BEFORE + 1))" "$OUT_LOG" 2>/dev/null | head -n 1)
case_check "у строки длинной подписи method == file" "file" "$(field "$NEW_LINE" method)"
# Сравнение — знак в знак, а в выводе — длина: 1200 знаков подписи прячут суть отказа.
LOGGED=$(field "$NEW_LINE" text)
case_check "text — подпись ЦЕЛИКОМ (${#LONG_CAPTION} зн.), а не укороченная" "совпадает" \
    "$([ "$LOGGED" = "$LONG_CAPTION" ] && echo совпадает || echo "${#LOGGED} зн.: ${LOGGED:0:60}")"

echo "── стенд не тронул боевой журнал ──"
# Не mtime: боевой журнал пишут живые демоны во время прогона. Судим по метке стенда.
if [ -f "$LIVE_OUT_LOG" ]; then
    case_check "метки стенда в боевом $LIVE_OUT_LOG не прибавилось" "$LIVE_HITS_BEFORE" \
        "$(grep -c -F -- "$STAMP" "$LIVE_OUT_LOG" 2>/dev/null || true)"
else
    echo "  ПРОПУСК боевого журнала нет ($LIVE_OUT_LOG) — случай не судим"
fi

if [ "$CASES_FAILED" -eq 0 ]; then
    printf '\nПРОБА ЗЕЛЁНАЯ: случаев %d\n' "$CASES_PATHS"; exit 0
fi
printf '\nПРОБА КРАСНАЯ: неудач %d из %d\n' "$CASES_FAILED" "$CASES_PATHS"; exit 1
