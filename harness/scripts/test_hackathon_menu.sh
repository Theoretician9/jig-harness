#!/usr/bin/env bash
#
# test_hackathon_menu.sh — проба команд хакатона в меню бота (задача hr.hackathon-switch).
#
# Слово владельца 29.10.2026: «надо простой способ включения выключения
# [режима хакатона] в панель и в меню в телеграме». Решение 18.12: хакатон —
# режим харнеса (HARNESS_MODE=хакатон), не срок. Три команды: hackathon_on
# (включить), hackathon_off (выключить — в режим «обычный»), hackathon (статус).
# Смену делает scripts/hackathon.py --включить/--выключить поверх единственного
# писателя режима harness-mode.py; судья включённости — hackathon.py --активен.
#
# Работает НАСТОЯЩИЙ tg-dispatcher.sh со своим циклом (образец —
# test_pane_send_now.sh). Подставлено и названо:
#   • Bot API — свой HTTP-сервер на localhost (TG_API_BASE); входящие он
#     берёт из файла стенда, исходящие пишет в файл «чат<TAB>текст»;
#   • паспорт и пороги — свои файлы (HARNESS_INSTALL_CONF, HARNESS_CONF),
#     PANEL_NO_SUDO=1: писатель настроек правит файл стенда, а не /etc;
#   • PROJECT_DIR стенда — КОПИЯ scripts и harness/config, диспетчер идёт из
#     копии: harness-mode.py ищет корень вверх от себя и пишет models.yaml и
#     pipeline.yaml своего дерева — ссылка на настоящие скрипты отдала бы ему
#     живое дерево; tg_send.sh копии — подменный, весть смены ложится в файл стенда;
#   • tmux — свой файл первым в PATH; настоящий tmux проба не зовёт;
#   • отказ писателя — запись «хакатон» в modes.yaml копии помечена
#     черновиком: способ, не зависящий от прав root.
#
#   bash scripts/test_hackathon_menu.sh [--диспетчер <путь>]
# Код возврата: 0 — зелёная, 1 — красная.
#
# Имена переменных ЛАТИНИЦЕЙ (память: cyrillic-in-bash-names).
set -uo pipefail
export LC_ALL=C.UTF-8
# Проект и пакет стенда — из его конфига: у механизмов окружение старше конфига, и
# PROJECT_DIR/HARNESS_STARTER зовущего (стенд поезда выпуска) увели бы их в чужое дерево.
unset PROJECT_DIR HARNESS_STARTER

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
DISPATCHER="$KOREN/scripts/tg-dispatcher.sh"
[ "${1:-}" = "--диспетчер" ] && DISPATCHER="$2"
[ -r "$DISPATCHER" ] || { echo "ПРОБА: нет диспетчера $DISPATCHER"; exit 1; }

source "$KOREN/scripts/lib/selftest_cases.sh"
source "$KOREN/scripts/lib/stand_sweep.sh"

T=$(mktemp -d /tmp/proba-hackathon-menu-XXXXXX)
echo $$ > "$T/owner"
S="$T/stand"
OWNER=777000
STRANGER=555111
WAIT_S=60                       # предел ожидания одного признака: смена режима идёт до ~30 с
QUIET_S=4                       # сколько ждать, что записи НЕ будет
PID_API=""
PID_DISP=""

pribrat() {
    local n
    [ -n "$PID_DISP" ] && { kill -KILL -- "-$PID_DISP" 2>/dev/null; kill -KILL "$PID_DISP" 2>/dev/null; }
    [ -n "$PID_API" ] && kill "$PID_API" 2>/dev/null
    n=$(sweep_stand "$T/"); [ "$n" = 0 ] || echo "убрано процессов стенда при выходе: $n" >&2
    rm -rf "$T"
}
trap pribrat EXIT
sweep_dead_stands /tmp/proba-hackathon-menu-

wait_for() {  # $1 = предел в секундах, остальное — условие
    local limit=$1; shift
    local end=$(( $(date +%s) + limit ))
    while [ "$(date +%s)" -lt "$end" ]; do
        "$@" && return 0
        sleep 0.5
    done
    "$@"
}
yes_no() { "$@" && echo да || echo нет; }

# ═══ 1. данные меню: слова владельца ведут в команды хакатона ══════════════
echo "— данные меню (bot-commands.yaml и --какая)"
for pair in "хакатон включить:hackathon_on" "включи хакатон:hackathon_on" \
            "/hackathon_on:hackathon_on" "режим хакатон:hackathon_on" \
            "хакатон выключить:hackathon_off" "выключи хакатон:hackathon_off" \
            "/hackathon_off:hackathon_off" \
            "хакатон:hackathon" "хакатон статус:hackathon" "/hackathon:hackathon"; do
    word="${pair%:*}"; want="${pair##*:}"
    case_check "«$word» → /$want" "$want" \
        "$(python3 "$KOREN/scripts/bot-commands.py" --какая "$word" 2>/dev/null | sed -n 1p)"
