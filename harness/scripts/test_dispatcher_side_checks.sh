#!/usr/bin/env bash
#
# test_dispatcher_side_checks.sh — проба: побочные проверки круга tg-dispatcher.sh
# (приём комментариев панели, неотправленные запросы согласия) идут по таймеру
# DISPATCH_SIDE_EVERY_S, а не на каждом обороте getUpdates.
#
# Улика 14.12: служба ела 2,54 ядра. Оборот круга звал comments-intake.py и
# consent_buttons.py unsent — ~4 с процессора на оборот; при коротком опросе
# (голос в работе — timeout=2) обороты шли подряд, и канал крутил ядро вхолостую.
#
# Работает НАСТОЯЩИЙ tg-dispatcher.sh. Подставлено и названо:
#   • Bot API — свой HTTP-сервер на localhost: getUpdates отвечает пусто за 0,2 с,
#     мимо timeout (так выглядит частый оборот); каждый вызов — строка в turns;
#   • python3 — обёртка первой в PATH: пишет доводы в py-calls и зовёт настоящий;
#   • tmux — свой файл первым в PATH.
# Судится: за окно оборотов много, побочных проверок — одна (первый оборот);
# квитанция (реакция «принял») на сообщение владельца приходит за секунды.
#
#   bash scripts/test_dispatcher_side_checks.sh [--диспетчер <путь>]
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
DISPATCHER="$ROOT/scripts/tg-dispatcher.sh"
[ "${1:-}" = "--диспетчер" ] && DISPATCHER="$2"
[ -r "$DISPATCHER" ] || { echo "ПРОБА: нет диспетчера $DISPATCHER"; exit 1; }

source "$ROOT/scripts/lib/selftest_cases.sh"
source "$ROOT/scripts/lib/stand_sweep.sh"

T=$(mktemp -d /tmp/proba-dispetcher-pobochnye-XXXXXX)
echo $$ > "$T/owner"
STAMP="proba-dispetcher-pobochnye-$$"
WINDOW_S=12
ACK_LIMIT_S=15
PIDS_API=()
DISP_PID=""

cleanup() {
    local p n
    [ -n "$DISP_PID" ] && { kill -KILL -- "-$DISP_PID" 2>/dev/null; kill -KILL "$DISP_PID" 2>/dev/null; }
    for p in "${PIDS_API[@]}"; do kill "$p" 2>/dev/null; done
    n=$(sweep_stand "$T/"); [ "$n" = 0 ] || echo "убрано процессов стенда при выходе: $n" >&2
    rm -rf "$T"
}
trap cleanup EXIT
sweep_dead_stands /tmp/proba-dispetcher-pobochnye-

REAL_PY=$(command -v python3)
mkdir -p "$T/bin"
cat > "$T/bin/tmux" <<'EOF'
#!/usr/bin/env bash
case "$1" in
    display-message) case "$*" in *pane_dead*) echo 0 ;; *) echo claude ;; esac ;;
esac
exit 0
EOF
cat > "$T/bin/python3" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "\${PROBA_DIR:?}/py-calls"
exec "$REAL_PY" "\$@"
EOF
chmod +x "$T/bin/tmux" "$T/bin/python3"

cat > "$T/api.py" <<'PYEOF'
import json, sys, time, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

port, updates, acks, turns, ready = int(sys.argv[1]), *sys.argv[2:6]


def pending(offset):
    try:
        rows = [json.loads(s) for s in open(updates, encoding="utf-8") if s.strip()]
    except FileNotFoundError:
        rows = []
    return [u for u in rows if u["update_id"] >= offset]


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
        form = urllib.parse.parse_qs(self.rfile.read(length).decode())
        if self.path.endswith("/getUpdates"):
            with open(turns, "a", encoding="utf-8") as fh:
                fh.write(f"{time.time():.2f}\n")
            found = pending(int((form.get("offset") or ["0"])[0]))
            if not found:
                time.sleep(0.2)
            self.reply({"ok": True, "result": found})
            return
        # Квитанция — реакция на сообщение (текстом — только если реакция не встала).
        method = self.path.rsplit("/", 1)[-1]
        with open(acks, "a", encoding="utf-8") as fh:
            fh.write(f"{time.time():.2f} {method} " + (form.get("message_id") or form.get("text") or [""])[0].replace("\n", " ") + "\n")
        self.reply({"ok": True, "result": {"message_id": 1}})

    do_GET = do_POST

    def log_message(self, *_):
        pass


server = HTTPServer(("127.0.0.1", port), Handler)
open(ready, "w").close()
server.serve_forever()
PYEOF

wait_for() {  # $1 = предел в секундах, остальное — условие
    local limit=$1; shift
    local end=$(( $(date +%s) + limit ))
    while [ "$(date +%s)" -lt "$end" ]; do
        "$@" && return 0
        sleep 0.2
    done
    "$@"
}
count() { local n; n=$(grep -c "$@" 2>/dev/null); echo "${n:-0}"; }

