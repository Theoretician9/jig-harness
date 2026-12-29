#!/usr/bin/env bash
# П5 (ротация с преемником): дорабатывающая смена гаснет сама, никого не обрывая.
#
# Спека docs/specs/2026-11-02-ротация-ждёт-помощников.md, раздел 14.6. После
# ротации с преемником старая смена живёт в tmux-сессии <TMUX_SESSION>-old-<epoch>
# и доводит своих помощников. Сторож каждым прогоном судит ЕЁ помощников (по её
# транскрипту, не по свежайшему) и ЕЁ конец хода (метка turn-end.<sid>.stamp):
#   Ф1 помощников 0, ход завершён → «/exit» в её панель, затем kill-session её
#      tmux-сессии, флаг снят; преемник не тронут;
#   Ф2 помощник идёт → ничего не подаётся, флаг цел и освежён;
#   Ф3 помощник идёт дольше ROTATE_FINISHING_MAX_MIN → ОДНА строка finishing_long
#      в журнал сторожа (служебное — под капот, не в канал владельца, 2a59490aa),
#      без «/exit» и без убийства (слово 02.11).
#   Ф4 sid во флаге — мёртвой смены (у неё ход «не закончен» навсегда), а в
#      панели старой живёт другая сессия: её sid берётся из реестра Claude
#      (CLAUDE_SESSIONS_DIR/<pid>.json), и по ЕЁ ходу и помощникам старой подаётся
#      «/exit» (улика 26–28.11: agent-old-1795668326 висела двое суток);
#   Ф4в то же, но mtime транскрипта настоящей сессии новее метки хода, а записей
#      после неё нет: простаивающий Claude трогает файл раз в час, не дописывая;
#      конец хода судится по последней записи, не по mtime → «/exit» подан;
#   Ф4б то же, но у настоящей сессии помощник идёт → «/exit» не подан;
#   Ф5 дорабатывающая закрыта в этом прогоне и записала в свой транскрипт при выходе
#      (он стал свежайшим) — смена прогона всё равно преемник: ни замера, ни ротации
#      по компактам закрытой (улика 26.11 09:30:19, «сессия bd410a4d… компактов 1»).
#   Ф9 ход оборван недельным лимитом: метки хода нет, транскрипт кончается system
#      turn_duration после поручения → «/exit» (Ф9б: помощник идёт → не подан;
#      Ф9в: turn_duration до поручения → ход не закончен;
#      Ф9г: последняя запись — свежий assistant, не turn_duration → не подан;
#      Ф9д: после turn_duration только уведомление помощника → подан;
#      Ф9е: за уведомлением ответ модели → не подан).
#   Ф12 последний ход кончился отказом подписки (403), метки хода нет → «/exit»
#      (Ф12б: помощник идёт → не подан);
#   Ф13 предел вышел, помощников нет, транскрипт молчит SILENCE_MAX_MIN, а конца хода
#      не видит ни один признак → старая закрыта (Ф13б: помощник идёт → жива;
#      Ф13в: транскрипт движется → жива; Ф13г: предел не вышел → жива;
#      Ф13д: на «/exit» не выходит → её окно закрывает сторож).
#   Ф6 отставная ещё доводит помощника, sid во флаге — мёртвой, а её транскрипт
#      свежайший (простаивающий Claude трогает mtime), преемник молчит дольше
#      SILENCE_MAX_MIN: смена прогона — преемник из реестра, толчок тишины пишется
#      под его sid, отставной толчков нет (улика 28.11 13:40: silence_kick под sid
#      отставной 4697aede, карта показала её сменой до pulse_kick 13:50).
#
# Стенд: свой сервер tmux (сокет «проба-$$» в каталоге стенда), свои LOG_DIR,
# panel-state, транскрипты; обе смены — подставные «claude». Сторож — живой файл
# (дверь мутаций HARNESS_SESSION_WARDEN). Итог — строка «ПРОБА ЗЕЛЁНАЯ: …» /
# «ПРОБА КРАСНАЯ: …», код 0 / 1; стенд не годен — «ПРОБА СЛОМАНА: …», код 2.
set -uo pipefail
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/selftest_cases.sh"

WARDEN="${HARNESS_SESSION_WARDEN:-$HERE/../harness/demons/session-warden.sh}"
[ -f "$WARDEN" ] || WARDEN="$HERE/../demons/session-warden.sh"
[ -f "$WARDEN" ] || { echo "ПРОБА СЛОМАНА: П5 — сторожа нет по пути раскладки"; exit 2; }

STAND=$(mktemp -d)
PANE="rotfin-$$"
OLD_NAME="$PANE-old-1795209000"
REAL_TMUX="$(command -v tmux)"
SOCK_NAME="проба-$$"
unset TMUX TMUX_PANE
export TMUX_TMPDIR="$STAND/tmux"
mkdir -p "$STAND/tmux-bin" "$TMUX_TMPDIR"
printf '#!/bin/sh\nexec "%s" -L "%s" "$@"\n' "$REAL_TMUX" "$SOCK_NAME" > "$STAND/tmux-bin/tmux"
chmod +x "$STAND/tmux-bin/tmux"
export PATH="$STAND/tmux-bin:$PATH"
printf '#!/bin/sh\nexit 0\n' > "$STAND/self-prompt-live.sh"
export SELF_PROMPT_LIVE_SH="$STAND/self-prompt-live.sh"
# shellcheck disable=SC1091
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"
trap '"$REAL_TMUX" -L "$SOCK_NAME" kill-server 2>/dev/null; rm -rf "$STAND"' EXIT

