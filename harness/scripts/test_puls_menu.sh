#!/usr/bin/env bash
#
# test_puls_menu.sh — проба команды /puls в меню бота.
#
# /puls отвечает сводкой картинкой (художник scripts/digest-picture.py --по-запросу,
# дверь tg_send.sh --photo) с кнопкой web_app «Живая карта» под ней. Кнопку собирает
# ОДИН источник — live_map_button() в status_widget.py (через --live-map-markup);
# диспетчер разметку не дублирует. В групповом чате (id с «-») и без https-панели
# кнопки нет. Художник не ответил — прежний ответ: текст с кнопкой или слово, что
# карта открывается только в личке; кнопка «Живая карта» не теряется.
#
# Работает НАСТОЯЩИЙ tg-dispatcher.sh на подставном Bot API (образец —
# test_hackathon_menu.sh): свой HTTP-сервер на localhost, свои конфиги, свой
# PROJECT_DIR со ссылкой scripts на настоящие скрипты, свой tmux первым в PATH.
# Сервер пишет исходящие в файл «чат<TAB>текст или подпись<TAB>reply_markup<TAB>метод»;
# форма — urlencoded или multipart (картинка). Художник — настоящий, на стендовом
# digest.json; путь к нему диспетчер берёт из DIGEST_PICTURE (дверь случая «художника
# нет»), карточки он пишет подставному писателю (DIGEST_ALERT_TASK).
#
#   bash scripts/test_puls_menu.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8
unset PROJECT_DIR HARNESS_STARTER

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
DISPATCHER="$KOREN/scripts/tg-dispatcher.sh"
[ "${1:-}" = "--диспетчер" ] && DISPATCHER="$2"
[ -r "$DISPATCHER" ] || { echo "ПРОБА: нет диспетчера $DISPATCHER"; exit 1; }

source "$KOREN/scripts/lib/selftest_cases.sh"
source "$KOREN/scripts/lib/stand_sweep.sh"

T=$(mktemp -d /tmp/proba-puls-menu-XXXXXX)
echo $$ > "$T/owner"
S="$T/stand"
PRIVATE=777000
GROUP=-100777000
WAIT_S=25
PID_API=""
PID_DISP=""
PANEL="https://panel.example.test"

pribrat() {
    local n
    [ -n "$PID_DISP" ] && { kill -KILL -- "-$PID_DISP" 2>/dev/null; kill -KILL "$PID_DISP" 2>/dev/null; }
    [ -n "$PID_API" ] && kill "$PID_API" 2>/dev/null
    n=$(sweep_stand "$T/"); [ "$n" = 0 ] || echo "убрано процессов стенда при выходе: $n" >&2
    rm -rf "$T"
}
trap pribrat EXIT
sweep_dead_stands /tmp/proba-puls-menu-

wait_for() {  # $1 = предел в секундах, остальное — условие
    local limit=$1; shift
    local end=$(( $(date +%s) + limit ))
    while [ "$(date +%s)" -lt "$end" ]; do "$@" && return 0; sleep 0.5; done
    "$@"
}
yes_no() { "$@" && echo да || echo нет; }

# ═══ 1. данные меню ═══
echo "— данные меню"
for word in "/puls" "живая карта" "пульс"; do
    case_check "«$word» → /puls" "puls" \
        "$(python3 "$KOREN/scripts/bot-commands.py" --какая "$word" 2>/dev/null | sed -n 1p)"
done

# ═══ 2. стенд ═══
mkdir -p "$T/bin" "$S/log" "$S/project" "$S/panel"
ln -s "$KOREN/scripts" "$S/project/scripts"
: > "$S/updates.jsonl"
printf '000:СТЕНДОВЫЙ' > "$S/token"

cat > "$T/bin/tmux" <<'TEOF'
#!/usr/bin/env bash
case "$1" in
    display-message) case "$*" in *pane_dead*) echo 0 ;; *) echo claude ;; esac ;;
