#!/usr/bin/env bash
#
# test_dispatcher_harness_off.sh — проба: диспетчер бота при выключенном харнесе.
#
# Слово владельца 07.11.2026: выключатель «полностью останавливает вообще все
# процессы целиком и отключает сессию … Единственное что должно оставаться после
# выключения это в меню пункт включение». Остаётся один приёмник — диспетчер:
# он слышит «включить», а всё прочее кладёт во входящие, никого не будя.
#
# Работает НАСТОЯЩИЙ tg-dispatcher.sh со своим циклом. Подставлено и названо:
#   • Bot API — свой HTTP-сервер на localhost (TG_API_BASE), обновления берёт из
#     файла стенда; каждый getUpdates пишет, лежала ли метка конца повтора;
#   • выключатель — заглушка через HARNESS_SWITCH_PY: пишет свои доводы в журнал
#     стенда и ставит/снимает файл состояния в HARNESS_SWITCH_STATE_DIR;
#   • паспорт и пороги — свои файлы (HARNESS_INSTALL_CONF, HARNESS_CONF);
#   • tmux — свой файл первым в PATH, пишет каждый вызов в журнал стенда;
#   • модель разбора в карту — свой файл (HARNESS_SPROSIT_MODEL).
#
#   bash scripts/test_dispatcher_harness_off.sh [--диспетчер <путь>]
# Код возврата: 0 — зелёная, 1 — красная.
#
# Имена переменных ЛАТИНИЦЕЙ (память: cyrillic-in-bash-names).
set -uo pipefail
export LC_ALL=C.UTF-8

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
DISPATCHER="$ROOT/scripts/tg-dispatcher.sh"
[ "${1:-}" = "--диспетчер" ] && DISPATCHER="$2"
[ -r "$DISPATCHER" ] || { echo "ПРОБА: нет диспетчера $DISPATCHER"; exit 1; }

source "$ROOT/scripts/lib/selftest_cases.sh"
source "$ROOT/scripts/lib/stand_sweep.sh"

T=$(mktemp -d /tmp/proba-harnes-vykl-XXXXXX)
echo $$ > "$T/owner"
STAMP="proba-harnes-vykl-$$"
WAIT_S=30
OFF_LINE="Харнес выключен. Сообщение сохранено. Включить — кнопкой в меню."
PIDS_API=()
PIDS_DISP=()
LAST_PID=""

stop_stand() {  # $1 = PID диспетчера: он лидер своей группы (setsid)
    kill -KILL -- "-$1" 2>/dev/null; kill -KILL "$1" 2>/dev/null
    return 0
}

cleanup() {
    local p n
    for p in "${PIDS_DISP[@]}"; do stop_stand "$p"; done
    for p in "${PIDS_API[@]}"; do kill "$p" 2>/dev/null; done
    n=$(sweep_stand "$T/"); [ "$n" = 0 ] || echo "убрано процессов стенда при выходе: $n" >&2
    rm -rf "$T"
}
trap cleanup EXIT
sweep_dead_stands /tmp/proba-harnes-vykl-

mkdir -p "$T/bin"
cat > "$T/bin/tmux" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${PROBA_DIR:?}/tmux-calls"
case "$1" in
    display-message) case "$*" in *pane_dead*) echo 0 ;; *) echo claude ;; esac ;;
esac
exit 0
EOF
chmod +x "$T/bin/tmux"

cat > "$T/model.py" <<'PYEOF'
import json, os, sys
question = open(sys.argv[sys.argv.index("--вопрос-файл") + 1], encoding="utf-8").read()
words = question.split("СООБЩЕНИЕ ВЛАДЕЛЬЦА:\n", 1)[-1].replace("\n", " ")
with open(os.environ["PROBA_DIR"] + "/model-calls", "a", encoding="utf-8") as fh:
    fh.write(words + "\n")
print(json.dumps({"задачи": [], "указания": [], "вопросы": [], "ответы": []}))
PYEOF

