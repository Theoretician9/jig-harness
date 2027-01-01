#!/usr/bin/env bash
#
# probe-login-without-failure.sh — живая проба: каждое входящее доезжает до панели сразу.
#
# Правило проекта: проба обязана звать механизм ТАК ЖЕ, как боевой путь. Поэтому
# здесь работает НАСТОЯЩИЙ tg-dispatcher.sh — со своим циклом getUpdates, своей
# укладкой в очередь и своим пинком в tmux. Подставлено ровно три вещи, и все
# три названы:
#   • Bot API — свой HTTP-сервер на localhost (TG_API_BASE), он отдаёт два
#     заготовленных сообщения владельца: срочное и несрочное;
#   • паспорт установки и пороги — свои файлы (HARNESS_INSTALL_CONF, HARNESS_CONF):
#     свой LOG_DIR, свой PROJECT_DIR, своя tmux-сессия. Боевых каталогов проба
#     не касается;
#   • вход к модели — свой скрипт (HARNESS_SPROSIT_MODEL): разбор смысла тут не
#     проверяется, проверяется, что карточку заводит КОД и она ложится в карту.
#
# Что доказывается (больной случай первым):
#   1. БОЛЬНОЙ СЛУЧАЙ: несрочное сообщение тоже пинает панель — перехвата нет
#      (владелец 27.10.2026 велел доставлять каждое сразу);
#   2. срочное пинает её в тот же миг, как раньше;
#   3. оба сообщения легли в очередь канала файлами — ничего не потеряно;
#   4. карточка из несрочного заведена КОДОМ, со ссылкой на сообщение;
#   5. свод рубежа показывает накопленное одним сортированным списком.
#
#   bash scripts/probe-login-without-failure.sh [--диспетчер <путь>]
# Код возврата: 0 — зелёная, 1 — красная.
#
# Имена переменных ЛАТИНИЦЕЙ: кириллические bash не берёт и печатает в ошибку
# само значение (память: cyrillic-in-bash-names).
set -uo pipefail
export LC_ALL=C.UTF-8

# shellcheck source=lib/roots.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/roots.sh"
KOREN="$(project_root "$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)")"
DISPATCHER="$KOREN/scripts/tg-dispatcher.sh"
[ "${1:-}" = "--диспетчер" ] && DISPATCHER="$2"

T=$(mktemp -d /tmp/proba-vhod-XXXXXX)
# Свой сервер tmux на прогон: сессия пробы на боевом сервере висела бы рядом с
# сессией agent. TMUX снят (иначе клиент пошёл бы по сокету из неё), сокет — в
# каталоге пробы и уходит вместе с ним; пинок диспетчера идёт туда же.
unset TMUX TMUX_PANE
export TMUX_TMPDIR="$T/tmux"
mkdir -p "$TMUX_TMPDIR"
SESSION="proba-vhod-$$"
TOKEN="000:СТЕНДОВЫЙ"   # не-секрет: подставной Bot API стенда, боевого токена здесь нет
API_PID=""
DISP_PID=""

source "$KOREN/scripts/lib/selftest_cases.sh"

pribrat() {
    [ -n "$DISP_PID" ] && kill "$DISP_PID" 2>/dev/null
    [ -n "$API_PID" ] && kill "$API_PID" 2>/dev/null
    tmux kill-session -t "$SESSION" 2>/dev/null
    rm -rf "$T"
}
trap pribrat EXIT

command -v tmux >/dev/null 2>&1 || { echo "ПРОБА: нет tmux — доставку проверять нечем"; exit 1; }

mkdir -p "$T/log" "$T/project/harness/config"
cp "$KOREN/dev-map.yaml" "$T/project/dev-map.yaml"
cp "$KOREN/harness/config/queue.yaml" "$T/project/harness/config/queue.yaml"
printf '%s' "$TOKEN" > "$T/token"

# ── подставной Bot API: отдаёт два сообщения владельца один раз ─────────────
cat > "$T/api.py" <<'PYEOF'
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