esac
exit 0
TEOF
chmod +x "$T/bin/tmux"

cat > "$T/api.py" <<'PYEOF'
import json
import sys
import time
import urllib.parse
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, HTTPServer

port, updates, acks, ready = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]


def form_fields(content_type, body):
    """Поля формы: urlencoded (текст) или multipart (sendPhoto); байты файла не берутся."""
    if content_type.startswith("multipart/form-data"):
        msg = BytesParser(policy=HTTP).parsebytes(f"Content-Type: {content_type}\r\n\r\n".encode() + body)
        return {part.get_param("name", header="content-disposition"): part.get_payload(decode=True).decode("utf-8")
                for part in msg.iter_parts() if part.get_filename() is None}
    return {k: v[0] for k, v in urllib.parse.parse_qs(body.decode()).items()}


def available(offset):
    with open(updates, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    return [r for r in rows if r["update_id"] >= offset]


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = form_fields(self.headers.get("Content-Type", ""), self.rfile.read(length))
        if self.path.endswith("/getUpdates"):
            rows = available(int(form.get("offset") or "0"))
            if not rows:
                time.sleep(1)
            self.reply({"ok": True, "result": rows})
            return
        method = self.path.rsplit("/", 1)[-1]
        chat = form.get("chat_id", "")
        text = (form.get("text") or form.get("caption") or "").replace("\n", "⏎")
        markup = form.get("reply_markup", "")
        with open(acks, "a", encoding="utf-8") as fh:
            fh.write(f"{chat}\t{text}\t{markup}\t{method}\n")
        self.reply({"ok": True, "result": {"message_id": 1}})

    do_GET = do_POST

    def log_message(self, *_):
        pass


server = HTTPServer(("127.0.0.1", port), Handler)
open(ready, "w").close()
server.serve_forever()
PYEOF

port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
python3 "$T/api.py" "$port" "$S/updates.jsonl" "$S/acks" "$S/api.ready" > "$S/api.out" 2>&1 &
PID_API=$!
wait_for 10 test -e "$S/api.ready" \
    || { echo "ПРОБА: Bot API стенда не поднялся на порту $port"; cat "$S/api.out"; exit 1; }
: > "$S/acks"

write_conf() {  # $1 = чат владельца, $2 = PANEL_URL
    cat > "$S/install.conf" <<CEOF
PROJECT_DIR="$S/project"
PROJECT_NAME="стенд"
LOG_DIR="$S/log"
TG_CHAT_ID="$1"
TG_OWNER_ID="$PRIVATE"
TG_TOKEN_FILE="$S/token"
AGENT_USER="$(id -un)"
PANEL_STATE_DIR="$S/panel"
CEOF
    cat > "$S/harness.conf" <<CEOF
TMUX_SESSION="proba-puls-menu-$$"
SERVICE_LOCKS_SUBDIR="services"
PANE_TMUX_TIMEOUT="3"
PANE_ENTER_DELAY="0.1"
CTX_ROTATE_PCT=75
PANEL_URL="$2"
CEOF
}

# Подставной писатель карточек художника: карточки стенда не идут в карту.
cat > "$T/bin/alert-task" <<WEOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$S/writer.log"
WEOF
chmod +x "$T/bin/alert-task"

# digest.json стенда — свежий (ts сейчас), в формате report-digest.py: старый дал бы
# карточку «данные на ЧЧ:ММ», а это не предмет пробы меню.
write_digest() {
    jq -n --arg ts "$(date -Iseconds)" '{ts: $ts, v: 1, "окно_ч": 24,
        "сделано": [{id: "hr.proba", title: "Проба меню пульса"}], "идёт": [], "ждёт_владельца": [],
        "аварии": [], "здоровье": {"диск_проц": null, "нагрузка": 0.5, "лимит": "нет",
        "ворота": "зелёные", "мёртвых_демонов": 0, "токены_сутки_k": null},
        "канал": {"в_чат": {}, "под_капот": {}, "квитанции": 0, hidden_alarm: {"найдено": 0, "переслано": 0}},
        "битых": 0}' > "$S/panel/digest.json"
}

