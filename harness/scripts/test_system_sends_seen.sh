#!/usr/bin/env bash
# Проба: сессия видит каждую весть, ушедшую владельцу НЕ от неё.
#
# Владелец 06.12.2026: «Не все системные сообщения которые приходят мне видит
# сессия». Замер 07.12: за 48 ч 35 вестей демонов и поезда ушли владельцу через
# tg_send.sh, и ни один хук не показал их текст сессии — владелец спрашивал
# «что с поездом», а смена не знала, что поезд уже сказал ему «не ушёл».
#
# Дверь одна: tg_send.sh уже пишет каждую доставку в tg_out.jsonl с iz_sessii.
# Читатель scripts/hooks/system_sends.py (хук UserPromptSubmit и вызов из
# session_state.sh) печатает вести iz_sessii=false, которых сессия ещё не
# видела, и сдвигает метку. Стенд: свой Bot API на 127.0.0.1 (TG_API_BASE),
# свой install.conf и каталог журналов; сети и боевого канала нет.
#
# Какая поломка оставит пробу зелёной? Читатель, что печатает весь хвост без
# метки, — ловит случай «второй вызов молчит»; читатель без фильтра iz_sessii —
# ловит случай «свою реплику не повторяет»; читатель, не подключённый к хуку, —
# ловит случай проводки.
set -u
export LC_ALL=C.UTF-8
ROOT="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
READER="$ROOT/scripts/hooks/system_sends.py"
T=$(mktemp -d "${TMPDIR:-/tmp}/proba-system-sends-XXXXXX")
API_PID=""
trap '[ -n "$API_PID" ] && kill "$API_PID" 2>/dev/null; rm -rf "$T"' EXIT
FAILS=0
ok()   { echo "  ok   $1"; }
fail() { echo "  FAIL $1"; FAILS=$((FAILS+1)); }

