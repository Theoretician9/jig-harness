#!/usr/bin/env bash
# Проба: сторож сессий толкает смену, когда поезд выпусков стоит.
#
# Улика 16.12.2026: после отказа 21:31 поезд 40 мин не делал нового захода —
# ход висел, cron писал «ход поезда уже идёт — этот заход ничего не делает».
# Смена не знала; сторож толкал её «работы не видно» и чужими задачами, про
# поезд — ни слова. Слово владельца 16.12: «как сделать, чтобы ты следовал
# цели самостоятельно?»
#
# Судится: train_stall_text (из ЖИВОГО файла сторожа; дверь мутаций —
# HARNESS_SESSION_WARDEN), ключ порога после загрузчика конфига, порядок:
# толчок поезда раньше пинка «работы не видно» и глушит его.
set -uo pipefail
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/selftest_cases.sh"

WARDEN="${HARNESS_SESSION_WARDEN:-$HERE/../harness/demons/session-warden.sh}"
[ -f "$WARDEN" ] || WARDEN="$HERE/../demons/session-warden.sh"
[ -f "$WARDEN" ] || { echo "ПЛОХО: сторожа нет по пути раскладки — проверять нечего"; exit 1; }
CONF="$HERE/../harness/config/harness.conf"
[ -f "$CONF" ] || CONF="$HERE/../config/harness.conf"

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"
WARDEN_TEXT="$T/warden-text.sh"; warden_text "$WARDEN" > "$WARDEN_TEXT"
FUNC="$T/func.sh"
sed -n "/^train_stall_text() {/,/^}/p" "$WARDEN_TEXT" > "$FUNC"
case_check "функция train_stall_text вынута из файла сторожа" \
    "да" "$([ -s "$FUNC" ] && echo да || echo нет)"

NOW=$(date -d '2026-12-16T22:11:00+05:00' +%s)
ev() {  # $1=время $2=событие $3=исход [$4=data JSON]
    local data="${4:-}"
    [ -n "$data" ] || data='{}'
    printf '{"v": 1, "ts": "2026-12-16T%s:00+05:00", "src": "scripts/publish.sh", "event": "%s", "outcome": "%s", "data": %s}\n' \
        "$1" "$2" "$3" "$data"
}
run() {  # $1=журнал событий $2=текстовый журнал → «текст;код»
    local out rc=0
    out=$(bash -c 'set -uo pipefail; source "$1"; shift; train_stall_text "$@"' \
        _ "$FUNC" "$1" "$2" "$NOW" 20 4242 2>&1) || rc=$?
    printf '%s;%s\n' "$out" "$rc"
}
has() { grep -qF -- "$2" <<< "$1" && echo да || echo нет; }

BUSY="ход поезда уже идёт — этот заход ничего не делает"

echo "── БОЛЬНОЙ СЛУЧАЙ 16.12: ход висит 40 мин, cron пишет «уже идёт» ──"
J="$T/hung.jsonl"; L="$T/hung.log"
ev 21:31 train.step refused '{"состояние": "красный выбор"}' > "$J"
printf 'Поезд не ушёл: красные\n%s\n%s\n' "$BUSY" "$BUSY" > "$L"
OUT=$(run "$J" "$L")
case_check "ход висит — толчок (код 0)" "0" "${OUT##*;}"
case_check "текст называет минуты простоя" "да" "$(has "$OUT" "Поезд стоит 40 мин")"
case_check "текст называет последнее событие" "да" "$(has "$OUT" "train.step")"
case_check "текст даёт команду на pid хода" "да" "$(has "$OUT" "pstree -p 4242")"
case_check "текст говорит, что ход висит" "да" "$(has "$OUT" "уже идёт")"

echo "── БОЛЬНОЙ СЛУЧАЙ: отказ 40 мин назад, после — только train.day, нового среза нет ──"
J="$T/ref.jsonl"; L="$T/ref.log"
{ ev 21:31 train.step refused '{"состояние": "красный выбор"}'
  ev 22:05 train.day ok '{"решение": "не поехал"}'; } > "$J"
printf 'Поезд не ушёл: красные слово владельца\n' > "$L"
OUT=$(run "$J" "$L")
case_check "отказ без нового train.cut — толчок" "0" "${OUT##*;}"
case_check "текст называет отказ" "да" "$(has "$OUT" "refused")"
case_check "текст называет причину отказа" "да" "$(has "$OUT" "красный выбор")"