done
descr() {  # $1 = имя команды → описание из данных
    python3 - "$KOREN/harness/config/bot-commands.yaml" "$1" <<'PYEOF'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
print(next((c.get("описание", "") for c in data.get("команды") or [] if c.get("имя") == sys.argv[2]), ""))
PYEOF
}
case_check "описание hackathon_on" "Хакатон: включить режим хакатон" "$(descr hackathon_on)"
case_check "описание hackathon_off" "Хакатон: выключить, режим обычный" "$(descr hackathon_off)"
case_check "описание hackathon" "Хакатон: статус" "$(descr hackathon)"

# ═══ 2. стенд диспетчера ═══════════════════════════════════════════════════
mkdir -p "$T/bin" "$S/log" "$S/project/harness" "$S/panel" "$S/state"
cp -r "$KOREN/scripts" "$S/project/scripts"
cp -r "$KOREN/harness/config" "$S/project/harness/config"
cp "$DISPATCHER" "$S/project/scripts/tg-dispatcher.sh"
cat > "$S/project/scripts/tg_send.sh" <<'EOF'
#!/bin/bash
# подменный отправитель стенда: весть — строкой в файл, наружу ничего
printf '%s\n' "$*" | tr '\n' ' ' >> "$(dirname "$0")/../../sent.log"
printf '\n' >> "$(dirname "$0")/../../sent.log"
EOF
: > "$S/updates.jsonl"
printf '000:СТЕНДОВЫЙ' > "$S/token"   # не-секрет: подставной Bot API стенда

cat > "$T/bin/tmux" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${PROBA_DIR:?}/tmux-calls"
case "$1" in
    display-message) case "$*" in *pane_dead*) echo 0 ;; *) echo claude ;; esac ;;
esac
exit 0
EOF
chmod +x "$T/bin/tmux"

# Bot API: входящие — строки JSON из updates.jsonl (стенд дописывает их по
# ходу), исходящие sendMessage — «чат<TAB>текст» в acks.
cat > "$T/api.py" <<'PYEOF'
import json
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

port, updates, acks, ready = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]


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
        form = urllib.parse.parse_qs(self.rfile.read(length).decode())
        if self.path.endswith("/getUpdates"):
            rows = available(int((form.get("offset") or ["0"])[0]))
            if not rows:
                time.sleep(1)
            self.reply({"ok": True, "result": rows})
            return
        chat = (form.get("chat_id") or [""])[0]
        # Перевод строки виден знаком ⏎: ответ владельцу обязан быть одной строкой.
        text = (form.get("text") or [""])[0].replace("\n", "⏎")
        with open(acks, "a", encoding="utf-8") as fh:
            fh.write(f"{chat}\t{text}\n")
        self.reply({"ok": True, "result": {"message_id": 1}})

    do_GET = do_POST

    def log_message(self, *_):
        pass


server = HTTPServer(("127.0.0.1", port), Handler)
open(ready, "w").close()
server.serve_forever()
PYEOF

port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
PROBA_STAND="$T/" python3 "$T/api.py" "$port" "$S/updates.jsonl" "$S/acks" "$S/api.ready" > "$S/api.out" 2>&1 &
PID_API=$!
wait_for 10 test -e "$S/api.ready" \
    || { echo "ПРОБА: Bot API стенда не поднялся на порту $port"; cat "$S/api.out"; exit 1; }
: > "$S/acks"

cat > "$S/install.conf" <<EOF
PROJECT_DIR="$S/project"
PROJECT_NAME="стенд"
LOG_DIR="$S/log"
TG_CHAT_ID="$OWNER"
TG_TOKEN_FILE="$S/token"
AGENT_USER="$(id -un)"
PANEL_STATE_DIR="$S/panel"
EOF
cat > "$S/harness.conf" <<EOF
TMUX_SESSION="proba-hackathon-menu-$$"
SERVICE_LOCKS_SUBDIR="services"
PANE_TMUX_TIMEOUT="3"
PANE_ENTER_DELAY="0.1"
CTX_ROTATE_PCT=75
HARNESS_MODE=""
EOF

# Направление карты задаёт стенд («над всем»): иначе прибор очереди брал бы
# HARNESS_ACTIVE_LINE хозяина и не видел задачу стендовой карты.
PROBA_DIR="$S" PATH="$T/bin:$PATH" HARNESS_PANEL_STATE="$S/panel" PANEL_STATE_DIR="$S/panel" \
HARNESS_ACTIVE_LINE="" \
HARNESS_INSTALL_CONF="$S/install.conf" HARNESS_CONF="$S/harness.conf" LOG_DIR="$S/log" \
STATE_DIR="$S/state" HARNESS_STARTER="$S/project" \
PANEL_NO_SUDO=1 TG_API_BASE="http://127.0.0.1:$port" \
    setsid nohup bash "$S/project/scripts/tg-dispatcher.sh" > "$S/dispatcher.out" 2>&1 < /dev/null &
