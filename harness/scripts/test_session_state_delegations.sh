#!/usr/bin/env bash
# Проба строк о прежней смене в session_state.sh (С9 часть D): преемник на старте видит,
# что прежняя смена ещё дорабатывает (tmux, помощников) и какие её поручения не закончены
# или закончились, когда она уже не читала. Флаг, журнал вызовов и транскрипты СОЗДАЮТСЯ
# пробой на своём стенде (mktemp -d, свой LOG_DIR, свой AGENT_PROC_ROOT, свой каталог
# состояния панели). Дверь мутаций: SESSION_STATE_SH — путь к копии хука.
set -uo pipefail
export LC_ALL=C.UTF-8
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="${SESSION_STATE_SH:-$HERE/hooks/session_state.sh}"
[ -r "$HOOK" ] || HOOK="$HERE/../hooks/session_state.sh"
STAND=$(mktemp -d)
trap 'rm -rf "$STAND"' EXIT
PROJ="$STAND/proj"
CUR="c0000000-cur-sess"; PREV="p0000000-prev-sess"
FOLDER="$STAND/projects/${PROJ//\//-}"
mkdir -p "$PROJ" "$STAND/log" "$STAND/panel" "$STAND/proc" "$FOLDER/$PREV/subagents"
JOURNAL="$STAND/log/вызовы-агентов.jsonl"
FLAG="$STAND/panel/rotation-waits-helpers.json"

ts() { date -d "-$1 min" --iso-8601=seconds; }
launch() {  # $1 = вызов, $2 = минут назад, $3 = описание, $4 = сессия (по умолчанию прежняя)
    printf '{"v": 1, "ts": "%s", "event": "agent.launch", "outcome": "ok", "session": "%s", "data": {"вызов": "%s", "описание": "%s", "тип": "harness-worker", "модель": "opus"}}\n' \
        "$(ts "$2")" "${4:-$PREV}" "$1" "$3" >> "$JOURNAL"
    printf '{"toolUseId": "%s"}' "$1" > "$FOLDER/$PREV/subagents/agent-a$1.meta.json"
    : > "$FOLDER/$PREV/subagents/agent-a$1.jsonl"
}
put_flag() {
    now=$(date +%s)
    printf '{"сессия": "%s", "этап": "дорабатывает", "с": %s, "проверено": %s, "помощников": 3, "преемник": "%s", "tmux": "agent-old-7"}' \
        "$PREV" "$((now - 600))" "$now" "$CUR" > "$FLAG"
}

passed=0; failed=0
OUT=""
look() {
    OUT=$(cd "$PROJ" && printf '{"source": "startup", "session_id": "%s"}' "$CUR" \
          | env -u CLAUDE_CODE_SESSION_ID PROJECT_DIR="$PROJ" CLAUDE_PROJECT_DIR="$PROJ" LOG_DIR="$STAND/log" HOME="$STAND" \
            HARNESS_PANEL_STATE="$STAND/panel" AGENT_PROC_ROOT="$STAND/proc" ROTATE_SUCCESSOR=1 \
            DELEGATIONS_WAIT_SEC="${WAIT_SEC:-60}" CLAUDE_PROJECTS_DIR="$STAND/projects" SHIFT_SELF_MARK="$STAND/shift.mark" bash "$HOOK" 2>&1)
}
judge() {  # $1 = имя случая; $2 = 1 — строка обязана быть, 0 — не обязана; $3 = подстрока
    local seen=0
    grep -qF -- "$3" <<< "$OUT" && seen=1
    if [ "$seen" = "$2" ]; then
        echo "ок  · $1"; passed=$((passed + 1))
    else
        echo "ПЛОХО · $1: ждали «$3» ($2), вывод о прежней смене: «$(printf '%s' "$OUT" | grep -E 'прежн|•' | head -8)»"
        failed=$((failed + 1))
    fi
}

look
judge "флага нет — строки о живой прежней смене нет" 0 "прежняя смена жива"
judge "журнала нет — списка поручений нет" 0 "⚠ поручения прежних смен"

put_flag
for n in 1 2 3 4 5 6 7 8; do launch "toolu_d$n" "$((n * 5))" "поручение-$n"; done
launch "toolu_cur" 1 "своё-текущей" "$CUR"
: > "$FOLDER/$PREV.jsonl"
look
judge "флаг «дорабатывает» — строка о прежней смене с tmux и числом помощников" 1 \
    "прежняя смена жива: tmux agent-old-7, помощников 3"
judge "незаконченные поручения прежней — список с ⚠" 1 "⚠ поручения прежних смен"
judge "сессия из нагрузки хука: своё поручение не в списке прежних" 0 "своё-текущей"
paths=$(printf '%s\n' "$OUT" | grep -cF "$FOLDER/$PREV/subagents/agent-a")
if [ "$paths" -ge 1 ] && [ "$paths" -le 4 ]; then
    echo "ок  · список не длиннее 5 строк (заголовок + $paths поручений из 8)"; passed=$((passed + 1))
else
    echo "ПЛОХО · список не длиннее 5 строк: строк с транскриптом $paths (ждали 1–4)"; failed=$((failed + 1))
fi

judge "список собран — слов о срыве нет" 0 "не успел собраться"
WAIT_SEC=0.01 look
judge "срок вышел — сказано «список не успел собраться», а не молчание" 1 "поручения прежних смен: список не успел собраться"
judge "срыв списка не обрывает отчёт: строки ниже него на месте" 1 "автономия: "

echo "итого путей $((passed + failed)), неудач $failed"
[ "$failed" = 0 ] && [ "$passed" -gt 0 ]