echo "── ЗДОРОВАЯ ПОЛОВИНА: поезд едет — молчим ──"
J="$T/fresh.jsonl"; L="$T/fresh.log"
ev 22:01 train.step refused > "$J"; printf '%s\n' "$BUSY" > "$L"
case_check "ход «уже идёт», но событие 10 мин назад (< 20) — молчим" ";1" "$(run "$J" "$L")"
J="$T/cut.jsonl"; L="$T/cut.log"
{ ev 21:31 train.step refused; ev 21:40 train.cut ok; ev 21:45 train.stage ok; } > "$J"
printf 'замок 6г: шаг постановка\n' > "$L"
case_check "после отказа новый train.cut, ход не висит — молчим" ";1" "$(run "$J" "$L")"
J="$T/idle.jsonl"; L="$T/idle.log"
ev 21:00 train.day ok '{"решение": "нечего везти"}' > "$J"
printf 'Поезд: нечего везти\n' > "$L"
case_check "старое событие без отказа, ход не висит — молчим" ";1" "$(run "$J" "$L")"
case_check "журнала событий нет — молчим" ";1" "$(run "$T/nope.jsonl" "$T/nope.log")"
J="$T/busyold.jsonl"; L="$T/busyold.log"
ev 21:00 train.day ok > "$J"; printf '%s\nПоезд ушёл: v0.21.22\n' "$BUSY" > "$L"
case_check "«уже идёт» не в последней строке — ход закончился, молчим" ";1" "$(run "$J" "$L")"

echo "── ЖИВОЙ СЛУЧАЙ 17.12: train.notes refused (черновик), ход дошёл до выпуска — молчим ──"
J="$T/notes.jsonl"; L="$T/notes.log"
{ ev 20:35 train.cut ok
  ev 20:39 train.notes refused '{"путь": "черновик", "причина": "раздел пуст"}'
  ev 20:41 train.stage ok
  ev 21:34 train.step ok '{"состояние": "ворота зелёные", "тег": ""}'
  ev 21:50 train.step ok '{"состояние": "выпущен", "тег": "v0.21.24"}'
  ev 21:50 train.day ok '{"решение": "выпуск", "тег": "v0.21.24"}'; } > "$J"
printf 'Поезд ушёл: v0.21.24\n' > "$L"
case_check "отказ заметок (есть черновик) и выпуск после — молчим" ";1" "$(run "$J" "$L")"
J="$T/notesonly.jsonl"; L="$T/notesonly.log"
{ ev 21:00 train.cut ok
  ev 21:05 train.notes refused '{"путь": "черновик"}'; } > "$J"
printf 'замок 6г: шаг постановка\n' > "$L"
case_check "отказ заметок — не отказ хода, молчим" ";1" "$(run "$J" "$L")"
J="$T/shipped.jsonl"; L="$T/shipped.log"
{ ev 21:00 train.step refused '{"состояние": "красный выбор"}'
  ev 21:40 train.day ok '{"решение": "прошлый зелёный", "тег": "v0.21.21"}'; } > "$J"
printf 'Поезд ушёл: v0.21.21\n' > "$L"
case_check "отказ, затем train.day с выпуском — отказ снят, молчим" ";1" "$(run "$J" "$L")"

echo "── ЖИВОЙ СЛУЧАЙ 22.12: внутри стадии событий нет — судим по её обычной длине ──"
stage_end() { ev "$1" train.stage ok "{\"стадия\": \"$2\", \"фаза\": \"конец\", \"код\": $3, \"секунды\": $4}"; }
stage_start() { ev "$1" train.stage ok "{\"стадия\": \"$2\", \"фаза\": \"начало\"}"; }
L="$T/stage.log"; printf '%s\n' "$BUSY" > "$L"
J="$T/stage-usual.jsonl"
{ stage_end 17:28 6г 0 1520; stage_end 21:49 чек-лист 0 772; stage_start 21:50 6г; } > "$J"
case_check "6г идёт 21 мин при прежних 1520 с — молчим" ";1" "$(run "$J" "$L")"
J="$T/stage-hung.jsonl"
{ stage_end 17:28 6г 0 1520; stage_start 21:11 6г; } > "$J"
OUT=$(run "$J" "$L")
case_check "6г идёт 60 мин при прежних 1520 с — толчок" "0" "${OUT##*;}"
case_check "текст называет стадию, обычную длину и сколько идёт" "да" \
    "$(has "$OUT" "стадия «6г» идёт 60 мин, обычно до 25 мин")"