ОТДАНО = {"было": False}
НЕСРОЧНОЕ = "Надо добавить в карту экран памяти и переделать раскладку панели"
СРОЧНОЕ = "срочно останови выкат"


def обновления():
    if ОТДАНО["было"]:
        time.sleep(1)      # long-poll: не крутим цикл диспетчера впустую
        return []
    ОТДАНО["было"] = True
    return [
        {"update_id": 1, "message": {"message_id": 11, "chat": {"id": 777000},
                                     "text": НЕСРОЧНОЕ}},
        {"update_id": 2, "message": {"message_id": 12, "chat": {"id": 777000},
                                     "text": СРОЧНОЕ}},
    ]


class Рука(BaseHTTPRequestHandler):
    def ответить(self):
        если_updates = self.path.endswith("/getUpdates")
        тело = ({"ok": True, "result": обновления()} if если_updates
                else {"ok": True, "result": {"message_id": 1}})
        сырое = json.dumps(тело).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(сырое)))
        self.end_headers()
        self.wfile.write(сырое)

    def do_GET(self):
        self.ответить()

    def do_POST(self):
        длина = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(длина)
        self.ответить()

    def log_message(self, *_):
        pass


HTTPServer(("127.0.0.1", int(sys.argv[1])), Рука).serve_forever()
PYEOF

PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
python3 "$T/api.py" "$PORT" & API_PID=$!
sleep 1

# ── подставной вход к модели: отдаёт данные по схеме повода ─────────────────
# Ответ — по СВОЕМУ сообщению: разбор зовут оба сообщения, и одна задача на оба
# отдаёт id тому разбору, что кончит первым, — второй отказывает, и карточка
# несрочного выпадает случайно.
cat > "$T/model.py" <<'PYEOF'
import json
import sys
вопрос = open(sys.argv[sys.argv.index("--вопрос-файл") + 1], encoding="utf-8").read()
своё = вопрос.rsplit("СООБЩЕНИЕ ВЛАДЕЛЬЦА:", 1)[-1]
задачи = [] if "останови выкат" in своё else ["добавить экран памяти"]
print(json.dumps({"задачи": задачи, "указания": [], "вопросы": []}, ensure_ascii=False))
PYEOF

# ── паспорт стенда: боевых каталогов проба не касается ─────────────────────
cat > "$T/install.conf" <<EOF
PROJECT_DIR="$T/project"
PROJECT_NAME="стенд"
LOG_DIR="$T/log"
TG_CHAT_ID="777000"
TG_TOKEN_FILE="$T/token"
AGENT_USER="$(id -un)"
EOF
cat > "$T/harness.conf" <<EOF
TMUX_SESSION="$SESSION"
SERVICE_LOCKS_SUBDIR="services"
ACTIVE_LINE="harness"
EOF

# ── приёмник вместо панели агента: пинок идёт только в claude/node ─────────
# `exec -a node` — чтобы pane_current_command был «node»: диспетчер намеренно
# не пишет в голую оболочку (она исполнила бы текст как команды).
tmux new-session -d -s "$SESSION" "bash -c 'exec -a node cat > $T/панель'"
sleep 0.5

HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
HARNESS_SPROSIT_MODEL="$T/model.py" TG_API_BASE="http://127.0.0.1:$PORT" \
    setsid nohup bash "$DISPATCHER" > "$T/dispatcher.log" 2>&1 < /dev/null &
DISP_PID=$!

# Ждём по ПРИЗНАКУ, а не по времени: два файла в очереди канала.
for _ in $(seq 1 60); do
    [ "$(find "$T/log/inbox" -maxdepth 1 -name '*.txt' 2>/dev/null | wc -l)" -ge 2 ] && break
    sleep 0.5