start_dispatcher() {  # доводы — добавочное окружение диспетчера (имя=значение)
    env PATH="$T/bin:$PATH" HARNESS_PANEL_STATE="$S/panel" PANEL_STATE_DIR="$S/panel" \
    HARNESS_INSTALL_CONF="$S/install.conf" HARNESS_CONF="$S/harness.conf" LOG_DIR="$S/log" \
    PANEL_NO_SUDO=1 TG_API_BASE="http://127.0.0.1:$port" DIGEST_ALERT_TASK="$T/bin/alert-task" "$@" \
        setsid nohup bash "$DISPATCHER" > "$S/dispatcher.out" 2>&1 < /dev/null &
    PID_DISP=$!
    disown "$PID_DISP"
}
stop_dispatcher() {
    kill -KILL -- "-$PID_DISP" 2>/dev/null; kill -KILL "$PID_DISP" 2>/dev/null
    PID_DISP=""
}

NEXT_ID=101
send() {  # $1 = чат, $2 = текст
    ACKS_BEFORE=$(wc -l < "$S/acks")
    jq -cn --argjson id "$NEXT_ID" --argjson chat "$1" --arg text "$2" \
        '{update_id:$id, message:{message_id:$id, date:0, chat:{id:$chat}, from:{id:777000}, text:$text}}' \
        >> "$S/updates.jsonl"
    NEXT_ID=$((NEXT_ID + 1))
}
# Исходящие в чат $1 после последнего send, без общего «принял: …».
answers() { tail -n "+$((ACKS_BEFORE + 1))" "$S/acks" | awk -F'\t' -v c="$1" '$1==c && $2 !~ /^принял/'; }
answer_has() {  # $1 = чат, $2 = регулярка по строке «чат<TAB>текст<TAB>разметка»
    local got; got=$(answers "$1"); grep -Eq "$2" <<< "$got"
}
journal_has() { grep -Eqs "$1" "$S/log/tg-dispatcher.log"; }
show_stand() {
    echo "    --- журнал канала (хвост) ---"; tail -6 "$S/log/tg-dispatcher.log" 2>/dev/null | cut -c1-160 | sed 's/^/    /'
    echo "    --- исходящие (хвост) ---"; tail -4 "$S/acks" 2>/dev/null | cut -c1-200 | sed 's/^/    /'
}

# Ответы в чат $1 после последнего send, по методу $2 (sendPhoto / sendMessage).
answers_by() { answers "$1" | awk -F'\t' -v m="$2" '$4==m'; }
# Ответ — сообщение или картинка; реакция на слово владельца (setMessageReaction) — не ответ.
answer_count() { answers "$1" | awk -F'\t' '$4=="sendPhoto" || $4=="sendMessage"' | wc -l | tr -d ' '; }
photo_has() {  # $1 = чат, $2 = регулярка по строке картинки
    local got; got=$(answers_by "$1" sendPhoto); [ -n "$got" ] && grep -Eq "$2" <<< "$got"
}
photo_without_button() {  # картинка пришла, и ни в одной строке картинки нет web_app
    local got; got=$(answers_by "$1" sendPhoto); [ -n "$got" ] && ! grep -q 'web_app' <<< "$got"
}
# Ответ на /puls уходит в фоне: «одна картинка и ничего больше» судится после паузы.
settle() { sleep 3; }
NO_ARTIST="$T/net-hudozhnika.py"
write_digest

# ═══ 3. личка + https-панель: картинка с кнопкой web_app ═══
echo "— /puls в личке, панель на https"
write_conf "$PRIVATE" "$PANEL"
start_dispatcher
case_check "условие создано: диспетчер стартовал" да \
    "$(yes_no wait_for "$WAIT_S" journal_has 'старт: слушаю чат')"