PID_DISP=$!
disown "$PID_DISP"

NEXT_ID=101
send() {  # $1 = чат, $2 = текст; запоминает число исходящих ДО сообщения
    ACKS_BEFORE=$(wc -l < "$S/acks")
    jq -cn --argjson id "$NEXT_ID" --argjson chat "$1" --arg text "$2" \
        '{update_id:$id, message:{message_id:$id, date:0, chat:{id:$chat}, text:$text}}' \
        >> "$S/updates.jsonl"
    NEXT_ID=$((NEXT_ID + 1))
}
# Исходящие владельцу после последнего send, без «принял: …» — это общий ack.
answers() { tail -n "+$((ACKS_BEFORE + 1))" "$S/acks" | awk -F'\t' -v c="$OWNER" '$1==c{print $2}' | grep -v '^принял' ; }
# Без трубы в grep -q: при pipefail ранний выход grep ронял бы писателя трубы.
answer_has() { local got; got=$(answers); grep -Eq "$1" <<< "$got"; }
mode_now() { sed -n -E 's/^HARNESS_MODE="?([^"]*)"?$/\1/p' "$S/harness.conf"; }
mode_is() { [ "$(mode_now)" = "$1" ]; }
set_mode() { sed -i -E "s|^HARNESS_MODE=.*$|HARNESS_MODE=\"$1\"|" "$S/harness.conf"; }
journal_has() { grep -Eqs "$1" "$S/log/tg-dispatcher.log"; }

show_stand() {
    echo "    --- журнал канала стенда (хвост) ---"
    tail -8 "$S/log/tg-dispatcher.log" 2>/dev/null | cut -c1-160 | sed 's/^/    /'
    echo "    --- вывод диспетчера (хвост) ---"
    tail -4 "$S/dispatcher.out" 2>/dev/null | cut -c1-160 | sed 's/^/    /'
    echo "    --- исходящие (хвост) ---"
    tail -6 "$S/acks" 2>/dev/null | cut -c1-160 | sed 's/^/    /'
}

case_check "условие создано: диспетчер стенда стартовал" да \
    "$(yes_no wait_for "$WAIT_S" journal_has 'старт: слушаю чат')"

# ═══ 3. чужой чат: команда хакатона ничего не пишет ════════════════════════
echo "— чужой чат шлёт /hackathon_on"
send "$STRANGER" "/hackathon_on"
case_check "условие создано: диспетчер увидел чужое входящее" да \
    "$(yes_no wait_for "$WAIT_S" journal_has "чужое входящее: chat=$STRANGER")"
sleep "$QUIET_S"
case_check "чужая команда режим не тронула" "" "$(mode_now)"
case_check "чужому чату ничего не ответили" 0 \
    "$(awk -F'\t' -v c="$STRANGER" '$1==c' "$S/acks" | wc -l | tr -d ' ')"

# ═══ 4. статус при пустом ключе — режим обычный ════════════════════════════
echo "— «хакатон», ключ режима пуст"
F0=$CASES_FAILED
send "$OWNER" "хакатон"
case_check "ответ «выключен, режим обычный»" да \
    "$(yes_no wait_for "$WAIT_S" answer_has 'выключен.*режим обычный')"
case_check "статус режим не тронул" "" "$(mode_now)"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 5. включить: смена режима без лишнего «да», ответ без срока ═══════════
echo "— «включи хакатон»"
F0=$CASES_FAILED
send "$OWNER" "включи хакатон"
case_check "HARNESS_MODE=хакатон (без дополнительного «да»)" да \
    "$(yes_no wait_for "$WAIT_S" mode_is хакатон)"
case_check "строки HACKATHON_UNTIL в конфиге нет" нет \
    "$(yes_no grep -q '^HACKATHON_UNTIL=' "$S/harness.conf")"
case_check "ответ «Хакатон включён; …»" да "$(yes_no wait_for "$WAIT_S" answer_has '^Хакатон включён;')"
case_check "ответ без срока: ни «до …», ни «72 часа»" нет "$(yes_no answer_has 'включён до|72 час')"
case_check "без карты ответ честно: задачи в работе нет" да \
    "$(yes_no wait_for "$WAIT_S" answer_has 'задачи в работе нет')"
case_check "смена прошла через harness-mode.py: слепок обычного снят" да \
    "$(yes_no test -f "$S/panel/modes/обычный.json")"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 6. статус при включённом режиме ═══════════════════════════════════════
