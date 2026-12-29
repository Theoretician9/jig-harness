#!/usr/bin/env bash
# Проба: сессия видит каждую весть, ушедшую владельцу НЕ от неё.
#
# Владелец спрашивает «что с поездом», а смена не знает, что поезд уже сказал ему
# «не ушёл»: текст вестей фоновых служб сессия иначе не видит.
#
# Дверь одна: tg_send.sh пишет каждую доставку в tg_out.jsonl с from_session.
# Читатель scripts/hooks/system_sends.py (хук UserPromptSubmit и вызов из
# session_state.sh) печатает вести from_session=false, которых сессия ещё не
# видела, и сдвигает метку. Стенд: свой Bot API на 127.0.0.1 (TG_API_BASE),
# свой install.conf и каталог журналов; сети и боевого канала нет.
#
# Какая поломка оставит пробу зелёной? Читатель, что печатает весь хвост без
# метки, — ловит случай «второй вызов молчит»; одна метка на две живые смены — ловит
# случай «преемник видит весть, показанную прежней смене»; читатель без фильтра from_session —
# ловит случай «свою реплику не повторяет»; читатель, не подключённый к хуку, —
# ловит случай проводки. Читатель узнаёт демона по предку `claude -p`, поэтому
# каждый зов идёт под своим подставным claude: иначе цвет зависел бы от того, кто
# запустил пробу.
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
# Команда $2… ребёнком процесса с именем claude: $1 — «-p» (демон) или «--resume» (смена).
# Хвостовое «exit» держит предка живым: без него bash заменил бы себя командой.
under_claude() { local mode=$1; shift; (exec -a claude bash -c '"$@"; exit $?' "$mode" "$@"); }
read_in_session() {
    printf '{"hook_event_name":"UserPromptSubmit","session_id":"proba-sessiya","prompt":"что с поездом"}' \
        | under_claude --resume env "${STAND[@]}" CLAUDE_CODE_SESSION_ID=proba-sessiya python3 "$READER" 2>"$T/reader.err"
}
# Читатель на готовом журнале: свой каталог $1, строки журнала — со stdin.
journal_stand() {
    mkdir -p "$1"
    sed "s|^LOG_DIR=.*|LOG_DIR=\"$1\"|" "$T/install.conf" > "$1/install.conf"
    cat > "$1/tg_out.jsonl"
}
# $3 — session_id во входе хука; без него зов идёт с пустым входом.
read_journal() {
    printf '%s' "${3:+{\"session_id\":\"$3\"\}}" \
        | under_claude "$2" env "${STAND[@]}" HARNESS_INSTALL_CONF="$1/install.conf" python3 "$READER" 2>&1
}
row() { printf '{"ts":"2026-01-01T10:00:%02d+05:00","from_session":false,"text":"%s"}\n' "$1" "$2"; }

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
    if [ -s "$T/log/system-sends.seen" ]; then
        ok "метка прочитанного — в каталоге журналов стенда"
    else
        fail "метки прочитанного в каталоге журналов стенда нет"
    fi

    # Предел: последние 10 вестей по 300 знаков, прочие — счётом.
    J="$T/limit"
    { for i in $(seq 1 12); do row "$i" "весть-$i."; done; row 13 "$(printf 'д%.0s' $(seq 400))"; } | journal_stand "$J"
    OUT=$(read_journal "$J" --resume)
    if [ "$(grep -c 'весть владельцу:' <<< "$OUT")" = 10 ] && grep -q '^ещё 3 ' <<< "$OUT" \
       && ! grep -q 'весть-3\.' <<< "$OUT" && grep -q 'весть-4\.' <<< "$OUT"; then
        ok "предел: показаны последние 10, о трёх ранних сказано числом"
    else fail "предел строк: «$(printf '%.300s' "$OUT")»"; fi
    LONG=$(grep -o 'д\{50,\}' <<< "$OUT" | tr -d '\n')
    [ "${#LONG}" = 300 ] && ok "предел: длинная весть обрезана до 300 знаков" || fail "предел знаков: ${#LONG}"

    # Демон (claude -p) молчит и метку не двигает: весть достаётся смене.
    J="$T/print"; row 1 "весть-демону" | journal_stand "$J"
    OUT=$(read_journal "$J" -p)
    if [ -z "$OUT" ] && [ ! -e "$J/system-sends.seen" ]; then ok "под claude -p — молчание, метки нет"
    else fail "под claude -p: «$(printf '%.200s' "$OUT")», метка: $(cat "$J/system-sends.seen" 2>&1)"; fi
    case "$(read_journal "$J" --resume)" in *весть-демону*) ok "после демона смена весть видит" ;;
        *) fail "после демона смена весть не видит" ;; esac

    # Время журнала — до секунды: весть той же секунды, записанная после чтения, не теряется.
    J="$T/second"; row 5 "первая-в-секунду" | journal_stand "$J"; read_journal "$J" --resume >/dev/null
    row 5 "вторая-в-секунду" >> "$J/tg_out.jsonl"
    OUT=$(read_journal "$J" --resume)
    case "$OUT" in *первая-в-секунду*) fail "весть секунды метки повторена" ;;
        *вторая-в-секунду*) ok "вторая весть той же секунды показана, первая не повторена" ;;
        *) fail "весть секунды метки потеряна: «$OUT»" ;; esac
    [ -z "$(read_journal "$J" --resume)" ] && ok "обе вести секунды показаны по разу" || fail "весть секунды показана повторно"
    # Метка прежнего вида — одно время без счёта: показанное не повторяется.
    echo "2026-01-01T10:00:05+05:00" > "$J/system-sends.seen"
    [ -z "$(read_journal "$J" --resume)" ] && ok "метка без счёта: показанное не повторяется" || fail "метка без счёта: повтор"

    # Ротация унесла показанное: счёт метки не съедает новую весть.
    J="$T/rotated"; row 8 "после-ротации" | journal_stand "$J"; echo "2026-01-01T10:00:05+05:00 1" > "$J/system-sends.seen"
    case "$(read_journal "$J" --resume)" in *после-ротации*) ok "после ротации журнала новая весть показана" ;;
        *) fail "после ротации журнала новая весть съедена счётом метки" ;; esac

    # Журнал читается с конца до метки, иначе цена каждого хода растёт с журналом. Признак: строка
    # новее метки, стоящая раньше показанной, до читателя не доходит (в жизни порядок строгий).
    J="$T/tail"; { row 9 "за-меткой"; row 3 "показанная"; row 7 "$(printf 'новая%.0s' $(seq 20000))"; } | journal_stand "$J"
    echo "2026-01-01T10:00:04+05:00 1" > "$J/system-sends.seen"
    OUT=$(read_journal "$J" --resume)
    case "$OUT" in *за-меткой*) fail "журнал прочитан целиком, а не до метки" ;;
        *новаяновая*) ok "чтение с конца остановилось на метке, строка длиннее блока цела" ;;
        *) fail "чтение с конца потеряло новую весть: «$(printf '%.200s' "$OUT")»" ;; esac

    # При ротации живут две смены: прочитанное одной не прочитано другой.
    J="$T/two"; { row 1 "до-преемника"; row 2 "показанная-прежней"; } | journal_stand "$J"
    read_journal "$J" --resume prezhnyaya >/dev/null
    OUT=$(read_journal "$J" --resume preemnik)
    [ -z "$OUT" ] && ok "новая сессия начинает с общей метки, а не со всей истории" || fail "новой сессии отдана история: «$OUT»"
    row 3 "после-преемника" >> "$J/tg_out.jsonl"
    case "$(read_journal "$J" --resume prezhnyaya)" in *после-преемника*) ok "прежняя смена новую весть видит" ;;
        *) fail "прежняя смена новую весть не видит" ;; esac
    OUT=$(read_journal "$J" --resume preemnik)
    case "$OUT" in *показанная-прежней*) fail "преемнику повторено прежнее: «$OUT»" ;;
        *после-преемника*) ok "преемник видит весть, показанную прежней смене" ;;
        *) fail "весть съедена прежней сменой, преемник её не видит" ;; esac
    [ -z "$(read_journal "$J" --resume preemnik)" ] && ok "преемнику весть показана один раз" || fail "преемнику весть повторена"

    # Отставшая сессия, догоняя, не ведёт общую метку назад.
    J="$T/behind"; row 9 "позже" | journal_stand "$J"; echo "2026-01-01T10:00:20+05:00 1" > "$J/system-sends.seen"
    echo "2026-01-01T10:00:01+05:00 1" > "$J/system-sends.otstavshaya.seen"
    read_journal "$J" --resume otstavshaya >/dev/null
    grep -q '10:00:20' "$J/system-sends.seen" && ok "отставшая сессия общую метку назад не ведёт" || fail "общая метка ушла назад"

    # Преемник поднят до первой вести: место он занял, и первая весть ему достанется.
    J="$T/early"; journal_stand "$J" < /dev/null; read_journal "$J" --resume preemnik >/dev/null
    row 1 "самая-первая" >> "$J/tg_out.jsonl"; read_journal "$J" --resume prezhnyaya >/dev/null
    case "$(read_journal "$J" --resume preemnik)" in *самая-первая*) ok "первая весть журнала дошла до обеих смен" ;;
        *) fail "первая весть журнала съедена прежней сменой" ;; esac

    # Метки ушедших сессий убирает новая сессия; свежие и чужие файлы целы.
    J="$T/old"; row 1 "весть" | journal_stand "$J"; echo "x 1" | tee "$J/system-sends.ushla.seen" "$J/system-sends.zhiva.seen" "$J/turn-end.ushla.stamp" >/dev/null
    touch -d '40 days ago' "$J/system-sends.ushla.seen" "$J/turn-end.ushla.stamp"
    read_journal "$J" --resume novaya >/dev/null
    if [ ! -e "$J/system-sends.ushla.seen" ] && [ -e "$J/system-sends.zhiva.seen" ] && [ -e "$J/turn-end.ushla.stamp" ]; then
        ok "старая метка сессии убрана, свежая и чужой файл целы"
    else fail "уборка меток: $(ls "$J" | tr '\n' ' ')"; fi

    # session_id — чужой ввод: путь из него в имя файла не попадает.
    J="$T/bad"; row 1 "весть" | journal_stand "$J"; read_journal "$J" --resume "../vylaz" >/dev/null
    [ -s "$J/system-sends.seen" ] && ! find "$T" -name '*vylaz*' | grep -q . && ok "негодный session_id — только общая метка" \
        || fail "негодный session_id попал в имя файла"

    # Поломка читателя не роняет ход, но и на «вестей нет» не похожа.
    J="$T/broken"; row 1 "весть" | journal_stand "$J"; mkdir "$J/system-sends.seen"
    OUT=$(read_journal "$J" --resume); RC=$?
    if [ "$RC" = 0 ] && grep -q 'не прочитаны' <<< "$OUT"; then ok "сбой читателя: код 0 и строка о сбое"
    else fail "сбой читателя: код $RC, «$OUT»"; fi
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
start_state() { # $1 — вход хука; без него — зов руками
    (cd "$T" && under_claude --resume env -u CLAUDE_CODE_SESSION_ID "${STAND[@]}" HOME="$T/home" SHIFT_SELF_MARK="$T/shift.mark" \
        bash "$ROOT/scripts/hooks/session_state.sh" 2>&1 <<< "${1:-}")
}
# Руками хук зовёт и помощник («осмотреться»): вести он видит, но метку смены не двигает.
SEEN_BEFORE=$(cat "$T/log/system-sends.seen" 2>/dev/null)
case "$(start_state)" in *стенд-метка-C*) ok "session_state.sh руками показывает вести" ;;
                          *) fail "session_state.sh руками вести не показал" ;; esac
[ "$SEEN_BEFORE" = "$(cat "$T/log/system-sends.seen" 2>/dev/null)" ] \
    && ok "зов руками метку смены не сдвинул" || fail "зов руками съел вести смены: метка сдвинута"
START='{"hook_event_name":"SessionStart","source":"startup","session_id":"proba-smena"}'
case "$(start_state "$START")" in *стенд-метка-C*) ok "session_state.sh показывает служебные вести на старте смены" ;;
                 *) fail "session_state.sh не показал весть демона на старте смены" ;; esac
grep -q . "$T/log/system-sends.proba-smena.seen" 2>/dev/null && ok "старт смены завёл метку своей сессии" || fail "у сессии старта смены нет своей метки"
START_AGAIN='{"hook_event_name":"SessionStart","source":"resume","session_id":"proba-smena"}'
case "$(start_state "$START_AGAIN")" in *стенд-метка-C*) fail "старт смены метку не сдвинул — весть повторена" ;;
                 *) ok "старт смены метку сдвинул" ;; esac

[ "$FAILS" = 0 ] && { echo "ИТОГ: зелёная"; exit 0; }
echo "ИТОГ: красная, провалов $FAILS"; exit 1
