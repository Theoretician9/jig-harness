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
case_check "экраны на месте: открытых 20, спокойных 8" "20 8" "$N_OPEN $N_CALM"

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

echo
if [ "$CASES_FAILED" = 0 ]; then echo "SELFTEST: зелёный (случаев $CASES_PATHS)"; exit 0; fi
echo "SELFTEST: КРАСНЫЙ (случаев $CASES_PATHS, провалов $CASES_FAILED)"; exit 1