echo "— «хакатон статус», режим хакатон"
F0=$CASES_FAILED
send "$OWNER" "хакатон статус"
case_check "ответ «Хакатон включён.»" да "$(yes_no wait_for "$WAIT_S" answer_has '^Хакатон включён\.$')"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 7. статус в экономном режиме называет режим ══════════════════════════
echo "— «/hackathon», режим экономный"
F0=$CASES_FAILED
set_mode экономный
send "$OWNER" "/hackathon"
case_check "ответ «выключен, режим экономный»" да \
    "$(yes_no wait_for "$WAIT_S" answer_has 'выключен.*режим экономный')"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 8. выключить — в обычный ══════════════════════════════════════════════
echo "— «выключи хакатон»"
F0=$CASES_FAILED
set_mode хакатон
send "$OWNER" "выключи хакатон"
case_check "HARNESS_MODE=обычный" да "$(yes_no wait_for "$WAIT_S" mode_is обычный)"
case_check "ответ «выключен», режим обычный и про открытые долги" да \
    "$(yes_no wait_for "$WAIT_S" answer_has 'выключен.*обычный.*долг')"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 8а. выключить, когда хакатона нет: режим не трогается, ответ — текущий ═══
echo "— «выключи хакатон», режим экономный"
F0=$CASES_FAILED
set_mode экономный
send "$OWNER" "выключи хакатон"
case_check "ответ «выключен, режим экономный»" да \
    "$(yes_no wait_for "$WAIT_S" answer_has 'выключен, режим экономный')"
case_check "режим не изменился" экономный "$(mode_now)"
case_check "ответ без долгов: выключать было нечего" нет "$(yes_no answer_has 'долг')"
set_mode обычный
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 9. писатель отказал: владелец слышит отказ одной строкой ══════════════
# Запись «хакатон» — черновик: писатель режима отказывает своей строкой.
echo "— «включи хакатон», писатель отказывает"
F0=$CASES_FAILED
MODES_YAML="$S/project/harness/config/modes.yaml"
cp "$MODES_YAML" "$MODES_YAML.good"
sed -i -E 's/^  хакатон:$/  хакатон:\n    статус: черновик/' "$MODES_YAML"
case_check "условие создано: запись «хакатон» — черновик" 1 "$(grep -c '^    статус: черновик$' "$MODES_YAML")"
send "$OWNER" "включи хакатон"
case_check "ответ «не включён»" да "$(yes_no wait_for "$WAIT_S" answer_has 'не включён')"
case_check "режим не изменился" обычный "$(mode_now)"
case_check "отказ — одна строка, без трассы" нет "$(yes_no answer_has '⏎|Traceback')"
mv "$MODES_YAML.good" "$MODES_YAML"
[ "$CASES_FAILED" != "$F0" ] && show_stand

# ═══ 10. кнопка даёт уровень текущей задаче, а не только режим ══════════════
# Карта стенда своя: на боевую карту проба не смотрит. Пока карты нет, ответ
# честно говорит «задачи в работе нет» (раздел 5 это уже прошёл без карты).
echo "— «включи хакатон», в карте есть задача в работе"
F0=$CASES_FAILED
cat > "$S/project/dev-map.yaml" <<'MAPEOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: hr.menu-wip
        status: wip
        title: "Задача в работе"
        summary: "Стендовая"
      - id: hr.menu-plan
        status: plan
        title: "Другая"
        summary: "Стендовая"
MAPEOF
set_mode обычный
send "$OWNER" "включи хакатон"
case_check "ответ называет задачу, получившую уровень" да \
    "$(yes_no wait_for "$WAIT_S" answer_has 'hr\.menu-wip.*хакатон')"
level_of() { python3 -c 'import sys,yaml
d=yaml.safe_load(open(sys.argv[1],encoding="utf-8"))
t={x["id"]:x for l in d["lines"] for x in l["tasks"]}
print((t.get(sys.argv[2]) or {}).get("глубина",{}).get("уровень","-"))' "$S/project/dev-map.yaml" "$1"; }
case_check "карта: у задачи в работе уровень «хакатон»" "хакатон" "$(level_of hr.menu-wip)"
case_check "карта: у чужой задачи уровня нет" "-" "$(level_of hr.menu-plan)"
case_check "карта: заведён долг «довести до продакшна»" да \
    "$(yes_no grep -q 'id: hr.menu-wip-prod-debt' "$S/project/dev-map.yaml")"
[ "$CASES_FAILED" != "$F0" ] && show_stand

[ "$CASES_FAILED" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: $CASES_PATHS путей"; exit 0; }
echo "ПРОБА КРАСНАЯ: $CASES_FAILED из $CASES_PATHS"; exit 1
