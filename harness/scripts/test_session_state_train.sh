#!/usr/bin/env bash
# Проба строки «поезд» в session_state.sh: смена 07.12 полтора часа не видела, что
# поезд стоит с 06.12 04:28 (37 отказов train.day подряд). Журнал поезда СОЗДАЁТСЯ
# пробой в своём LOG_DIR. Правило считает scripts/work-queue.py по queue.yaml: оба лежат
# в стенде. Двери мутаций: SESSION_STATE_SH — копия хука, WORK_QUEUE_SCRIPT — копия счёта.
set -uo pipefail
export LC_ALL=C.UTF-8
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="${SESSION_STATE_SH:-$HERE/hooks/session_state.sh}"
[ -r "$HOOK" ] || HOOK="$HERE/../hooks/session_state.sh"
STAND=$(mktemp -d)
trap 'rm -rf "$STAND"' EXIT
mkdir -p "$STAND/proj/scripts" "$STAND/proj/harness/config" "$STAND/log"
cp "${WORK_QUEUE_SCRIPT:-$HERE/work-queue.py}" "$STAND/proj/scripts/work-queue.py"
cp -r "$HERE/lib" "$STAND/proj/scripts/lib"
TRAIN="$STAND/log/release-train.jsonl"
QUARANTINE="$STAND/quarantine.yaml"
printf 'карантин: []\n' > "$QUARANTINE"
rule() {  # $1 = порог отказов
    printf 'поезд_стоит:\n  журнал: release-train.jsonl\n  отказов: %s\n  карантин: "%s"\n  тревоги: []\n' \
        "$1" "$QUARANTINE" > "$STAND/proj/harness/config/queue.yaml"
}
rule 3

day() {  # $1 = ts, $2 = outcome, $3 = решение, $4 = причина
    printf '{"v": 1, "ts": "%s", "event": "train.day", "outcome": "%s", "data": {"решение": "%s", "причина": "%s"}}\n' \
        "$1" "$2" "$3" "$4" >> "$TRAIN"
}
passed=0; failed=0
judge() {  # $1 = имя случая; $2 = подстрока, которую ждём в строке поезда
    local out
    out=$(cd "$STAND/proj" && PROJECT_DIR="$STAND/proj" CLAUDE_PROJECT_DIR="$STAND/proj" LOG_DIR="$STAND/log" \
          HOME="$STAND" SHIFT_SELF_MARK="$STAND/shift.mark" bash "$HOOK" 2>&1 </dev/null | grep -i "поезд\|не сосчитаны")
    if printf '%s' "$out" | grep -qF -- "$2"; then
        echo "ок  · $1"; passed=$((passed + 1))
    else
        echo "ПЛОХО · $1: ждали «$2», строка поезда: «$out»"; failed=$((failed + 1))
    fi
}

judge "журнала нет" "поезд: журнала нет"
: > "$TRAIN"
judge "журнал пуст" "поезд: журнала нет"
day 2026-12-06T04:28:10+05:00 ok выпуск ""
judge "последний — выпуск" "поезд: последний выпуск 2026-12-06T04:28:10+05:00"
day 2026-12-06T05:00:00+05:00 refused "не поехал" "publish.sh: чек-лист"
day 2026-12-06T05:05:00+05:00 refused "не поехал" "publish.sh: чек-лист"
judge "два отказа — ещё не тревога" "поезд: последний выпуск 2026-12-06T04:28:10+05:00"
day 2026-12-06T05:10:00+05:00 refused "не поехал" "publish.sh: ворота"
judge "три отказа — тревога с причиной из data" \
    "⚠ ПОЕЗД СТОИТ: последний выпуск 2026-12-06T04:28:10+05:00, отказов 3, причина: publish.sh: ворота"
printf 'ОТКАЗ: причина другого хода\n' > "$STAND/log/release-train.log"
judge "причина — из записи того же хода, не из текстового журнала" "отказов 3, причина: publish.sh: ворота"
rule 5
judge "порог — из queue.yaml: три отказа при пороге 5 не тревога" "поезд: последний выпуск 2026-12-06T04:28:10+05:00"
rule 3
printf 'карантин: [\n' > "$QUARANTINE"
judge "битый карантин назван, а не сочтён пустым" "карантин не прочитан"
printf 'карантин: []\n' > "$QUARANTINE"
day 2026-12-06T05:15:00+05:00 skipped "не поехал" ""
judge "иной исход обнуляет счёт, как в порядке работы" "поезд: последний выпуск 2026-12-06T04:28:10+05:00"
for minute in 20 25 30; do
    day "2026-12-06T05:$minute:00+05:00" refused "не поехал" "publish.sh: ворота"
done
# Письма копий без ответа: строку даёт evolution-net.py проекта, хук её доносит; упал — отчёт цел.
printf 'import sys\nprint("⚠ письма копий без ответа: 2, поезд " + sys.argv[1])\n' > "$STAND/proj/scripts/evolution-net.py"
judge "письма без ответа названы на старте смены" "⚠ письма копий без ответа: 2, поезд --без-ответа"
printf 'import sys\nsys.exit("нет клона")\n' > "$STAND/proj/scripts/evolution-net.py"
judge "сети нет — отчёт старта цел" "⚠ ПОЕЗД СТОИТ"
printf 'import time\ntime.sleep(30)\n' > "$STAND/proj/scripts/evolution-net.py"
judge "счёт писем не уложился в срок — сказано словами" "⚠ письма копий не сосчитаны"
echo "итого путей $((passed + failed)), неудач $failed"
[ "$failed" = 0 ] && [ "$passed" -gt 0 ]