# Заглушка выключателя: доводы — строкой в switch-calls; «--выключить» кладёт файл
# состояния, «--включить» снимает. Повтор при старте идёт 2 с и в конце кладёт
# метку: getUpdates до метки значит, что диспетчер слушал канал, пока выключатель
# гасил процессы, — и его дети попали бы под kill.
cat > "$T/switch.py" <<'PYEOF'
import json, os, sys, time
stand = os.environ["PROBA_DIR"]
state = os.path.join(os.environ["HARNESS_SWITCH_STATE_DIR"], "harness-off.json")
with open(stand + "/switch-calls", "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\n")
# Отказ до любого действия (код 6 — чужая сессия, 5 — идёт снос): файл
# switch-refuse стенда несёт код и строку; состояние не меняется.
refuse = stand + "/switch-refuse"
if os.path.exists(refuse):
    code, line = open(refuse, encoding="utf-8").read().split(" ", 1)
    print(line.strip())
    sys.exit(int(code))
if "--выключить" in sys.argv:
    if "--повтор" in sys.argv:
        time.sleep(2)
        open(stand + "/repeat-done", "w").close()
    if not os.path.exists(state):
        with open(state, "w", encoding="utf-8") as fh:
            json.dump({"состояние": "выключен", "кто": "владелец", "ts": int(time.time())}, fh)
    print("харнес выключен: юнитов 3, процессов 1")
elif "--включить" in sys.argv:
    if os.path.exists(state):
        os.remove(state)
    print("харнес включён")
PYEOF

cat > "$T/api.py" <<'PYEOF'
import json, os, sys, time, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

port, stand = int(sys.argv[1]), sys.argv[2]
updates, acks = stand + "/updates.jsonl", stand + "/acks"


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
            with open(stand + "/polls", "a", encoding="utf-8") as fh:
                fh.write(("после-повтора" if os.path.exists(stand + "/repeat-done") else "до-повтора") + "\n")
            found = pending(int((form.get("offset") or ["0"])[0]))
            if not found:
                time.sleep(0.5)
            self.reply({"ok": True, "result": found})
            return
        if self.path.endswith("/sendMessage"):
            with open(acks, "a", encoding="utf-8") as fh:
                fh.write((form.get("text") or [""])[0].replace("\n", " ") + "\n")
        self.reply({"ok": True, "result": {"message_id": 1}})

    do_GET = do_POST

    def log_message(self, *_):
        pass


server = HTTPServer(("127.0.0.1", port), Handler)
open(stand + "/api.ready", "w").close()
server.serve_forever()
PYEOF

# shellcheck disable=SC1091
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"
# shellcheck disable=SC2034
WAIT_FOR_STEP=0.5