S="$T/stand"
mkdir -p "$S/log" "$S/project" "$S/panel"
printf 'lines: []\n' > "$S/project/dev-map.yaml"
printf '000:СТЕНДОВЫЙ' > "$S/token"   # не-секрет: подставной Bot API стенда
: > "$S/updates.jsonl"; : > "$S/turns"; : > "$S/py-calls"; : > "$S/acks"
PORT=$("$REAL_PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
PROBA_STAND="$T/" "$REAL_PY" "$T/api.py" "$PORT" "$S/updates.jsonl" "$S/acks" "$S/turns" "$S/api.ready" > "$S/api.out" 2>&1 &
PIDS_API+=($!)
wait_for 10 test -e "$S/api.ready" || { echo "ПРОБА: Bot API стенда не поднялся"; cat "$S/api.out"; exit 1; }
cat > "$S/install.conf" <<EOF
PROJECT_DIR="$S/project"
PROJECT_NAME="стенд"
LOG_DIR="$S/log"
TG_CHAT_ID="777000"
TG_TOKEN_FILE="$S/token"
AGENT_USER="$(id -un)"
PANEL_STATE_DIR="$S/panel"
EOF
cat > "$S/harness.conf" <<EOF
TMUX_SESSION="$STAMP"
SERVICE_LOCKS_SUBDIR="services"
PANE_TMUX_TIMEOUT="3"
PANE_ENTER_DELAY="0.1"
DISPATCH_SIDE_EVERY_S="60"
EOF
PROBA_DIR="$S" PATH="$T/bin:$PATH" HARNESS_PANEL_STATE="$S/panel" \
    HARNESS_INSTALL_CONF="$S/install.conf" HARNESS_CONF="$S/harness.conf" \
    TG_API_BASE="http://127.0.0.1:$PORT" \
    setsid nohup bash "$DISPATCHER" > "$S/dispatcher.out" 2>&1 < /dev/null &
DISP_PID=$!
disown "$DISP_PID"

turns_at_least() { [ "$(count . "$S/turns")" -ge "$1" ]; }
wait_for 60 turns_at_least 1 >/dev/null || { echo "ПРОБА: диспетчер стенда не дошёл до getUpdates"; tail -5 "$S/dispatcher.out"; exit 1; }
sleep "$WINDOW_S"

TURNS=$(count . "$S/turns")
INTAKE=$(count 'comments-intake.py' "$S/py-calls")
UNSENT=$(count 'consent_buttons.py unsent' "$S/py-calls")
PY_ALL=$(count . "$S/py-calls")
echo "    замер стенда за ${WINDOW_S} с: оборотов $TURNS, вызовов python $PY_ALL (приём комментариев $INTAKE, запросы согласия $UNSENT)"
case_check "г) оборот не ждёт побочных проверок: ≥ 6 оборотов за окно" да "$([ "$TURNS" -ge 6 ] && echo да || echo нет)"
case_check "а) приём комментариев панели — один раз за окно, не на обороте" 1 "$INTAKE"
case_check "б) запросы согласия — один раз за окно, не на обороте" 1 "$UNSENT"

# Квитанция «принял» — обещание владельцу: таймер побочных проверок её не держит.
SENT=$(date +%s.%N)
jq -cn '{update_id:901, message:{message_id:901, date:0, chat:{id:777000}, text:"проба квитанции"}}' >> "$S/updates.jsonl"
acked() { grep -q ' setMessageReaction 901$' "$S/acks"; }
wait_for "$ACK_LIMIT_S" acked >/dev/null
ACK_AT=$(grep -m1 ' setMessageReaction 901$' "$S/acks" | cut -d' ' -f1)
case_check "в) квитанция «принял» пришла за ≤ ${ACK_LIMIT_S} с" да \
    "$([ -n "$ACK_AT" ] && awk -v a="$ACK_AT" -v s="$SENT" -v l="$ACK_LIMIT_S" 'BEGIN{exit !(a-s<=l)}' && echo да || echo нет)"

if [ "$CASES_FAILED" != 0 ]; then
    echo "    --- журнал канала (хвост) ---"
    tail -8 "$S/log/tg-dispatcher.log" 2>/dev/null | cut -c1-200 | sed 's/^/    /'
    echo "    --- вывод диспетчера (хвост) ---"
    tail -4 "$S/dispatcher.out" 2>/dev/null | cut -c1-200 | sed 's/^/    /'
fi
[ "$CASES_FAILED" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: $CASES_PATHS путей, первым — побочные проверки по таймеру"; exit 0; }
echo "ПРОБА КРАСНАЯ: $CASES_FAILED из $CASES_PATHS"; exit 1
