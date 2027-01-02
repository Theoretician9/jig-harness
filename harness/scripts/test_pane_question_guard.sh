#!/usr/bin/env bash
#
# test_pane_question_guard.sh — проба запрета пинка в открытый вопрос (scripts/lib/pane.sh:
# pane_screen_asks, send_to_pane).
#
# ЧТО ОХРАНЯЕТ. Дверь слала текст и Enter, не глядя на экран. Пока в окне открыт запрос
# разрешения, Enter отвечает на него «Yes»: за 14 дней до 24.12.2026 пять запросов на rm
# исполнились так, два — в секунду пинка сторожа.
#
# Экраны в fixtures/pane-question сняты с Claude Code 2.1.354 (два — снимки сторожа 21.09.2026):
# dialog-* — вопрос открыт, calm-* — вопроса нет, calm-quote — вопрос процитирован в ответе.
#
# Стенд: свой TMUX_TMPDIR (живой tmux не зовётся), свой LOG_DIR. В окне — python под именем node:
# показывает экран из файла и пишет в журнал всё, что пришло с клавиатуры. Вызовов модели нет.
#
#   bash scripts/test_pane_question_guard.sh
# Код возврата: 0 — зелёная, 1 — красная. Дверь берётся от места пробы: мутации идут «из-копии».
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
SCREENS="$KOREN/scripts/fixtures/pane-question"
command -v tmux >/dev/null 2>&1 || { echo "ПРОБА: нет tmux — проверять нечего"; exit 1; }
source "$KOREN/scripts/lib/selftest_cases.sh"

T=$(mktemp -d)
export TMUX_TMPDIR="$T/tmux" LOG_DIR="$T/log" HARNESS_LOG_DIR="$T/log" HARNESS_PANEL_STATE="$T/panel"
export HARNESS_TASK=hr.sample PANE_ENTER_DELAY=1 PANE_CONFIRM_DELAY=0.2 PANE_SEND_NOW=0
mkdir -p "$TMUX_TMPDIR" "$T/bin" "$LOG_DIR/inbox" "$T/panel"
unset TMUX
trap 'tmux kill-server >/dev/null 2>&1; rm -rf "$T"' EXIT
ln -s "$(command -v python3)" "$T/bin/node"
# Якорь: с закрытием последней сессии сервер tmux уходит, и следующее окно с ним гонится.
tmux -f /dev/null new-session -d -s anchor sleep 3600

cat > "$T/fake.py" <<'PYEOF'
import os, sys, tty
keys, screens = sys.argv[1], sys.argv[2:]
fd = sys.stdin.fileno()
tty.setraw(fd)
def draw(path):
    text = open(path, encoding="utf-8").read().rstrip("\n").replace("\n", "\r\n")
    os.write(1, ("\x1b[2J\x1b[H" + text).encode())
draw(screens[0])
while True:
    data = os.read(fd, 4096)
    with open(keys, "ab") as f:
        f.write(data.replace(b"\r", b"<Enter>"))
    draw(screens[-1])  # второй экран: вопрос открылся, пока текст набирался
PYEOF

source "$KOREN/scripts/lib/pane.sh"
pane_pause_held() { return 1; }       # пауза живой машины пробе не указ
pane_gate_owner() { :; }

show() {  # экран [, экран после первого ввода]
    local first="$SCREENS/$1.txt" last i
    TMUX_SESSION="w-$1"
    tmux kill-session -t "=$TMUX_SESSION" 2>/dev/null
    KEYS="$T/$1.keys"; : > "$KEYS"
    tmux new-session -d -s "$TMUX_SESSION" -x 130 -y 60 \
        "$T/bin/node" "$T/fake.py" "$KEYS" "$first" "$SCREENS/${2:-$1}.txt"
    last=$(grep -v '^[[:space:]]*$' "$first" | tail -1 | sed 's/^ *//')
    for i in $(seq 600); do
        text_has "$(tmux capture-pane -p -t "=$TMUX_SESSION:" 2>/dev/null)" -F -- "$last" && return 0
        sleep 0.1
    done
    echo "СТЕНД: экран $1 не появился"; exit 1
}
typed() { sleep 0.4; cat "$KEYS"; }
held() { grep -hc 'delivery.question_open' "$LOG_DIR/доставка.jsonl" 2>/dev/null || true; }