F0=$CASES_FAILED
send "$PRIVATE" "/puls"
case_check "п.1: ответ — картинка (sendPhoto)" да \
    "$(yes_no wait_for "$WAIT_S" photo_has "$PRIVATE" '.')"
case_check "п.1: под картинкой web_app на <панель>/puls" да \
    "$(yes_no photo_has "$PRIVATE" 'web_app.*panel\.example\.test/puls')"
case_check "п.1: кнопка названа «Живая карта»" да "$(yes_no photo_has "$PRIVATE" 'Живая карта')"
settle
case_check "п.1: ответ один, и это картинка — прежнего текста следом нет" "1 1" \
    "$(answer_count "$PRIVATE") $(answers_by "$PRIVATE" sendPhoto | wc -l | tr -d ' ')"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 4. личка без https-панели ═══
echo "— /puls в личке, панель не на https"
F0=$CASES_FAILED
write_conf "$PRIVATE" ""
send "$PRIVATE" "/puls"
case_check "картинка пришла, кнопки под ней нет (панель не на https)" да \
    "$(yes_no wait_for "$WAIT_S" photo_without_button "$PRIVATE")"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 5. художника нет — прежний ответ с кнопкой ═══
echo "— /puls в личке, художник недоступен (DIGEST_PICTURE на несуществующий файл)"
F0=$CASES_FAILED
stop_dispatcher
write_conf "$PRIVATE" "$PANEL"
start_dispatcher DIGEST_PICTURE="$NO_ARTIST"
case_check "условие создано: диспетчер перезапущен с DIGEST_PICTURE=$NO_ARTIST" да \
    "$(yes_no wait_for "$WAIT_S" journal_has 'старт: слушаю чат')"
send "$PRIVATE" "/puls"
case_check "п.3: прежний ответ текстом несёт web_app на <панель>/puls" да \
    "$(yes_no wait_for "$WAIT_S" answer_has "$PRIVATE" 'web_app.*panel\.example\.test/puls.*sendMessage$')"
case_check "п.3: кнопка «Живая карта» не потерялась" да "$(yes_no answer_has "$PRIVATE" 'Живая карта')"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 6. групповой чат ═══
echo "— /puls в групповом чате, панель на https"
F0=$CASES_FAILED
stop_dispatcher
write_conf "$GROUP" "$PANEL"
start_dispatcher
case_check "условие создано: диспетчер перезапущен на групповом чате" да \
    "$(yes_no wait_for "$WAIT_S" journal_has 'старт: слушаю чат.*-100777000')"
send "$GROUP" "/puls"
case_check "п.2: картинка пришла, кнопки под ней нет (web_app — только в личке)" да \
    "$(yes_no wait_for "$WAIT_S" photo_without_button "$GROUP")"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 7. групповой чат, художника нет — прежнее слово ═══
echo "— /puls в групповом чате, художник недоступен"
F0=$CASES_FAILED
stop_dispatcher
start_dispatcher DIGEST_PICTURE="$NO_ARTIST"
case_check "условие создано: диспетчер перезапущен на групповом чате без художника" да \
    "$(yes_no wait_for "$WAIT_S" journal_has 'старт: слушаю чат.*-100777000')"
send "$GROUP" "/puls"
case_check "прежний ответ текстом: карта открывается только в личке" да \
    "$(yes_no wait_for "$WAIT_S" answer_has "$GROUP" 'только в личке')"
case_check "кнопки в ответе нет" нет "$(yes_no answer_has "$GROUP" 'web_app')"
[ "$CASES_FAILED" != "$F0" ] && show_stand

[ "$CASES_FAILED" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: $CASES_PATHS путей"; exit 0; }
echo "ПРОБА КРАСНАЯ: $CASES_FAILED из $CASES_PATHS"; exit 1