cat > "$T/api.py" <<'PYEOF'
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        raw = json.dumps({"ok": True, "result": {"message_id": 1}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers()
        self.wfile.write(raw)
    def log_message(self, *_): pass
srv = HTTPServer(("127.0.0.1", 0), H)
open(sys.argv[1], "w").write(str(srv.server_address[1]))
srv.serve_forever()
PYEOF
python3 "$T/api.py" "$T/port" > "$T/api.out" 2>&1 &
API_PID=$!
for _ in $(seq 50); do [ -s "$T/port" ] && break; sleep 0.1; done
[ -s "$T/port" ] || { echo "ПРОБА: Bot API стенда не поднялся"; cat "$T/api.out"; exit 1; }

mkdir -p "$T/log" "$T/home"
printf '000:СТЕНДОВЫЙ' > "$T/token"    # не-секрет: подставной Bot API стенда
cat > "$T/install.conf" <<CONF
PROJECT_DIR="$ROOT"
PROJECT_NAME="стенд"
LOG_DIR="$T/log"
TG_CHAT_ID="777000"
TG_TOKEN_FILE="$T/token"
AGENT_USER="$(id -un)"
CONF
: > "$T/harness.conf"
STAND=(HARNESS_HOME="$T/home" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf"
       TG_API_BASE="http://127.0.0.1:$(cat "$T/port")")

send_as_demon()   { env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT "${STAND[@]}" bash "$ROOT/scripts/tg_send.sh" --вид авария "$1" >/dev/null 2>"$T/send.err"; }
send_as_session() { env -u HARNESS_REPORT CLAUDE_CODE_SESSION_ID=proba-sessiya "${STAND[@]}" bash "$ROOT/scripts/tg_send.sh" "$1" >/dev/null 2>"$T/send.err"; }
read_in_session() {
    printf '{"hook_event_name":"UserPromptSubmit","session_id":"proba-sessiya","prompt":"что с поездом"}' \
        | env "${STAND[@]}" CLAUDE_CODE_SESSION_ID=proba-sessiya python3 "$READER" 2>"$T/reader.err"
}

echo "проба: служебные вести владельцу видны сессии"

# 0. Стенд честен: весть демона дошла и легла в журнал исходящих. Без этого
#    красный цвет пробы значил бы сломанный стенд, а не отсутствие читателя.
if send_as_demon "Поезд не ушёл: стенд-метка-A" \
   && grep -q 'стенд-метка-A' "$T/log/tg_out.jsonl" 2>/dev/null; then
    ok "стенд: весть демона доставлена и записана в tg_out.jsonl"
else
    fail "стенд: tg_send.sh не доставил весть демона ($(head -c 300 "$T/send.err"))"
    echo "ИТОГ: стенд сломан"; exit 1
fi
send_as_session "Отчёт смены: стенд-метка-S" \
    || fail "стенд: реплика сессии не доставлена ($(head -c 300 "$T/send.err"))"

# 1. Читатель есть и показывает весть демона.
if [ ! -r "$READER" ]; then
    fail "нет читателя $READER — весть демона сессии не видна"
else
    OUT1=$(read_in_session)
    case "$OUT1" in *стенд-метка-A*) ok "весть демона показана сессии" ;;
                    *) fail "весть демона не показана: «$(printf '%.200s' "$OUT1")»" ;; esac
    # 2. Свою реплику сессия знает — повтор её был бы шумом в контексте.
    case "$OUT1" in *стенд-метка-S*) fail "показана реплика самой сессии" ;;
                    *) ok "реплика сессии не повторена" ;; esac
    # 3. Показанное второй раз не печатается: метка сдвинута.
    OUT2=$(read_in_session)
    case "$OUT2" in *стенд-метка-A*) fail "весть показана повторно — метка не сдвигается" ;;
                    *) ok "второй вызов молчит о показанном" ;; esac
    # 4. Новая весть после метки — показана, старая — нет.
    send_as_demon "Ночной прогон ворот оборвался: стенд-метка-B" || fail "стенд: вторая весть не доставлена"
    OUT3=$(read_in_session)
    case "$OUT3" in *стенд-метка-B*) ok "новая весть после метки показана" ;;
                    *) fail "новая весть не показана: «$(printf '%.200s' "$OUT3")»" ;; esac
    # 5. Метка прочитанного живёт в каталоге журналов установки, не где-то ещё:
    #    иначе проба писала бы в боевой каталог.
    if find "$T/log" -newer "$T/log/tg_out.jsonl" -type f | grep -q .; then
        ok "метка прочитанного — в каталоге журналов стенда"
    else
        fail "метки прочитанного в каталоге журналов стенда нет"
    fi
fi

# 6. Проводка: читатель зовётся на каждом сообщении владельца и на старте смены.
if python3 - "$ROOT/.claude/settings.json" <<'PYEOF'
import json, sys
hooks = json.load(open(sys.argv[1], encoding="utf-8")).get("hooks", {})
cmds = [h.get("command", "") for a in hooks.get("UserPromptSubmit", []) for h in a.get("hooks", [])]
sys.exit(0 if any("system_sends.py" in c for c in cmds) else 1)
PYEOF
then ok "UserPromptSubmit зовёт system_sends.py"
else fail "в .claude/settings.json нет хука UserPromptSubmit с system_sends.py"; fi
# Старт смены судится живым хуком на стенде: строка вызова в его тексте ещё не
# значит, что весть доходит до вывода. Дверь SHIFT_SELF_MARK — отметку личности
# хук кладёт в стенд, а не в боевой каталог.
send_as_demon "Выпуск отложен: стенд-метка-C" || fail "стенд: третья весть не доставлена"
START=$(cd "$T" && env -u CLAUDE_CODE_SESSION_ID "${STAND[@]}" HOME="$T/home" SHIFT_SELF_MARK="$T/shift.mark" \
        bash "$ROOT/scripts/hooks/session_state.sh" 2>&1 </dev/null)
case "$START" in *стенд-метка-C*) ok "session_state.sh показывает служебные вести на старте смены" ;;
                 *) fail "session_state.sh не показал весть демона на старте смены" ;; esac

[ "$FAILS" = 0 ] && { echo "ИТОГ: зелёная"; exit 0; }
echo "ИТОГ: красная, провалов $FAILS"; exit 1