echo "── судья экрана: все снятые экраны ──"
asks() { if pane_screen_asks < "$1"; then echo да; else echo нет; fi; }
N_OPEN=0; N_CALM=0
for f in "$SCREENS"/dialog-*.txt; do
    N_OPEN=$((N_OPEN + 1)); case_check "$(basename "$f" .txt): вопрос открыт" да "$(asks "$f")"
done
for f in "$SCREENS"/calm-*.txt; do
    N_CALM=$((N_CALM + 1)); case_check "$(basename "$f" .txt): вопроса нет" нет "$(asks "$f")"
done
sed 's/ · esc to cancel/ · esc to\n   cancel/I' "$SCREENS/dialog-helper.txt" > "$T/slim.txt"
case_check "dialog-helper: подсказка перенесена в узком окне — вопрос открыт" "да да" \
    "$(cmp -s "$T/slim.txt" "$SCREENS/dialog-helper.txt" && echo нет || echo да) $(asks "$T/slim.txt")"
# Разметка образца — начало его имени: без неё экран не судил бы ни один из двух циклов.
N_ALL=$(find "$SCREENS" -type f | wc -l)
case_check "каждый экран каталога размечен dialog- или calm- и осужден" "$N_ALL" "$((N_OPEN + N_CALM))"

echo "── открыт запрос разрешения: ни текста, ни Enter ──"
for name in dialog-rm-dangerous dialog-tall-command-80x24 dialog-helper; do
    show "$name"; before=$(held)
    rc=0; pane_kick_service "продолжай" || rc=$?
    case_check "$name: пинок сторожа отказан" 1 "$rc"
    case_check "$name: в окно не ушло ничего" "" "$(typed)"
    case_check "$name: причина названа" "вопрос на экране" "${PANE_REFUSAL%%:*}"
    case_check "$name: событие в журнале доставки" 1 "$(( $(held) - ${before:-0} ))"
done
rc=0; pane_command text "/exit" || rc=$?
case_check "команда «/exit» той же дверью: отказ, клавиш нет" "1 " "$rc $(typed)"
echo "сообщение" > "$LOG_DIR/inbox/1762000000.123456.txt"
rc=0; pane_kick_owner "Владелец написал: $LOG_DIR/inbox/1762000000.123456.txt" || rc=$?
case_check "пинок о сообщении владельца: отказ, клавиш нет" "1 " "$rc $(typed)"
case_check "сообщение владельца не помечено отданным" нет \
    "$([ -e "$LOG_DIR/kick-state/sent-1762000000.123456" ] && echo да || echo нет)"
pane_command keys Escape
case_check "клавиши по имени дверь не держит: лестница выхода жива" $'\x1b' "$(typed)"

show dialog-rm-dangerous
rc=0; pane_command keys C-c || rc=$?
case_check "C-c в открытый вопрос: отказ, клавиш нет" "1 " "$rc $(typed)"
rc=0; pane_command keys "cd '/srv' && claude" Enter || rc=$?
case_check "команда запуска в открытый вопрос: отказ, клавиш нет" "1 " "$rc $(typed)"
case_check "причина названа" "вопрос на экране" "${PANE_REFUSAL%%:*}"

echo "── агент вышел, вопрос застыл над приглашением оболочки ──"
TMUX_SESSION=w-frozen; RAN="$T/frozen.ran"
tmux new-session -d -s "$TMUX_SESSION" -x 130 -y 60 \
    "cat '$SCREENS/dialog-trust.txt'; PS1='srv> ' exec bash --norc --noprofile"
for i in $(seq 100); do
    text_has "$(tmux capture-pane -p -t "=$TMUX_SESSION:" 2>/dev/null)" -F -- 'srv>' && break; sleep 0.1