J="$T/stage-new.jsonl"
{ stage_end 17:28 6г 0 1520; stage_start 21:50 следы; } > "$J"
OUT=$(run "$J" "$L")
case_check "у стадии нет истории — общий порог, толчок на 21-й минуте" "0" "${OUT##*;}"
case_check "без истории текст говорит об этом" "да" "$(has "$OUT" "стадия «следы» идёт 21 мин, обычная длина неизвестна")"
J="$T/stage-red.jsonl"
{ stage_end 17:28 6г 1 1520; stage_start 21:50 6г; } > "$J"
OUT=$(run "$J" "$L")
case_check "красный конец стадии — не история, общий порог" "0" "${OUT##*;}"
J="$T/stage-short.jsonl"
{ stage_end 17:28 следы 0 60; stage_start 21:55 следы; } > "$J"
case_check "короткая стадия идёт 16 мин — порог не ниже общего, молчим" ";1" "$(run "$J" "$L")"
J="$T/stage-old.jsonl"
{ stage_end 10:00 6г 0 9000
  for h in 10 11 12 13 14 15 16 17 18 19; do stage_end "$h:30" 6г 0 600; done
  stage_start 21:11 6г; } > "$J"
OUT=$(run "$J" "$L")
case_check "длина старше последних 10 концов порог не держит — толчок" "0" "${OUT##*;}"

echo "── ЖИВОЙ СЛУЧАЙ 23.12: 6г и ворота идут рядом, 6г кончилась первой ──"
J="$T/stage-beside.jsonl"
{ stage_end 15:00 ворота 0 4200; stage_start 21:10 6г; stage_start 21:11 ворота; stage_end 21:47 6г 0 2200; } > "$J"
case_check "после конца 6г ворота идут 60 мин при прежних 4200 с — молчим" ";1" "$(run "$J" "$L")"
J="$T/stage-beside-hung.jsonl"
{ stage_end 15:00 ворота 0 1200; stage_start 21:10 6г; stage_start 21:11 ворота; stage_end 21:47 6г 0 2200; } > "$J"
OUT=$(run "$J" "$L")
case_check "ворота дольше полуторной обычной длины — толчок" "0" "${OUT##*;}"
case_check "текст называет открытую стадию, а не кончившуюся" "да" \
    "$(has "$OUT" "стадия «ворота» идёт 60 мин, обычно до 20 мин")"
J="$T/stage-dead.jsonl"
{ stage_end 15:00 ворота 0 4200; stage_start 21:11 ворота; ev 21:20 train.cut ok; ev 21:21 train.notes ok; } > "$J"
OUT=$(run "$J" "$L")
case_check "стадия оборванного хода новому срезу порог не держит — толчок" "0" "${OUT##*;}"
J="$T/stage-term.jsonl"
{ stage_end 15:00 ворота 0 4200; stage_start 21:11 ворота; ev 21:31 train.step ok '{"состояние": "отказ", "код": 0}'; } > "$J"
OUT=$(run "$J" "$L")
case_check "ход снят посреди ворот, итог записан — стадия закрыта, толчок" "0" "${OUT##*;}"
J="$T/stage-gates-green.jsonl"
{ stage_end 15:00 6г 0 4200; stage_start 21:11 6г; ev 21:41 train.step ok '{"состояние": "ворота зелёные", "код": null}'; } > "$J"
case_check "«ворота зелёные» — не конец хода: 6г ещё идёт, молчим" ";1" "$(run "$J" "$L")"
J="$T/stage-killed.jsonl"
{ stage_end 15:00 ворота 0 1200; stage_start 21:11 ворота; } > "$J"
OUT=$(run "$J" "$L")
case_check "процесс умер в стадии без итога — после её срока толчок" "0" "${OUT##*;}"

