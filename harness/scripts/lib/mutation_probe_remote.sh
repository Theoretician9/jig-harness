#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/mutation-probe.sh — весь прогон одним заданием на второй сервер и срок ожидания итога.
# Только функции: звать ли runner, решает точка входа, она же подключает файл.

# Срок ожидания итога от срока демона: последний запуск пробы кончается за предел запуска,
# плюс минута. Нужна и потолку runner, и двери очереди; зажим — 1…86400 с.
# $1 — значение, когда срока нет (ручной запуск или мусор в MUTATION_DEADLINE_TS); без него
# срока нет — код 1, ничего не печатается.
mutprobe_srok_s() {
    local srok="${1:-}"
    if [ "${MUTATION_DEADLINE_TS:-}" -ge 0 ] 2>/dev/null; then
        srok=$(( MUTATION_DEADLINE_TS - $(date +%s) + ${MUTATION_RUN_TIMEOUT_S:-180} + 60 ))
    fi
    [ -n "$srok" ] || return 1
    [ "$srok" -ge 1 ] 2>/dev/null || srok=1
    [ "$srok" -le 86400 ] || srok=86400
    echo "$srok"
}

mutprobe_na_runner() { # доводы прибора; код 0 — прогон выполнен там, код в RUNNER_RC; 1 — идти местно
    case " ${RUNNER_KINDS:-} " in *" мутации "*) ;; *) return 1 ;; esac
    [ -n "${REMOTE_RUNNER:-}" ] || return 1
    case "${1:-}" in --сверить-тексты|--selftest) return 1 ;; esac
    [ "$MUTPROBE_DEPTH" -eq 0 ] 2>/dev/null || return 1
    [ -z "${MUTPROBE_REMOTE_TRIED:-}" ] || return 1
    [ -z "${HARNESS_INVARIANTS:-}" ] && [ -z "${HARNESS_PROBE_MUTATIONS:-}" ] || return 1
    local ceil
    ceil=$(mutprobe_srok_s "${MUTATION_REMOTE_CEILING_S:-14400}")
    local rtmp rc stages step_rc
    rtmp=$(mktemp -d -t harness-run-XXXXXX) || return 1
    # Кэш коробки (runner-collect кладёт его в итог) дописывается в местный: иначе
    # набранное на runner пропадало с итогом, и второй заход шёл «из кэша 0».
    keep_box_cache() { [ -s "$rtmp/итог/mutations-cache.tsv" ] || return 0
        mkdir -p "$LOG_DIR" 2>/dev/null
        cat "$rtmp/итог/mutations-cache.tsv" >> "$LOG_DIR/mutations-cache.tsv" \
            || echo "mutation-probe: кэш коробки не дописан: $LOG_DIR/mutations-cache.tsv" >&2; }
    stages=$(python3 -c '
import json, sys
print(json.dumps([{"имя": "пробы", "потолок_с": int(sys.argv[1]),
    "команда": ["env", "HARNESS_IN_CHECKS_SLICE=1", "MUTPROBE_REMOTE_TRIED=1",
                "bash", "scripts/mutation-probe.sh"] + sys.argv[2:]}], ensure_ascii=False))' "$ceil" "$@") \
        || { rm -rf "$rtmp"; return 1; }
    python3 "${MUTPROBE_REMOTE_CLIENT:-$PWD/scripts/remote-run.py}" мутации \
        --дерево "$PWD" --ступени "$stages" --итог-в "$rtmp/итог" > /dev/null
    rc=$?
    case "$rc" in
    0)  step_rc=$(python3 -c '
import json, sys
try:
    for line in open(sys.argv[1], encoding="utf-8"):
        if line.strip():
            s = json.loads(line)
            if s.get("имя") == "пробы" and isinstance(s.get("код"), int):
                print(s["код"]); break
except (OSError, ValueError):
    pass' "$rtmp/итог/ступени.jsonl" 2>/dev/null)
        if [ -z "$step_rc" ]; then
            echo "mutation-probe: итог runner неполный (нет кода ступени «пробы») — прогон локально"
            rm -rf "$rtmp"; export MUTPROBE_REMOTE_TRIED=1; return 1
        fi
        echo "mutation-probe: прогон на runner (код ступени $step_rc)"
        if [ -f "$rtmp/итог/вывод-пробы.log" ]; then
            cat "$rtmp/итог/вывод-пробы.log"
            mkdir -p "$LOG_DIR" 2>/dev/null
            grep -F '=== мутационная проба' "$rtmp/итог/вывод-пробы.log" >> "$LOG_DIR/мутации.log" 2>/dev/null
        fi
        keep_box_cache
        rm -rf "$rtmp"; RUNNER_RC="$step_rc"; return 0 ;;
    11) echo "mutation-probe: runner — предел (не дошли), локально не перегоняю"
        [ -f "$rtmp/итог/вывод-пробы.log" ] && cat "$rtmp/итог/вывод-пробы.log"
        keep_box_cache
        rm -rf "$rtmp"; RUNNER_RC=124; return 0 ;;
    *)  rm -rf "$rtmp"; export MUTPROBE_REMOTE_TRIED=1; return 1 ;;
    esac
}