done
case_check "условие: экран читается как открытый вопрос, в окне оболочка" "да bash" \
    "$(tmux capture-pane -p -t "=$TMUX_SESSION:" > "$T/frozen.txt"; asks "$T/frozen.txt") $(pane_cmd)"
rc=0; pane_command keys "touch '$RAN'" Enter || rc=$?
for i in $(seq 30); do [ -e "$RAN" ] && break; sleep 0.1; done
case_check "команда запуска в оболочку под застывшим вопросом исполнена" "0 да" \
    "$rc $([ -e "$RAN" ] && echo да || echo нет)"

echo "── start-agent.sh --в-панель: вопрос открылся после его проверки панели ──"
# Подменный tmux один раз отвечает «в панели bash», дальше — настоящий: за это время агент встал.
start_into_pane() {  # окно; код и вывод start-agent.sh
    local real; real=$(command -v tmux)
    mkdir -p "$T/race"; rm -f "$T/race/asked"
    printf 'PROJECT_DIR="%s"\nLOG_DIR="%s"\nTMUX_SESSION="%s"\n' "$T" "$LOG_DIR" "$1" > "$T/race/install.conf"
    printf 'AGENT_START_CMD="sleep 30"\n' > "$T/race/harness.conf"
    cat > "$T/race/tmux" <<STUB
#!/usr/bin/env bash
case "\$*" in *pane_current_command*) [ -e "$T/race/asked" ] || { : > "$T/race/asked"; echo bash; exit 0; } ;; esac
exec "$real" "\$@"
STUB
    chmod +x "$T/race/tmux"
    PATH="$T/race:$PATH" TMUX_SESSION="$1" PROJECT_DIR="$T" KICK_CMD=true HARNESS_SWITCH_STATE_DIR="$T/race" \
        HARNESS_INSTALL_CONF="$T/race/install.conf" HARNESS_CONF="$T/race/harness.conf" \
        bash "$KOREN/scripts/start-agent.sh" --в-панель 2>&1
}
show dialog-rm-dangerous; rm -f "$LOG_DIR/agent-started.at"
rc=0; out=$(start_into_pane "$TMUX_SESSION") || rc=$?
case_check "start-agent.sh: условие — проверку панели прошёл" да "$([ -e "$T/race/asked" ] && echo да || echo нет)"
case_check "start-agent.sh: в открытый вопрос не ушло ничего, код отказа" "1 " "$rc $(typed)"
case_check "start-agent.sh: причина названа" да "$(text_has "$out" -F 'вопрос на экране' && echo да || echo нет)"
case_check "start-agent.sh: метки запуска нет" нет "$([ -e "$LOG_DIR/agent-started.at" ] && echo да || echo нет)"

echo "── start-agent.sh: новая сессия поднимается и без очереди нажатий ──"
# Отказ двери оставил бы пустую оболочку, а повторный запуск отвечал бы «уже есть» с кодом 0.
raise_new() {  # окно, каталог журналов; код и команда окна
    local rc=0 i
    mkdir -p "$T/new"
    printf 'PROJECT_DIR="%s"\nLOG_DIR="%s"\nTMUX_SESSION="%s"\n' "$T" "$2" "$1" > "$T/new/install.conf"
    printf 'AGENT_START_CMD="sleep 30"\n' > "$T/new/harness.conf"
    TMUX_SESSION="$1" LOG_DIR="$2" PROJECT_DIR="$T" PANE_TMUX_TIMEOUT=1 PANE_ENTER_DELAY=0.1 \
        KICK_CMD="touch $T/new/$1.kick" HARNESS_SWITCH_STATE_DIR="$T/new" \
        HARNESS_INSTALL_CONF="$T/new/install.conf" HARNESS_CONF="$T/new/harness.conf" \
        bash "$KOREN/scripts/start-agent.sh" > "$T/new/$1.out" 2>&1 || rc=$?
    for i in $(seq 50); do
        [ "$(TMUX_SESSION="=$1:" pane_cmd)" = sleep ] && [ -e "$T/new/$1.kick" ] && break; sleep 0.1
    done
    echo "$rc $(TMUX_SESSION="=$1:" pane_cmd) $([ -e "$T/new/$1.kick" ] && echo пинок || echo без-пинка)"
}
mkdir -p "$T/nolock"; : > "$T/nolock/locks"  # на месте каталога локов файл: лок не открыть и root
case_check "лок не открыть: агент запущен, пинок заказан" "0 sleep пинок" "$(raise_new w-new-nolock "$T/nolock")"
mkdir -p "$T/busy/locks/services"
exec {BUSY_FD}>>"$T/busy/locks/services/pane.lock"; flock "$BUSY_FD"
case_check "лок занят другим: агент запущен, пинок заказан" "0 sleep пинок" "$(raise_new w-new-busy "$T/busy")"
exec {BUSY_FD}>&-