T="$STAND/a"
SESSION="proba"
SUCCESSOR="succ-0002"
DEAD="dead-0001"
HELPER="a1511aa2c0ffee001"
PANEL_STATE="$T/state/panel-state"
FLAG="$PANEL_STATE/rotation-waits-helpers.json"
TR_DIR="$T/projects/${T//\//-}-project"
mkdir -p "$T/project/scripts/lib" "$T/projects" "$T/bin"
for f in work-queue.py limit_mark.py limit-in-log.py stall-in-log.py pause.py; do
    cp "$HERE/$f" "$T/project/scripts/" 2>/dev/null
done
cp "$HERE"/lib/*.py "$HERE/lib/config.sh" "$T/project/scripts/lib/"
cat > "$T/project/scripts/tg_send.sh" <<KANAL
#!/usr/bin/env bash
for A in "\$@"; do
    case "\$A" in --*) continue ;; esac
    printf '%s\n' "\$A" >> "$T/kanal.txt"
    break
done
KANAL
printf '#!/usr/bin/env bash\necho "передача стенда: написана"\nexit 0\n' > "$T/project/scripts/handover-check.sh"
printf '#!/usr/bin/env bash\necho "задача стенда, шаг стенда"\n' > "$T/demon.sh"
printf '#!/usr/bin/env bash\necho отвязан >> "%s"\n' "$T/detached.txt" > "$T/bin/setsid"
# Выходя, старая пишет в свой транскрипт (так Claude ставит в очередь уведомление
# фоновой задачи), если стенд это велит: тогда её файл — свежайший в каталоге.
# Стенд велит (файл redraw) — панель перерисовывается раз в 2 с строкой фоновых shells,
# как строка состояния Claude Code: простой панели тогда не набирается никогда.
cat > "$T/old-agent.sh" <<OLD
REDRAW=""
[ -s "$T/in-old" ] && { bash -c "\$(cat "$T/in-old")" & }
[ -s "$T/redraw" ] && { ( while :; do printf '4 shells still running\\n'; sleep 2; done ) & REDRAW=\$!; }
while IFS= read -r line; do
    printf '%s\n' "\$line" >> "$T/pane-old.txt"
    if [ "\$line" = /exit ] && [ ! -e "$T/deaf" ]; then
        [ -z "\$REDRAW" ] || kill "\$REDRAW"
        [ -s "$T/write-on-exit" ] && printf '%s\n' '{"type":"queue-operation","operation":"enqueue"}' >> "\$(cat "$T/write-on-exit")"
        exit 0
    fi
done
OLD
cp /bin/cat "$T/claude"
chmod +x "$T/project/scripts/tg_send.sh" "$T/project/scripts/handover-check.sh" "$T/demon.sh" "$T/bin/setsid"

SEED=""
for c in "$HERE/../config/harness.conf" "$HERE/../harness/config/harness.conf"; do
    [ -f "$c" ] && { SEED="$c"; break; }
done
[ -n "$SEED" ] || { echo "ПРОБА СЛОМАНА: П5 — образца harness.conf нет"; exit 2; }
cp "$SEED" "$T/harness.conf"
cat >> "$T/harness.conf" <<CONF
AGENT_USER="$(id -un)"
LOG_DIR="$T/log"
PROJECT_DIR="$T/project"
STATE_DIR="$T/state"
HEARTBEAT_DIR="$T/state/heartbeat"
PANEL_STATE_DIR="$PANEL_STATE"
TMUX_SESSION="$PANE"
AGENT_START_CMD="$T/claude"
AGENT_START_TIMEOUT_SEC=30
SERVICE_LOCKS_SUBDIR="проверка"
ACTIVE_LINE="hr"
CTX_WINDOW_TOKENS=400000  # не-секрет: размер окна модели в токенах, а не ключ
MAX_COMPACTS=1
ROTATE_NEEDS_OWNER=0
ROTATE_IDLE_SEC=0
FINISHING_TURN_END_FROM_TRANSCRIPT=1
ROTATE_EXIT_WAIT_SEC=30
ROTATE_FLAG_STALE_MIN=30
ROTATE_FINISHING_MAX_MIN=360
ROTATE_REFUSED_TELL_GAP_MIN=180
HELPER_FRESH_MIN=20
HELPER_HUNG_MIN=120
SILENCE_MAX_MIN=30
PULSE_MAX_MIN=30
PULSE_OWNER_MIN=60
LIMIT_STALL_MIN=20
TG_CHAT_ID=""
TG_TOKEN_FILE="/nonexistent"
CONF
# Конфиг копии: ключа FINISHING_TURN_END_FROM_TRANSCRIPT у неё нет, порог простоя боевой.
COPY_CONF="$T/harness-copy.conf"
grep -v '^FINISHING_TURN_END_FROM_TRANSCRIPT=' "$T/harness.conf" | sed 's/^ROTATE_IDLE_SEC=0$/ROTATE_IDLE_SEC=120/' > "$COPY_CONF"

# $1 = live (помощник старой идёт) | done (уведомил о конце); $2 = минут доработки;
# $3 = sid во флаге (по умолчанию $SESSION); $4 = sid сессии, живущей в панели
# старой (по умолчанию — тот же); $5 = помощник этой сессии (по умолчанию $1).
# sid во флаге, не равный живущему в панели, — мёртвая смена: её ход «не закончен».
stand() {
    local kind="$1" finishing_min="$2" flag_sid="${3:-$SESSION}" now
    local pane_sid="${4:-${3:-$SESSION}}" pane_kind="${5:-$1}"
    tmux kill-session -t "=$PANE" 2>/dev/null
    tmux kill-session -t "=$OLD_NAME" 2>/dev/null
    rm -rf "$T/log" "$T/state" "$TR_DIR" "$T/sessions"
    mkdir -p "$T/log/inbox/обработано" "$PANEL_STATE" "$TR_DIR" "$T/sessions"
    : > "$T/write-on-exit"; printf '%s' "${STAND_REDRAW:-}" > "$T/redraw"
    : > "$T/pane-old.txt"; : > "$T/pane-new.txt"; : > "$T/kanal.txt"; : > "$T/log/rotation.jsonl"
    printf '%s\n' '{"queue": [], "lines": [{"id": "hr", "tasks": [{"id": "hr.a", "status": "wip"}]}]}' > "$T/project/dev-map.yaml"
    python3 - "$TR_DIR" "$SUCCESSOR" "$HELPER" "$flag_sid:$kind" "$pane_sid:$pane_kind" <<'PY'
import datetime, json, os, sys, time
folder, succ, helper = sys.argv[1:4]
shifts = dict(arg.split(":") for arg in sys.argv[4:])
now = time.time()
def ts(ago):
    return datetime.datetime.fromtimestamp(now - ago, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
def rec(kind_, ago, session, **extra):
    r = {"type": kind_, "timestamp": ts(ago), "sessionId": session, "entrypoint": "cli", "cwd": "/stand"}
    r.update(extra)
    return r
def write_shift(sid, kind):
    old = [
        rec("assistant", 2400, sid, message={"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_stand_" + helper, "name": "Agent",
             "input": {"description": "проба-помощник", "prompt": "задание стенда", "run_in_background": True}}]}),
        rec("user", 2400, sid, message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_stand_" + helper, "content": "Async agent launched successfully."}]},
            toolUseResult={"status": "async_launched", "agentId": helper, "description": "проба-помощник"}),
    ]
    if kind == "done":
        old.append(rec("user", 300, sid, message={"role": "user", "content":
            "<task-notification>\n<task-id>" + helper + "</task-id>\n<status>completed</status>\n</task-notification>"}))
    old.append(rec("assistant", 200, sid, message={"role": "assistant", "content": [{"type": "text", "text": "Довёл."}]}))
    path = os.path.join(folder, sid + ".jsonl")
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in old)
    os.utime(path, (now - 200, now - 200))
    sub = os.path.join(folder, sid, "subagents")
    os.makedirs(sub, exist_ok=True)
    hp = os.path.join(sub, "agent-" + helper + ".jsonl")
    with open(hp, "w", encoding="utf-8") as f:
        f.write(json.dumps(rec("assistant", 60 if kind == "live" else 320, sid, agentId=helper, isSidechain=True,
                               message={"role": "assistant", "content": [{"type": "text", "text": "Шаг сделан."}]}),
                           ensure_ascii=False) + "\n")
    with open(hp[:-len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as f:
        json.dump({"description": "проба-помощник"}, f, ensure_ascii=False)
for sid, kind in shifts.items():
    write_shift(sid, kind)
# Преемник пишет свежее старой: «свежайший транскрипт» — его.
with open(os.path.join(folder, succ + ".jsonl"), "w", encoding="utf-8") as f:
    f.write(json.dumps(rec("assistant", 20, succ, message={"role": "assistant", "content": [
        {"type": "text", "text": "Беру задачи."}]}), ensure_ascii=False) + "\n")
PY
    now=$(date +%s)
    local ordered=$((now - finishing_min * 60 - 900))
    # Хук Stop сессии в панели старой: ход закончен ПОСЛЕ её последней записи и после
    # поручения. Мёртвая смена флага кончила ход ДО поручения — и больше не кончит.
    printf '%s\n' "$((now - 190))" > "$T/log/turn-end.$pane_sid.stamp"
    [ "$flag_sid" = "$pane_sid" ] || printf '%s\n' "$((ordered - 60))" > "$T/log/turn-end.$flag_sid.stamp"
    printf '%s\n' "$((now - 10))" > "$T/log/turn-end.stamp"
    printf '{"сессия":"%s","этап":"дорабатывает","с":%s,"проверено":%s,"ждали_сек":0,"причина":"стенд П5","помощников":1,"принуждена":0,"сказано":null,"преемник":"%s","tmux":"%s","поручено":%s,"с_доработки":%s}\n' \
        "$flag_sid" "$ordered" "$now" "$SUCCESSOR" "$OLD_NAME" \
        "$ordered" "$((now - finishing_min * 60))" > "$FLAG"
    tmux new-session -d -s "$PANE" -c "$T/project" "$(stand_pane_cmd "exec $T/claude >> $T/pane-new.txt")"
    tmux new-session -d -s "$OLD_NAME" -c "$T/project" "$(stand_pane_cmd "exec -a claude bash $T/old-agent.sh")"
    # Панель старой переживает выход агента: закрыть сессию обязан сторож (kill-session).
    tmux set-option -w -t "=$OLD_NAME:" remain-on-exit on >/dev/null \
        || { echo "ПРОБА СЛОМАНА: П5 — remain-on-exit для старой не поставлен"; exit 2; }
    sleep 0.5
    [ "$(tmux display-message -p -t "=$PANE:" '#{pane_current_command}')" = claude ] \
        && [ "$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_current_command}')" = claude ] \
        || { echo "ПРОБА СЛОМАНА: П5 — подставные смены не встали в панели"; exit 2; }
    NEW_PID=$(tmux display-message -p -t "=$PANE:" '#{pane_pid}')
    OLD_PID=$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_pid}')
    # Реестр Claude (~/.claude/sessions/<pid>.json): какая сессия живёт в каком процессе.
    registry "$NEW_PID" "$SUCCESSOR" "$PANE"
    registry "$OLD_PID" "$pane_sid" "$OLD_NAME"
}
registry() {  # $1=pid $2=sid $3=tmux-сессия → запись в формате Claude Code 2.1
    local pane_id; pane_id=$(tmux display-message -p -t "=$3:" '#{pane_id}')
    printf '{"pid":%s,"sessionId":"%s","cwd":"%s","kind":"interactive","entrypoint":"cli","tmux":"%s:@0.%s","status":"idle"}\n' \
        "$1" "$2" "$T/project" "$3" "$pane_id" > "$T/sessions/$1.json"
}
RUN_N=0
run() {
    RUN_N=$((RUN_N + 1))
    env -u TMUX -u CLAUDE_CODE_SESSION_ID PATH="$T/bin:$PATH" \
        HARNESS_CONF="${RUN_CONF:-$T/harness.conf}" HARNESS_INSTALL_CONF="${RUN_CONF:-$T/harness.conf}" \
        HARNESS_ACTIVE_LINE=hr PANE_ENTER_DELAY=0.2 AGENT_WAKE_DELAY=0 \
        HARNESS_PANEL_STATE="$PANEL_STATE" CLAUDE_PROJECTS_DIR="$T/projects" CLAUDE_SESSIONS_DIR="$T/sessions" CLAUDE_DEMON_SH="$T/demon.sh" \
        timeout -k 5 300 bash "$WARDEN" > "$T/log/run.$RUN_N" 2>&1 < /dev/null
    RC=$?
    sleep 1
    grep -q "сессия $SUCCESSOR\|сессия $SESSION\|сессия $DEAD" "$T/log/run.$RUN_N" \
        || { echo "ПРОБА СЛОМАНА: П5 — прогон $RUN_N не дошёл до замера сессии (код $RC)"; tail -20 "$T/log/run.$RUN_N"; exit 2; }
}
flag_field() { jq -r --arg k "$1" '.[$k] // empty' "$FLAG" 2>/dev/null || echo "нет флага"; }
old_alive() { tmux has-session -t "=$OLD_NAME" 2>/dev/null && echo жива || echo нет; }

echo "Ф1. помощников старой 0, ход завершён — «/exit» ей и закрытие её сессии"
stand done 30; run
case_check "Ф1 старой смене подан «/exit»" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф1 tmux-сессия старой закрыта (kill-session после выхода)" "нет" "$(old_alive)"
case_check "Ф1 преемник цел: тот же процесс" "$NEW_PID" "$(tmux display-message -p -t "=$PANE:" '#{pane_pid}' 2>/dev/null || echo нет)"
case_check "Ф1 преемнику «/exit» не подан" "0" "$(grep -cx '/exit' "$T/pane-new.txt")"
case_check "Ф1 флаг снят" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"
case_check "Ф1 событие finishing_done в журнале ротации" "да" \
    "$(grep -q '"event":"finishing_done"' "$T/log/rotation.jsonl" && echo да || echo нет)"

echo "Ф2. помощник старой идёт — ждать, флаг цел"
stand live 30; run
case_check "Ф2 «/exit» не подан" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф2 старая жива тем же процессом" "$OLD_PID" "$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_pid}' 2>/dev/null || echo нет)"
case_check "Ф2 флаг цел: этап «дорабатывает»" "дорабатывает" "$(flag_field этап)"
case_check "Ф2 флаг цел: сессия — старая смена (не снят как «ушедшей»)" "$SESSION" "$(flag_field сессия)"
case_check "Ф2 владельцу о дорабатывающей не писали (потолок не вышел)" "0" "$(grep -c 'дорабатывает' "$T/kanal.txt")"

echo "Ф3. помощник идёт дольше ROTATE_FINISHING_MAX_MIN — одна строка в журнал, никого не трогать"
stand live 400; run; run
case_check "Ф3 «/exit» не подан" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф3 старая жива тем же процессом" "$OLD_PID" "$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_pid}' 2>/dev/null || echo нет)"
case_check "Ф3 в канал владельца о дорабатывающей ничего" "0" "$(grep -c 'дорабатывает' "$T/kanal.txt")"
case_check "Ф3 одна строка finishing_long за два прогона" "1" "$(grep -c '"event":"finishing_long"' "$T/log/rotation.jsonl")"
case_check "Ф3 флаг цел: этап «дорабатывает»" "дорабатывает" "$(flag_field этап)"

echo "Ф4. во флаге sid мёртвой смены, в панели старой — другая сессия: судить её"
stand done 30 "$DEAD" "$SESSION"; run
case_check "Ф4 старой смене подан «/exit» (ход и помощники — сессии из реестра)" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф4 tmux-сессия старой закрыта" "нет" "$(old_alive)"
case_check "Ф4 преемник цел: тот же процесс" "$NEW_PID" "$(tmux display-message -p -t "=$PANE:" '#{pane_pid}' 2>/dev/null || echo нет)"
case_check "Ф4 флаг снят" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"

echo "Ф4в. то же, но простаивающий Claude тронул mtime транскрипта без новых записей"
stand done 30 "$DEAD" "$SESSION"
touch "$TR_DIR/$SESSION.jsonl"
run
case_check "Ф4в старой смене подан «/exit»: mtime без записей — не новый ход" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф4в tmux-сессия старой закрыта" "нет" "$(old_alive)"

echo "Ф4б. то же, но у сессии в панели помощник идёт — ждать"
stand done 30 "$DEAD" "$SESSION" live; run
case_check "Ф4б «/exit» не подан: помощник настоящей сессии идёт" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф4б старая жива тем же процессом" "$OLD_PID" "$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_pid}' 2>/dev/null || echo нет)"

# Ход, оборванный недельным лимитом: Claude пишет ответ-отказ и system turn_duration,
# а хук Stop молчит — метки хода нет (улика 30.11: 61 прогон «ждёт закрытия»).
limit_tail() {  # $1 = секунд назад для turn_duration → хвост транскрипта $SESSION, метка снята
    python3 - "$TR_DIR/$SESSION.jsonl" "$SESSION" "$1" <<'PY7'
import datetime, json, sys, time
path, sid, ago = sys.argv[1], sys.argv[2], int(sys.argv[3])
def rec(kind, back, **extra):
    ts = datetime.datetime.fromtimestamp(time.time() - back, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    return dict(type=kind, timestamp=ts, sessionId=sid, entrypoint="cli", cwd="/stand", **extra)
tail = [
    rec("user", ago + 20, message={"role": "user", "content": "Сторож: статус владельцу."}),
    rec("assistant", ago + 10, message={"role": "assistant", "stop_reason": "stop_sequence", "content": [
        {"type": "text", "text": "You've hit your weekly limit · resets Dec 3"}]}),
    rec("system", ago, subtype="turn_duration", durationMs=900),
]
with open(path, "a", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in tail)
PY7
    rm -f "$T/log/turn-end.$SESSION.stamp"
}

# Потомок окна старой держит замок выката — как deploy.sh, запущенный фоновой задачей смены.
deploy_in_old() {  # $1 = секунд
    # Каталог замка создаёт сам выкат: stand() стирает каталог журналов.
    printf 'mkdir -p "%s"; exec 7>>"%s"; flock 7; exec sleep %s\n' \
        "$T/log/locks" "$T/log/locks/deploy.lock" "$1" > "$T/deploy.sh"
    printf '%s\n' "bash $T/deploy.sh" > "$T/in-old"
}
echo "Ф10. БОЛЬНОЙ СЛУЧАЙ 19.12: старая ведёт выкат — «/exit» ждёт его"
deploy_in_old 900; stand done 30
wait_for 30 pgrep -P "$OLD_PID" -x sleep >/dev/null || { echo "ПРОБА СЛОМАНА: Ф10 — подставной выкат не начался"; exit 2; }
run
case_check "Ф10 «/exit» не подан: в окне выкат" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф10 старая жива тем же процессом" "$OLD_PID" "$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_pid}' 2>/dev/null || echo нет)"
case_check "Ф10 ожидание записано в журнал" "1" "$(grep -c '"event":"rotate_exit_held"' "$T/log/rotation.jsonl")"
run
case_check "Ф10 второй прогон ждёт дальше, записи не повторяет" "0 1" \
    "$(grep -cx '/exit' "$T/pane-old.txt") $(grep -c '"event":"rotate_exit_held"' "$T/log/rotation.jsonl")"
pkill -P "$OLD_PID" -x sleep; sleep 0.5; run
case_check "Ф10 выкат кончился — «/exit» подан, флаг снят" "1 нет" \
    "$(grep -cx '/exit' "$T/pane-old.txt") $([ -e "$FLAG" ] && echo есть || echo нет)"
rm -f "$T/in-old"

echo "Ф9. ход оборван лимитом: метки нет, транскрипт кончается turn_duration — «/exit»"
stand done 30; limit_tail 100; run
case_check "Ф9 старой смене подан «/exit»: конец хода по turn_duration" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф9 tmux-сессия старой закрыта" "нет" "$(old_alive)"
case_check "Ф9 флаг снят" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"
case_check "Ф9 событие finishing_done в журнале ротации" "да" \
    "$(grep -q '"event":"finishing_done"' "$T/log/rotation.jsonl" && echo да || echo нет)"

echo "Ф9б. то же, но помощник старой идёт — ждать"
stand live 30; limit_tail 100; run
case_check "Ф9б «/exit» не подан: помощник идёт" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф9б флаг цел: этап «дорабатывает»" "дорабатывает" "$(flag_field этап)"

echo "Ф9в. turn_duration старше поручения — ход не закончен"
stand done 30; limit_tail 3000; run
case_check "Ф9в «/exit» не подан: turn_duration до поручения" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф9в старая жива тем же процессом" "$OLD_PID" "$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_pid}' 2>/dev/null || echo нет)"

# Конец хода — только запись turn_duration: свежая запись assistant/user после
# поручения значит, что ход идёт, и «/exit» оборвал бы живую работу.
echo "Ф9г. метки нет, помощников нет, последняя запись — свежий assistant после поручения — ждать"
stand done 30
python3 - "$TR_DIR/$SESSION.jsonl" "$SESSION" <<'PY9'
import datetime, json, sys, time
path, sid = sys.argv[1], sys.argv[2]
ts = datetime.datetime.fromtimestamp(time.time() - 60, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
r = dict(type="assistant", timestamp=ts, sessionId=sid, entrypoint="cli", cwd="/stand",
         message={"role": "assistant", "content": [{"type": "text", "text": "Продолжаю."}]})
with open(path, "a", encoding="utf-8") as f:
    f.write(json.dumps(r, ensure_ascii=False) + "\n")
PY9
rm -f "$T/log/turn-end.$SESSION.stamp"
run
case_check "Ф9г «/exit» не подан: последняя запись не turn_duration" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф9г старая жива тем же процессом" "$OLD_PID" "$(tmux display-message -p -t "=$OLD_NAME:" '#{pane_pid}' 2>/dev/null || echo нет)"

# Уведомление помощника, пришедшее после конца хода, пишется в транскрипт без хода
# модели (queueTranscriptOnly) — ход не возобновлён (улика 12.12: 4fa7c55f висела
# 913+ мин). Форма записей снята с хвоста живого транскрипта 11.12 20:44.
notify_tail() {  # $1 = react (после уведомления модель ответила) | "" → хвост $SESSION
    python3 - "$TR_DIR/$SESSION.jsonl" "$SESSION" "$HELPER" "${1:-}" <<'PY10'
import datetime, json, sys, time
path, sid, helper, react = sys.argv[1:5]
def rec(kind, back, **extra):
    ts = datetime.datetime.fromtimestamp(time.time() - back, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    return dict(type=kind, timestamp=ts, sessionId=sid, **extra)
note = ("<task-notification>\n<task-id>" + helper + "</task-id>\n<tool-use-id>toolu_stand_" + helper
        + "</tool-use-id>\n<status>failed</status>\n<summary>Agent \"проба\" failed</summary>\n</task-notification>")
tail = [
    rec("system", 190, subtype="turn_duration", durationMs=900, isMeta=False, entrypoint="cli", cwd="/stand"),
    rec("queue-operation", 60, operation="enqueue", content=note),
    rec("queue-operation", 60, operation="dequeue"),
    rec("user", 60, message={"role": "user", "content": note}, origin={"kind": "task-notification", "producer": "session-task"},
        promptSource="system", queueSkipAttachments=True, queueTranscriptOnly=True, entrypoint="cli", cwd="/stand"),
]
if react:
    tail.append(rec("assistant", 30, entrypoint="cli", cwd="/stand",
                    message={"role": "assistant", "content": [{"type": "text", "text": "Помощник упал — перезапускаю."}]}))
with open(path, "a", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in tail)
    f.write(json.dumps({"type": "last-prompt", "lastPrompt": "x", "sessionId": sid}) + "\n")
PY10
    rm -f "$T/log/turn-end.$SESSION.stamp"
}

echo "Ф9д. после turn_duration пришло только уведомление помощника — ход закончен, «/exit»"
stand done 30; notify_tail; run
case_check "Ф9д старой смене подан «/exit»: уведомление после конца хода хода не открывает" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф9д флаг снят" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"

echo "Ф9е. после уведомления модель ответила — ход идёт, ждать"
stand done 30; notify_tail react; run
case_check "Ф9е «/exit» не подан: за уведомлением ход модели" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"

echo "Ф6. отставная с помощником, её транскрипт свежайший, преемник молчит — толкать преемника"
stand live 30 "$DEAD" "$SESSION"
python3 - "$TR_DIR/$SUCCESSOR.jsonl" <<'PY6'
import datetime, json, os, sys, time
ago = 2400
ts = datetime.datetime.fromtimestamp(time.time() - ago, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
with open(sys.argv[1], "w", encoding="utf-8") as f:
    f.write(json.dumps({"type": "assistant", "timestamp": ts, "sessionId": "succ-0002", "entrypoint": "cli", "cwd": "/stand",
                        "message": {"role": "assistant", "content": [{"type": "text", "text": "Беру задачи."}]}},
                       ensure_ascii=False) + "\n")
os.utime(sys.argv[1], (time.time() - ago, time.time() - ago))
PY6
touch "$TR_DIR/$SESSION.jsonl"
run
case_check "Ф6 окно меряно у преемника из реестра" "1" "$(grep -c "сессия $SUCCESSOR:" "$T/log/run.$RUN_N")"
case_check "Ф6 окно отставной не мерено" "0" "$(grep -c "сессия $SESSION:" "$T/log/run.$RUN_N")"
case_check "Ф6 толчок тишины записан под sid преемника" "1" \
    "$(grep '"event":"silence_kick"' "$T/log/rotation.jsonl" | grep -c "\"session\":\"$SUCCESSOR\"")"
case_check "Ф6 толчков под sid отставной нет" "0" \
    "$(grep -E '"event":"(silence|pulse|speed|inbox)_kick"' "$T/log/rotation.jsonl" | grep -c "\"session\":\"$SESSION\"")"
case_check "Ф6 отставной «/exit» не подан: её помощник идёт" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"

echo "Ф7. последний ход старой кончился отказом лимита — хук Stop не пришёл, ход всё равно закончен"
stand done 30
rm -f "$T/log/turn-end.$SESSION.stamp"
# Текст — живой отказ дорабатывающей agent-old-1795991427 (30.11): метки хода у неё не было
# 20 ч, а флаг «дорабатывает» держал каждую ротацию, и переход аккаунта в лимите тоже.
python3 - "$TR_DIR/$SESSION.jsonl" "$SESSION" <<'PY7'
import datetime, json, sys, time
ts = datetime.datetime.fromtimestamp(time.time() - 150, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
base = {"timestamp": ts, "sessionId": sys.argv[2], "entrypoint": "cli", "cwd": "/stand"}
with open(sys.argv[1], "a", encoding="utf-8") as f:
    f.write(json.dumps({**base, "type": "assistant", "error": "rate_limit", "apiErrorStatus": 429, "isApiErrorMessage": True,
                        "message": {"role": "assistant", "content": [
                            {"type": "text", "text": "You've hit your weekly limit · resets Dec 5, 12am (Asia/Qostanay)"}]}},
                       ensure_ascii=False) + "\n")
    f.write(json.dumps({**base, "type": "system", "subtype": "turn_duration"}) + "\n")
PY7
run
case_check "Ф7 старой в лимите подан «/exit»: отказ лимита — конец хода" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф7 флаг снят: ротации больше не ждут дорабатывающую" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"

# Отказ 600 с назад, окно сброшено 300 с назад, метки Stop и turn_duration нет.
limit_reset_tail() {  # $1 = сек назад уведомление, на которое модель отвечает («нет» — его нет)
    rm -f "$T/log/turn-end.$SESSION.stamp"
    python3 - "$TR_DIR/$SESSION.jsonl" "$SESSION" "$1" <<'PY7B'
import datetime, json, sys, time
path, sid, note_ago = sys.argv[1:4]
now = time.time()
def rec(kind, back, **extra):
    ts = datetime.datetime.fromtimestamp(now - back, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    return dict(type=kind, timestamp=ts, sessionId=sid, entrypoint="cli", cwd="/stand", **extra)
tail = [rec("assistant", 600, error="rate_limit", apiErrorStatus=429, isApiErrorMessage=True,
            quotaLimits={"status": "rejected", "resetsAt": int(now) - 300},
            message={"role": "assistant", "content": [{"type": "text", "text": "You've hit your session limit"}]})]
if note_ago != "нет":
    tail.append(rec("user", int(note_ago), origin={"kind": "task-notification"},
                    message={"role": "user", "content": "<task-notification>\n</task-notification>"}))
with open(path, "a", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in tail)
PY7B
}

echo "Ф7б. ход оборван отказом, окно уже сброшено — сам ход не возобновится, старую закрыть"
stand done 30; limit_reset_tail нет
run
case_check "Ф7б старой подан «/exit» и после сброса окна" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"

echo "Ф7в. после сброса окна пришло уведомление — модель уже отвечает на него, не закрывать"
stand done 30; limit_reset_tail 200
run
case_check "Ф7в «/exit» не подан: идёт новый ход" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"

echo "Ф5. закрытая в этом прогоне старая писала при выходе — смена прогона всё равно преемник"
stand done 30
printf '%s\n' "$TR_DIR/$SESSION.jsonl" > "$T/write-on-exit"
printf '{"ts":"%s","event":"pre_compact","session":"%s","transcript_bytes":1}\n' "$(date -u +%FT%TZ)" "$SESSION" >> "$T/log/rotation.jsonl"
run
case_check "Ф5 старая закрыта этим прогоном (finishing_done)" "да" \
    "$(grep -q '"event":"finishing_done"' "$T/log/rotation.jsonl" && echo да || echo нет)"
case_check "Ф5 окно и компакты меряны у преемника, не у закрытой" "0" "$(grep -c "сессия $SESSION:" "$T/log/run.$RUN_N")"
case_check "Ф5 ротации по компактам закрытой нет: флаг не поставлен" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"
case_check "Ф5 событий rotation_flag_set нет" "0" "$(grep -c '"event":"rotation_flag_set"' "$T/log/rotation.jsonl")"

# Ход кончился (turn_duration), а после него в транскрипт легло уведомление фонового shell:
# метка Stop старше последней записи на 30 с. Панель перерисовывается строкой
# «4 shells still running». Конфиг копии: ключа чтения turn_duration нет, ROTATE_IDLE_SEC=120.
shell_tail() {  # $1 = сек назад уведомление shell → хвост $SESSION; метка Stop — 190 с назад
    python3 - "$TR_DIR/$SESSION.jsonl" "$SESSION" "$1" <<'PY11'
import datetime, json, sys, time
path, sid, ago = sys.argv[1], sys.argv[2], int(sys.argv[3])
def rec(kind, back, **extra):
    ts = datetime.datetime.fromtimestamp(time.time() - back, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
    return dict(type=kind, timestamp=ts, sessionId=sid, entrypoint="cli", cwd="/stand", **extra)
note = ("<task-notification>\n<task-id>bstand01</task-id>\n<status>completed</status>\n"
        "<summary>Background command \"sleep 30\" completed (exit code 0)</summary>\n</task-notification>")
tail = [
    rec("system", 190, subtype="turn_duration", durationMs=900),
    rec("user", ago, message={"role": "user", "content": note},
        origin={"kind": "task-notification", "producer": "session-task"}, queueTranscriptOnly=True),
]
with open(path, "a", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in tail)
PY11
}
wait_triple() {  # последняя строка finishing_wait → «помощников|ход закончен|простой набран»
    jq -r 'select(.event=="finishing_wait") | "\(.data["помощников"])|\(.data["ход_закончен"])|\(.data["простой_набран"])"' \
        "$T/log/rotation.jsonl" 2>/dev/null | tail -1
}

echo "Ф10. копия: ход кончен, уведомление shell после метки Stop, панель перерисовывается — «/exit»"
STAND_REDRAW=1 stand done 30; shell_tail 160
RUN_CONF="$COPY_CONF" run
case_check "Ф10 старой смене подан «/exit»: простой — молчание транскрипта, конец хода — turn_duration" "1" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф10 tmux-сессия старой закрыта" "нет" "$(old_alive)"
case_check "Ф10 rotate_exit_sent называет 4 фоновых shells, которые выход остановит" "1" \
    "$(grep '"event":"rotate_exit_sent"' "$T/log/rotation.jsonl" | grep -c 'фоновых shells остановит выход: 4')"

echo "Ф10б. то же, но помощник старой идёт — «/exit» не подан; строка finishing_wait одна за два прогона"
STAND_REDRAW=1 stand live 30; shell_tail 160
RUN_CONF="$COPY_CONF" run
case_check "Ф10б «/exit» не подан: помощник идёт" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф10б finishing_wait: помощников 1, ход закончен 1, простой набран 1" "1|1|1" "$(wait_triple)"
RUN_CONF="$COPY_CONF" run
case_check "Ф10б второй прогон с той же тройкой — новой строки finishing_wait нет" "1" \
    "$(grep -c '"event":"finishing_wait"' "$T/log/rotation.jsonl")"

echo "Ф10в. ход кончен, помощников нет, но уведомление shell 30 с назад — простой не набран, ждать"
stand done 30; shell_tail 30
RUN_CONF="$COPY_CONF" run
case_check "Ф10в «/exit» не подан: транскрипт писал 30 с назад" "0" "$(grep -cx '/exit' "$T/pane-old.txt")"
case_check "Ф10в finishing_wait: помощников 0, ход закончен 1, простой набран 0" "0|1|0" "$(wait_triple)"

# Хвост $SESSION без метки Stop: refused — отказ подписки, поля записи сняты с транскрипта
# смены, державшей этим ротацию; open — слово смене, на которое нет ответа.
unanswered_tail() {  # $1 = refused | open, $2 = сек назад
    rm -f "$T/log/turn-end.$SESSION.stamp"
    python3 - "$TR_DIR/$SESSION.jsonl" "$SESSION" "$1" "$2" <<'PY12'
import datetime, json, sys, time
path, sid, kind, ago = sys.argv[1:5]
ts = datetime.datetime.fromtimestamp(time.time() - int(ago), datetime.timezone.utc).isoformat().replace("+00:00", "Z")
base = {"timestamp": ts, "sessionId": sid, "entrypoint": "cli", "cwd": "/stand"}
tail = [{**base, "type": "user", "message": {"role": "user", "content": "[сторож сессий] Ты дорабатываешь."}}]
if kind == "refused":
    tail.append({**base, "type": "assistant", "error": "oauth_org_not_allowed", "isApiErrorMessage": True,
                 "apiErrorStatus": 403, "apiErrorType": "permission_error",
                 "message": {"role": "assistant", "model": "<synthetic>", "content": [
                     {"type": "text", "text": "Claude Code can't use your Claude subscription"}]}})
    tail.append({**base, "type": "queue-operation", "operation": "enqueue", "content": "<task-notification>"})
with open(path, "a", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in tail)
PY12
}
exits_alive() { echo "$(grep -cx '/exit' "$T/pane-old.txt") $(old_alive)"; }

echo "Ф12. БОЛЬНОЙ СЛУЧАЙ 27.12: ход старой кончился отказом подписки — «/exit»"
stand done 30; unanswered_tail refused 150; run
case_check "Ф12 отказ подписки — конец хода: «/exit» подан, старая закрыта" "1 нет" "$(exits_alive)"
case_check "Ф12 флаг снят: ротация больше не ждёт" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"

echo "Ф12б. то же, но помощник старой идёт — ждать"
stand live 30; unanswered_tail refused 150; run
case_check "Ф12б «/exit» не подан, старая жива" "0 жива" "$(exits_alive)"

echo "Ф13. предел вышел, помощников нет, транскрипт молчит, конца хода не видно — закрыть"
stand done 400; unanswered_tail open 2400; run
case_check "Ф13 «/exit» подан, старая закрыта" "1 нет" "$(exits_alive)"
case_check "Ф13 флаг снят" "нет" "$([ -e "$FLAG" ] && echo есть || echo нет)"

echo "Ф13б. то же, но помощник идёт — ждать"
stand live 400; unanswered_tail open 2400; run
case_check "Ф13б «/exit» не подан, старая жива" "0 жива" "$(exits_alive)"

echo "Ф13в. предел вышел, но транскрипт движется — ждать"
stand done 400; unanswered_tail open 60; run
case_check "Ф13в «/exit» не подан, старая жива" "0 жива" "$(exits_alive)"

echo "Ф13г. транскрипт молчит, но предел не вышел — ждать"
stand done 100; unanswered_tail open 2400; run
case_check "Ф13г «/exit» не подан, старая жива" "0 жива" "$(exits_alive)"

echo "Ф13д. предел вышел, а на «/exit» старая не выходит — её окно закрывает сторож"
stand done 400; unanswered_tail open 2400; touch "$T/deaf"; run
rm -f "$T/deaf"
case_check "Ф13д окно старой закрыто" "1 нет" "$(exits_alive)"
case_check "Ф13д событие finishing_killed, флаг снят" "1 нет" \
    "$(grep -c '"event":"finishing_killed"' "$T/log/rotation.jsonl") $([ -e "$FLAG" ] && echo есть || echo нет)"
case_check "Ф13д преемник цел: тот же процесс" "$NEW_PID" "$(tmux display-message -p -t "=$PANE:" '#{pane_pid}' 2>/dev/null || echo нет)"

# Последним: ротация Ф8 идёт по-настоящему и оставляет на сервере стенда свои сессии.
echo "Ф8. смена аккаунта при живой дорабатывающей — переход её не ждёт"
# Улика 02.12 19:20–19:49: автопереход начат (дверь: код 0, sample-35), а ротация 29 минут
# писала «ждёт закрытия дорабатывающей 'agent-old-1796214317'»: «/exit» той не вышел.
# Дверь стенда: --ждёт называет цель (код 0), остальное — «перехода нет». Сторож берёт
# скрипты от своего пути (../../scripts): его копия лежит в дереве, где дверь подменена,
# а остальные скрипты — ссылки на настоящие.
W8="$T/w8"
mkdir -p "$W8/harness/demons" "$W8/scripts"
cp "$WARDEN" "$W8/harness/demons/session-warden.sh"
for f in "$HERE"/*; do ln -sfn "$f" "$W8/scripts/$(basename "$f")"; done
rm -f "$W8/scripts/account-switch.py"
cat > "$W8/scripts/account-switch.py" <<'DOOR'
import sys
if "--ждёт" in sys.argv:
    print("beta")
    sys.exit(0)
sys.exit(1)
DOOR
WARDEN_REAL="$WARDEN"; WARDEN="$W8/harness/demons/session-warden.sh"
stand live 30; run
WARDEN="$WARDEN_REAL"
case_check "Ф8 ротация по смене аккаунта требовалась и не ждала дорабатывающую" "1|0" \
    "$(grep -m1 -c 'ротация ТРЕБУЕТСЯ' "$T/log/run.$RUN_N")|$(grep -c 'ждёт закрытия дорабатывающей' "$T/log/run.$RUN_N")"
case_check "Ф8 tmux-сессия дорабатывающей закрыта" "нет" "$(old_alive)"
case_check "Ф8 событие finishing_aborted в журнале ротации" "да" \
    "$(grep -q '"event":"finishing_aborted"' "$T/log/rotation.jsonl" && echo да || echo нет)"

if [ "$CASES_FAILED" -eq 0 ]; then
    echo "ПРОБА ЗЕЛЁНАЯ: П5 доработка — путей $CASES_PATHS, старая гаснет сама, при потолке только строка в журнал"
    exit 0
fi
echo "ПРОБА КРАСНАЯ: П5 доработка — неудач $CASES_FAILED из $CASES_PATHS (флаг после последнего прогона: $(flag_field этап); снятие: $(grep -o 'флаг ушедшей смены [^"]*' "$T/log/rotation.jsonl" | head -1))"
exit 1