say_owner() {  # $1 = стенд, $2 = update_id, $3 = текст
    jq -cn --argjson id "$2" --arg t "$3" \
        '{update_id:$id, message:{message_id:$id, date:0, chat:{id:777000}, text:$t}}' >> "$1/updates.jsonl"
}
count() { local n; n=$(grep -c "$@" 2>/dev/null); echo "${n:-0}"; }
inbox_count() { grep -ls "$2" "$1"/log/inbox/*.txt 2>/dev/null | wc -l; }
journal_count() { count "$2" "$1/log/inbox.jsonl"; }
offset_is() { [ "$(cat "$1/log/tg_offset" 2>/dev/null)" = "$2" ]; }
not_receipts() { grep -vc '^принял:' "$1/acks" 2>/dev/null || true; }
state_file() { echo "$1/panel/harness-off.json"; }

start_stand() {  # $1 = имя
    local S="$T/$1" port
    mkdir -p "$S/log" "$S/project/scripts" "$S/panel"
    printf 'lines: []\n' > "$S/project/dev-map.yaml"
    printf '000:СТЕНДОВЫЙ' > "$S/token"   # не-секрет: подставной Bot API стенда
    touch "$S/updates.jsonl"
    port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
    PROBA_STAND="$T/" python3 "$T/api.py" "$port" "$S" > "$S/api.out" 2>&1 &
    PIDS_API+=($!)
    wait_for 10 test -e "$S/api.ready" \
        || { echo "ПРОБА: Bot API стенда $1 не поднялся на порту $port"; cat "$S/api.out"; exit 1; }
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
TMUX_SESSION="$STAMP-$1"
SERVICE_LOCKS_SUBDIR="services"
PANE_TMUX_TIMEOUT="3"
PANE_ENTER_DELAY="0.1"
EOF
    PROBA_DIR="$S" PATH="$T/bin:$PATH" HARNESS_PANEL_STATE="$S/panel" \
    HARNESS_INSTALL_CONF="$S/install.conf" HARNESS_CONF="$S/harness.conf" \
    HARNESS_SWITCH_PY="$T/switch.py" HARNESS_SWITCH_STATE_DIR="$S/panel" \
    HARNESS_SPROSIT_MODEL="$T/model.py" TG_API_BASE="http://127.0.0.1:$port" \
        setsid nohup bash "$DISPATCHER" > "$S/dispatcher.out" 2>&1 < /dev/null &
    LAST_PID=$!
    disown "$LAST_PID"
    PIDS_DISP+=("$LAST_PID")
}

show_stand() {
    echo "    --- ответы владельцу ---"
    sed 's/^/    /' "$T/$1/acks" 2>/dev/null | cut -c1-160
    echo "    --- вызовы выключателя ---"
    sed 's/^/    /' "$T/$1/switch-calls" 2>/dev/null
    echo "    --- журнал канала (хвост) ---"
    tail -8 "$T/$1/log/tg-dispatcher.log" 2>/dev/null | cut -c1-160 | sed 's/^/    /'
    echo "    --- вывод диспетчера (хвост) ---"
    tail -4 "$T/$1/dispatcher.out" 2>/dev/null | cut -c1-160 | sed 's/^/    /'
    echo "    --- вызовы tmux (хвост) ---"
    tail -4 "$T/$1/tmux-calls" 2>/dev/null | cut -c1-120 | sed 's/^/    /'
}

# ═══ 1. «выключи харнес» — выключатель от имени владельца ═══════════════════
echo "— включённый харнес, владелец пишет «выключи харнес»"
start_stand main; S="$T/main"
say_owner "$S" 101 "выключи харнес"
wait_for "$WAIT_S" offset_is "$S" 102 >/dev/null
case_check "а) выключатель позван с --выключить --кто владелец" 1 \
    "$(count -xF -- '--выключить --кто владелец' "$S/switch-calls")"
case_check "а) файл состояния лёг" да "$(yes_no test -e "$(state_file "$S")")"
case_check "а) ответ про один пункт меню" 1 \
    "$(count -xF 'Харнес выключен. В меню остался один пункт — «Включить харнес».' "$S/acks")"

# ═══ 2. выключен: сообщения ложатся во входящие, никого не будят ════════════
echo "— выключен: три сообщения подряд, одно из них «статус»"
: > "$S/tmux-calls"
say_owner "$S" 102 "почини выгрузку, заметка-1"
say_owner "$S" 103 "статус"
say_owner "$S" 104 "добавь кнопку, заметка-2"
wait_for "$WAIT_S" offset_is "$S" 105 >/dev/null
sleep 3   # лишний ответ, толчок или разбор фоном успел бы прийти
case_check "б) оба текста во входящих" "1 1" "$(inbox_count "$S" заметка-1) $(inbox_count "$S" заметка-2)"
case_check "б) оба текста в истории inbox.jsonl" "1 1" \
    "$(journal_count "$S" заметка-1) $(journal_count "$S" заметка-2)"
case_check "в) в сессию ничего не передано (send-keys не звался)" 0 "$(count '^send-keys' "$S/tmux-calls")"
case_check "в) ни одно сообщение не разобрано в карту" 0 "$(count . "$S/model-calls")"
case_check "г) на пачку из трёх — одна строка выключенного" 1 "$(count -xF "$OFF_LINE" "$S/acks")"
case_check "г) «статус» не исполнен: сверх «принял» — только строка выключенного и ответ на выключение" 2 \
    "$(not_receipts "$S")"
case_check "г) выключатель больше не звался" 1 "$(count . "$S/switch-calls")"

# ═══ 3. повторное «выключи» ═════════════════════════════════════════════════
echo "— выключен: владелец снова пишет «выключи харнес»"
say_owner "$S" 105 "выключи харнес"
wait_for "$WAIT_S" offset_is "$S" 106 >/dev/null
case_check "д) ответ «уже выключен»" 1 \
    "$(count -xF 'Харнес уже выключен. Включить — кнопкой в меню.' "$S/acks")"
case_check "д) выключатель второй раз не позван" 1 "$(count . "$S/switch-calls")"

# ═══ 4. «включи харнес» ═════════════════════════════════════════════════════
echo "— выключен: владелец пишет «включи харнес»"
say_owner "$S" 106 "включи харнес"
kicked() { grep -qs '^send-keys .*Харнес включён. Во входящих' "$1/tmux-calls"; }
case_check "е) смена получила пинок о накопленном" да "$(yes_no wait_for "$WAIT_S" kicked "$S")"
case_check "е) выключатель позван с --включить --кто владелец" 1 \
    "$(count -xF -- '--включить --кто владелец' "$S/switch-calls")"
case_check "е) файла состояния нет" нет "$(yes_no test -e "$(state_file "$S")")"
case_check "е) ответ «включён»" 1 \
    "$(count -xF 'Харнес включён: всё поднято, сессия запущена, меню вернулось целиком.' "$S/acks")"
[ "$CASES_FAILED" != 0 ] && show_stand main
stop_stand "$LAST_PID"

# ═══ 5. старт с лежащим файлом (перезагрузка при выключенном) ═══════════════
echo "— диспетчер стартует, а файл выключения уже лежит"
F0=$CASES_FAILED
S="$T/boot"
mkdir -p "$S/panel"
printf '{"состояние": "выключен", "кто": "владелец", "ts": 1}' > "$(state_file "$S")"
case_check "условие создано: файл выключения лежит" да "$(yes_no test -e "$(state_file "$S")")"
start_stand boot
polled() { [ -s "$1/polls" ]; }
wait_for "$WAIT_S" polled "$S" >/dev/null
case_check "ж) при старте позван --выключить --повтор" 1 \
    "$(count -xF -- '--выключить --повтор --кто смена' "$S/switch-calls")"
case_check "ж) канал слушается только после конца повтора" после-повтора "$(head -n1 "$S/polls" 2>/dev/null)"
[ "$CASES_FAILED" != "$F0" ] && show_stand boot
stop_stand "$LAST_PID"

# ═══ 6. старт без файла — повтора нет ═══════════════════════════════════════
echo "— диспетчер стартует при включённом харнесе"
F0=$CASES_FAILED
start_stand free; S="$T/free"
wait_for "$WAIT_S" polled "$S" >/dev/null
case_check "з) включённый при старте — выключатель не звался" 0 "$(count . "$S/switch-calls")"
[ "$CASES_FAILED" != "$F0" ] && show_stand free
stop_stand "$LAST_PID"

# ═══ 7. выключатель отказал до действий (коды 6 и 5) ════════════════════════
# Коды 6 и 5 значат «ничего не тронуто»: ответ «выключен не целиком» солгал бы
# владельцу, что харнес встал, а смена и сессия живы.
echo "— выключатель отказывает: чужая сессия tmux (6), идёт снос (5)"
F0=$CASES_FAILED
start_stand refuse; S="$T/refuse"
wait_for "$WAIT_S" polled "$S" >/dev/null
printf '6 на сервере tmux есть сессия вне корня харнеса: sosed — ничего не тронуто\n' > "$S/switch-refuse"
say_owner "$S" 201 "выключи харнес"
wait_for "$WAIT_S" offset_is "$S" 202 >/dev/null
case_check "и) код 6 — ответ «не выключен» с именем сессии" 1 \
    "$(count -F 'Харнес не выключен, ничего не тронуто (код 6): на сервере tmux есть сессия вне корня харнеса: sosed' "$S/acks")"
case_check "и) код 6 — нет слов «выключен не целиком»" 0 "$(count -F 'выключен не целиком' "$S/acks")"
printf '{"состояние": "выключен", "кто": "владелец", "ts": 1}' > "$(state_file "$S")"
printf '5 идёт снос (/var/lib/harness-purge/x) — включать нечего, ничего не тронуто\n' > "$S/switch-refuse"
: > "$S/tmux-calls"
say_owner "$S" 202 "включи харнес"
wait_for "$WAIT_S" offset_is "$S" 203 >/dev/null
case_check "к) код 5 — ответ «не включён» со словами «идёт снос»" 1 \
    "$(count -F 'Харнес не включён, ничего не тронуто (код 5): идёт снос' "$S/acks")"
case_check "к) код 5 — нет слов «включён не целиком»" 0 "$(count -F 'включён не целиком' "$S/acks")"
case_check "к) код 5 — смене пинка нет" 0 "$(count '^send-keys' "$S/tmux-calls")"
[ "$CASES_FAILED" != "$F0" ] && show_stand refuse
stop_stand "$LAST_PID"

# ═══ 8. «модель <имя>»: владельцу — исход, а не обещание ════════════════════
# Диспетчер — из копии дерева с подставным model.sh: код каждого вызова берётся из model-codes
# (последний повторяется), сам вызов пишется в model-switch-calls.
echo "— владелец пишет «модель …»: сменилась, отказ и повтор, отказ до конца"
F0=$CASES_FAILED
mkdir -p "$T/tree/harness"; cp -r "$ROOT/scripts" "$T/tree/scripts"; ln -s "$ROOT/harness/config" "$T/tree/harness/config"
cat > "$T/tree/scripts/model.sh" <<'EOF'
#!/usr/bin/env bash
echo "$1" >> "$PROBA_DIR/model-switch-calls"
n=$(grep -c . "$PROBA_DIR/model-switch-calls"); code=$(sed -n "${n}p" "$PROBA_DIR/model-codes")
exit "${code:-$(tail -1 "$PROBA_DIR/model-codes")}"
EOF
chmod +x "$T/tree/scripts/model.sh"
export MODEL_RETRY_PAUSE_SEC=1
DISPATCHER="$T/tree/scripts/tg-dispatcher.sh" start_stand model; S="$T/model"
wait_for 120 polled "$S" >/dev/null
unset MODEL_RETRY_PAUSE_SEC
about_model() { grep -i 'модель' "$S/acks" 2>/dev/null | grep -v '^принял:'; }
answered() { [ -n "$(about_model)" ]; }
ask_model() {  # update_id, имя модели, коды вызовов подряд
    : > "$S/acks"; : > "$S/model-switch-calls"; printf '%s\n' "${@:3}" > "$S/model-codes"
    say_owner "$S" "$1" "модель $2"
    wait_for 120 answered >/dev/null   # под нагрузкой круг диспетчера идёт десятки секунд
    sleep 2   # второе сообщение или лишний повтор успели бы прийти
}
ask_model 301 opus 0
case_check "л) сменилась — одно сообщение, об исходе" "Модель сменена на «opus». Ответит она уже со следующего хода." "$(about_model)"
ask_model 302 opus 3 0
case_check "л) отказ, повтор удался — одно сообщение об успехе" "2 Модель сменена на «opus». Ответит она уже со следующего хода." \
    "$(count . "$S/model-switch-calls") $(about_model)"
ask_model 303 claude-haiku-4-5-20251001 3
case_check "л) отказ до конца — вызов и три повтора" 4 "$(count . "$S/model-switch-calls")"
case_check "л) отказ до конца — одно сообщение: не переключил, почему, что дальше" 1 \
    "$(about_model | grep -c '^Модель не переключил.*открыт вопрос.*Повтори')"
case_check "л) отказ до конца — не длиннее 200 знаков" да "$(line=$(about_model); [ "${#line}" -le 200 ] && echo да || echo нет)"
ask_model 304 opus 1
case_check "л) иной сбой — без повторов и без слов об успехе" "1 0" \
    "$(count . "$S/model-switch-calls") $(about_model | grep -c 'сменена')"
[ "$CASES_FAILED" != "$F0" ] && show_stand model
stop_stand "$LAST_PID"

[ "$CASES_FAILED" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: $CASES_PATHS путей, первым — «выключи харнес» владельцем"; exit 0; }
echo "ПРОБА КРАСНАЯ: $CASES_FAILED из $CASES_PATHS"; exit 1