echo "── вопроса нет: пинок доходит как прежде ──"
for name in calm-idle calm-quote calm-working; do
    show "$name"; before=$(held)
    rc=0; pane_kick_service "продолжай" || rc=$?
    case_check "$name: пинок дошёл, текст и один Enter" "0 продолжай<Enter>" "$rc $(typed)"
    case_check "$name: события об отказе нет" "${before:-0}" "$(held)"
done

echo "── вопрос открылся между текстом и Enter ──"
show calm-idle dialog-bash
rc=0; pane_kick_service "продолжай" || rc=$?
case_check "Enter не послан" "1 продолжай" "$rc $(typed)"

echo "── вопрос открылся перед повторным Enter пинка ──"
show dialog-rm-dangerous
rc=0; ( pane_tail_on_screen() { return 0; }; pane_confirm_kick "иголка" ) || rc=$?
case_check "повторный Enter не послан, пинок назван застрявшим" "1 " "$rc $(typed)"

echo "── своей сессии нет, жива только доживающая «-old-»: клавиш в ней нет ──"
# Голое имя после -t tmux дополняет по началу, а «*» понимает как шаблон.
show calm-idle
tmux rename-session -t "=$TMUX_SESSION:" lone-old-1766800000
foreign() {  # случай, имя сессии, дверь и её доводы
    local name="$1" rc=0; TMUX_SESSION="$2"; shift 2; : > "$KEYS"
    "$@" || rc=$?
    case_check "своей сессии нет, $name: отказ, в чужую клавиш нет" "1 " "$rc $(typed)"
}
foreign "пинок сторожа" lone pane_kick_service "продолжай"
foreign "пинок о сообщении владельца" lone pane_kick_owner "проба"
foreign "команда текстом" lone pane_command text "/exit"
foreign "C-c" lone pane_command keys C-c
foreign "отправка сразу" lone pane_send_now
foreign "Escape" lone pane_press_escape
foreign "имя-шаблон" "*" pane_kick_service "продолжай"
TMUX_SESSION=lone; rc=0; pane_tail_on_screen "shortcuts" || rc=$?
case_check "своей сессии нет: чужой экран не снят, команда чужого окна не прочитана" "2 нет" \
    "$rc $(pane_is_agent "$(pane_cmd)" && echo да || echo нет)"
for name in lone-old-1766800000 =lone-old-1766800000 =lone-old-1766800000:; do
    TMUX_SESSION="$name"; : > "$KEYS"; rc=0; pane_kick_service "продолжай" || rc=$?
    case_check "цель «$name» названа полностью: пинок доходит" "0 продолжай<Enter>" "$rc $(typed)"
done

# Не названная сессия — не «какая найдётся»: tmux по пустому -t берёт последнюю живую. «Живой» tmux здесь
# подставной и пишет клавиши в файл: настоящего сервера случаи не касаются и на неисправной двери.
echo "── сессия не названа или стенд смотрит на живой tmux: клавиш нет ──"
mkdir -p "$T/live-bin" "$T/guard-log"
cat > "$T/live-bin/tmux" <<'LIVE'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$GUARD_KEYS.calls"
case "$1" in
    display-message) case "$*" in *pane_dead*) echo 0 ;; *) echo claude ;; esac ;;
    send-keys) printf '%s\n' "$*" >> "$GUARD_KEYS" ;;