done
# Карточка и пинки ждутся тоже по признаку: разбор в карту идёт фоном и под
# нагрузкой машины занимает десятки секунд.
METKA=$(grep -rl 'экран памяти' "$T/log/inbox"/*.txt 2>/dev/null | head -1 | xargs -r basename | sed 's/\.txt$//')
for _ in $(seq 1 120); do
    [ -n "$METKA" ] && grep -q "inbox:$METKA" "$T/project/dev-map.yaml" \
        && grep -q 'экран памяти' "$T/панель" 2>/dev/null \
        && grep -q 'останови выкат' "$T/панель" 2>/dev/null && break
    sleep 0.5
done

LEZHIT=$(find "$T/log/inbox" -maxdepth 1 -name '*.txt' 2>/dev/null | wc -l | tr -d ' ')
case_check "оба сообщения легли в очередь канала файлами" "2" "$LEZHIT"

tmux send-keys -t "$SESSION" C-d 2>/dev/null
sleep 0.5
PANEL=$(cat "$T/панель" 2>/dev/null || true)

# 1. БОЛЬНОЙ СЛУЧАЙ: несрочное доезжает до панели так же, как срочное.
got=нет; printf '%s' "$PANEL" | grep -q 'экран памяти' && got=да
case_check "БОЛЬНОЙ СЛУЧАЙ: несрочное сообщение тоже пинает панель (перехвата нет)" "да" "$got"

# 2. Срочное будит сразу — эту половину ломать нельзя.
got=нет; printf '%s' "$PANEL" | grep -q 'останови выкат' && got=да
case_check "срочное пинает панель в тот же миг" "да" "$got"

# 3. Решение записано в журнал канала словами — видимость, а не догадка.
got=$(grep -c 'в панель: толчок' "$T/log/tg-dispatcher.log" 2>/dev/null)
case_check "в журнале канала толчок назван для каждого из двух сообщений" "2" "${got:-0}"

# 4. Карточку завёл КОД: ссылка на сообщение стоит в карте стенда.
got=нет
[ -n "$METKA" ] && grep -q "inbox:$METKA" "$T/project/dev-map.yaml" && got=да
case_check "карточка из несрочного сообщения заведена КОДОМ (источник inbox:$METKA)" "да" "$got"

# Карта осталась целой: число задач выросло ровно на одну.
BYLO=$(grep -c '^      - id: ' "$KOREN/dev-map.yaml")
STALO=$(grep -c '^      - id: ' "$T/project/dev-map.yaml")
case_check "в карте стенда стало ровно на одну задачу больше" "$((BYLO + 1))" "$STALO"

# 5. Свод рубежа: один сортированный список, срочное первым.
SVOD=$(python3 "$KOREN/scripts/inbox-digest.py" --инбокс "$T/log/inbox" \
        --карта "$T/project/dev-map.yaml" 2>&1)
got=нет
printf '%s' "$SVOD" | grep -q 'экран памяти' && printf '%s' "$SVOD" | grep -q 'останови выкат' && got=да
case_check "свод рубежа показывает оба накопленных сообщения" "да" "$got"
got=нет; printf '%s' "$SVOD" | grep -q '1\. СРОЧНО' && got=да
case_check "в своде срочное стоит первым" "да" "$got"

printf '%s\n' "$SVOD" | sed 's/^/        /'

# Красная проба обязана показать, ЧЕМ упал стенд: иначе разбор начинается с
# гадания, а стенд к этому времени уже убран.
if [ "$CASES_FAILED" != 0 ]; then
    echo "--- вывод диспетчера на стенде ---"
    tail -20 "$T/dispatcher.log" 2>/dev/null
    echo "--- журнал канала на стенде ---"
    tail -20 "$T/log/tg-dispatcher.log" 2>/dev/null
    echo "--- карточка из сообщения ---"
    tail -10 "$T/log/map-from-message.log" 2>/dev/null
fi

[ "$CASES_FAILED" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: $CASES_PATHS путей, первым — больной случай (несрочное тоже пинает панель)"; exit 0; }
echo "ПРОБА КРАСНАЯ"; exit 1