echo "── ЖИВОЙ СЛУЧАЙ 25.12: отказ, пропуски, затем проверка красных прошлого хода — она и есть работа ──"
reds_start() { ev "$1" train.stage ok "{\"стадия\": \"красные прошлого хода\", \"фаза\": \"начало\", \"предел_с\": $2}"; }
reds_mark() { ev "$1" train.stage ok '{"стадия": "красные прошлого хода", "фаза": "идёт"}'; }
SKIP='{"причина": "пропуск: срез не изменился", "отказ": "прошлого зелёного среза нет"}'
refused_before() {  # отказ, прошлая проверка с концом и пропуск, как в журнале случая
    ev 21:19 train.step refused '{"состояние": "красный выбор", "код": 1}'
    reds_start 21:42 2304; reds_mark 21:47; stage_end 21:54 "красные прошлого хода" 0 748
    ev 22:01 train.skip ok "$SKIP"
}
L="$T/reds.log"; printf 'Поезд: пропуск\n' > "$L"
J="$T/reds-live.jsonl"
{ refused_before; reds_start 22:03 1059; reds_mark 22:08; } > "$J"
case_check "проверка красных идёт 8 мин из 17, отметка свежая — молчим" ";1" "$(run "$J" "$L")"
printf '%s\n' "$BUSY" > "$T/reds-busy.log"
case_check "то же, когда cron пишет «уже идёт» — молчим" ";1" "$(run "$J" "$T/reds-busy.log")"
J="$T/reds-first.jsonl"
{ refused_before; reds_start 22:08 1059; } > "$J"
case_check "проверка началась 3 мин назад, отметок ещё не бывает — молчим" ";1" "$(run "$J" "$L")"
J="$T/reds-over.jsonl"
{ ev 21:19 train.step refused '{"состояние": "красный выбор", "код": 1}'
  reds_start 21:50 1059; reds_mark 21:55; reds_mark 22:05; } > "$J"
OUT=$(run "$J" "$L")
case_check "предел 17 мин вышел, конца нет — толчок" "0" "${OUT##*;}"
case_check "текст называет отказ, стадию и её предел" "да да" \
    "$(has "$OUT" "отказ без нового среза") $(has "$OUT" "стадия «красные прошлого хода» идёт 21 мин, предел 17 мин")"
J="$T/reds-silent.jsonl"
{ ev 21:19 train.step refused '{"состояние": "красный выбор", "код": 1}'
  reds_start 21:40 3501; reds_mark 21:45; } > "$J"
OUT=$(run "$J" "$L")
case_check "предел 58 мин не вышел, но отметок нет 26 мин — толчок" "0" "${OUT##*;}"
case_check "текст говорит, когда была отметка" "да" "$(has "$OUT" "последняя отметка 26 мин назад")"
J="$T/reds-ended.jsonl"
refused_before > "$J"
OUT=$(run "$J" "$L")
case_check "проверка кончилась, срез прежний (train.skip) — толчок" "0" "${OUT##*;}"
case_check "кончившаяся стадия в тексте не названа" "нет" "$(has "$OUT" "стадия «")"
J="$T/reds-before.jsonl"
{ reds_start 21:40 3501; ev 21:50 train.stage refused '{"стадия": "ворота", "фаза": "конец", "код": 1}'
  reds_mark 22:05; } > "$J"
OUT=$(run "$J" "$L")
case_check "стадия начата до отказа — отказ не снимает, толчок" "0" "${OUT##*;}"

echo "── ПРОВОДКА: ключ после загрузчика, толчок раньше пинка «работы не видно» ──"
LOADER=$(grep -n '^konf_zagruzit' "$WARDEN" | head -1 | cut -d: -f1)
KEY=$(grep -n '^TRAIN_STALL_MIN="${TRAIN_STALL_MIN:-' "$WARDEN" | head -1 | cut -d: -f1)
case_check "TRAIN_STALL_MIN берётся ПОСЛЕ konf_zagruzit" "да" \
    "$([ -n "$KEY" ] && [ -n "$LOADER" ] && [ "$KEY" -gt "$LOADER" ] && echo да || echo нет)"
case_check "ключ TRAIN_STALL_MIN есть в harness.conf" "да" \
    "$(grep -qE '^TRAIN_STALL_MIN=[0-9]+$' "$CONF" && echo да || echo нет)"
CALL=$(grep -n 'train_stall_text "' "$WARDEN" | head -1 | cut -d: -f1)
KICK=$(grep -n 'agent_prompt "Работы не видно' "$WARDEN" | head -1 | cut -d: -f1)
case_check "вызов толчка поезда стоит раньше пинка «работы не видно»" "да" \
    "$([ -n "$CALL" ] && [ -n "$KICK" ] && [ "$CALL" -lt "$KICK" ] && echo да || echo нет)"
case_check "пинок «работы не видно» глушится толчком поезда" "да" \
    "$(grep -E 'IDLE_MIN" -gt "\$SILENCE_MAX_MIN" \] && ! helpers_present && \[ "\$TRAIN_KICKED" != 1 \]; then$' "$WARDEN" >/dev/null && echo да || echo нет)"

[ "$CASES_FAILED" = 0 ] && { echo "ИТОГ: зелёный ($CASES_PATHS путей)"; exit 0; }
echo "ИТОГ: КРАСНЫЙ ($CASES_FAILED из $CASES_PATHS)"; exit 1