esac
LIVE
chmod +x "$T/live-bin/tmux"
guarded() {  # сессия, дверь и её доводы → «код нажатий»; окружение — у звонящего
    local session="$1" rc=0; shift
    : > "$T/guard.keys"; : > "$T/guard.keys.calls"
    ( pane_live_tmux() { readlink -f "$T/live-bin/tmux"; }
      export GUARD_KEYS="$T/guard.keys" PATH="$T/live-bin:$PATH" LOG_DIR="$T/guard-log" PANE_ENTER_DELAY=0
      TMUX_SESSION="$session"; "$@"; rc=$?
      printf '%s' "${PANE_REFUSAL:-}" > "$T/guard.why"; exit "$rc" ) >/dev/null 2>&1 || rc=$?
    echo "$rc $(grep -c . "$T/guard.keys")"
}
live_env() { unset TMUX TMUX_TMPDIR; "$@"; }
refused_rows() { grep -c 'delivery.kick_foreign' "$T/guard-log/доставка.jsonl" 2>/dev/null || true; }
unset_session() { unset HARNESS_PROBE_RUN; live_env guarded "" "$@"; }
case_check "сессия не названа: пинок сторожа отказан, клавиш нет" "1 0" "$(unset_session pane_kick_service "продолжай")"
case_check "сессия не названа: причина названа" да "$(grep -q 'сессия не названа' "$T/guard.why" && echo да || echo нет)"
# Каждый вид действия двери: до tmux не доходит ни нажатие, ни чтение экрана.
untouched() {  # имя случая, дверь и её доводы
    local name="$1" before got; shift
    before=$(refused_rows); got=$(unset_session "$@")
    case_check "сессия не названа, $name: tmux не зван, отказ в журнале" "0 да" \
        "$(grep -c . "$T/guard.keys.calls") $([ "$(refused_rows)" -gt "${before:-0}" ] && echo да || echo нет)"
    [ -n "${READS:-}" ] || case_check "сессия не названа, $name: код отказа" 1 "${got%% *}"
}
untouched "пинок о сообщении владельца" pane_kick_owner "проба"
untouched "команда текстом" pane_command text "/exit"
untouched "клавиши по имени" pane_command keys Enter
untouched "Escape" pane_press_escape
untouched "отправка сразу" pane_send_now
untouched "снимок экрана" pane_no_question
READS=1 untouched "команда панели" pane_cmd_set
in_stand() { export HARNESS_PROBE_RUN="$T"; live_env guarded agent "$@"; }
before=$(refused_rows)
case_check "стенд без подмены tmux: пинок в живую сессию отказан, клавиш нет" "1 0" "$(in_stand pane_kick_service "продолжай")"
case_check "стенд без подмены tmux: причина названа" да "$(grep -q 'стенд пробы' "$T/guard.why" && echo да || echo нет)"
case_check "стенд без подмены tmux: строка в журнале стенда" 1 "$(( $(refused_rows) - ${before:-0} ))"
case_check "стенд: свой TMUX_TMPDIR при унаследованном TMUX живой сессии — отказ" "1 0" \
    "$(export HARNESS_PROBE_RUN="$T" TMUX_TMPDIR="$T" TMUX="/tmp/tmux-$(id -u)/default,1,0"; guarded agent pane_kick_service "продолжай")"
case_check "стенд со своим сокетом: пинок проходит" "0 2" \
    "$(export HARNESS_PROBE_RUN="$T" TMUX_TMPDIR="$T"; unset TMUX; guarded agent pane_kick_service "продолжай")"
case_check "боевой вызов с названной сессией проходит" "0 2" \
    "$(unset HARNESS_PROBE_RUN; live_env guarded agent pane_kick_service "продолжай")"

echo
if [ "$CASES_FAILED" = 0 ]; then echo "SELFTEST: зелёный (случаев $CASES_PATHS)"; exit 0; fi
echo "SELFTEST: КРАСНЫЙ (случаев $CASES_PATHS, провалов $CASES_FAILED)"; exit 1
