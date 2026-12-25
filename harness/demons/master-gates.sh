#!/usr/bin/env bash
#
# master-gates.sh — постоянный прогон master: судит ПРИРОСТ master судьёй поезда.
#
# Что держит. Выпуск должен ехать с master, который уже судили, а не судить его заново на
# каждый выпуск (спека поезда всегда зелёного master §5.2). Судить «прошлый выпуск..HEAD» при
# каждом срабатывании — три четверти машины: 41 прогон × 2106 с × 6 процессов в сутки. Поэтому
# судится только то, что пришло после последней судимой строки: S0..S, где S0 — sha проекта
# последней судимой строки того же прошлого выпуска, а первый прогон после выпуска — «прошлый
# выпуск..S».
#
# Что делает (cron раз в 10 минут, без доводов, MASTER_GATES=1):
#   метка жизни → метка выпуска жива? выход → бюджет → пара из метки очереди на HEAD пакета
#   без замка, а без метки — HEAD master и HEAD пакета под замком очереди слияния (занят дольше
#   5 с — пропуск, не ожидание) → дерево
#   .claude/worktrees/master-gates-* на S → судья scripts/judge-slice.sh через пул тяжёлых,
#   nice 19, GATES_JOBS=MASTER_GATES_JOBS → строка в $LOG_DIR/постоянный-прогон.jsonl →
#   стоп-линия (источник «постоянный»). Судья не дошёл (код 2) — стоп-линия не зовётся, тревога
#   master-gates:broken: «не смог проверить» и «чисто» — разные ответы.
#
# Бюджет. Сумма `секунды.цпу` строк за сутки ≥ MASTER_GATES_CPU_H × 3600 — судья не зовётся,
# строка {"отказ": "бюджет"}. Стоп по load5 не годен: на этой машине он выше 8 при обычной работе.
#
# Метку выпуска демон НЕ ставит и своих ворот не зовёт: судья один (judge-slice.sh), второй копии
# «окружения поезда» нет.
#
# Начавшийся ход поезда везёт срез, в котором S уже есть, — судья снимается: поезд судит весь
# прирост сам. Уход master вперёд суд НЕ снимает: master уходит чаще, чем суд кончается, и прирост
# не был бы судим никогда; ушедшее вперёд судит следующий прогон, от S.
#
# Двери стенда (scripts/test_master_gates.py): MASTER_GATES_JUDGE, MASTER_GATES_HEAVY_SLOT,
# MASTER_GATES_STOP_LINE, MASTER_GATES_RUNNER_CLIENT, MASTER_GATES_POLL_SEC,
# MASTER_GATES_PREV="<тег> <sha проекта>".
# Метка присмотра: master-gates (срок — HEARTBEAT_PERIODS в harness.conf).
#
# Весь скрипт — одна группа { … }: bash разбирает её целиком до исполнения, правка файла во
# время долгого прогона идущий прогон не задевает ([[editing-a-running-bash-script]]).
{ # весь скрипт в памяти до запуска
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
SCRIPTS="$HERE/../../scripts"
# shellcheck disable=SC1091
source "$SCRIPTS/lib/config.sh"
source "$SCRIPTS/lib/say.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
konf_zagruzit

# Установщик гоняет демон только затем, чтобы увидеть, что он запускается.
[ "${MASTER_GATES_PROBE_ONLY:-}" = 1 ] && exit 0
# Откат одним ключом: 0 — демон молчит, строк нет.
[ "${MASTER_GATES:-0}" = 1 ] || exit 0

: "${PROJECT_DIR:?пуст PROJECT_DIR}"
: "${LOG_DIR:?пуст LOG_DIR}"
: "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}"
STARTER="$(konf_katalog_paketa)"
JUDGE="${MASTER_GATES_JUDGE:-$SCRIPTS/judge-slice.sh}"
HEAVY_SLOT="${MASTER_GATES_HEAVY_SLOT:-$SCRIPTS/heavy-slot.sh}"
STOP_LINE="${MASTER_GATES_STOP_LINE:-$SCRIPTS/stop-line.py}"
TRAIN_JOURNAL_PY="$SCRIPTS/lib/train_journal.py"
JOURNAL="$LOG_DIR/постоянный-прогон.jsonl"
JUDGE_LOG="$LOG_DIR/master-gates-last.log"
CPU_SEC=$(( ${MASTER_GATES_CPU_H:-24} * 3600 ))
MAX_MIN="${MASTER_GATES_MAX_MIN:-360}"

alert_task() {  # $@ = доводы писателя: --resolve <ключ>
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1 || true
}

kanal() {  # $1 = текст владельцу, дальше --task <ключ>; отказ канала пишется в журнал, прогон не роняет
    if [ ! -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        say "канал: отправителя нет — владелец НЕ извещён"
        return 1
    fi
    if HARNESS_SENDER=harness/demons/master-gates.sh bash "$PROJECT_DIR/scripts/tg_send.sh" "$@" >/dev/null 2>&1; then
        say "канал: дверь приняла весть"
        return 0
    fi
    say "канал: ОТКАЗ отправки — владелец НЕ извещён (причина в $LOG_DIR/tg_failures.log)"
    return 1
}

train_covers() {  # идёт выпуск, и срез незаконченного хода поезда содержит S
    local cut
    release_mark_owner > /dev/null 2>&1 || return 1
    cut="$(grep -E '"event": "train\.(cut|day)"' "$LOG_DIR/release-train.jsonl" 2> /dev/null | tail -1 \
        | sed -nE '/"train\.cut"/s/.*"срез_проекта": "([0-9a-f]{40})".*/\1/p')"
    [ -n "$cut" ] && git -C "$PROJECT_DIR" merge-base --is-ancestor "$S" "$cut" 2> /dev/null
}

cancel_runner_run() {  # снять на runner прогон убитого клиента; код — последней уборки
    # Код 3 — прогон ещё ждёт места, снимать там нечего: повторять, пока место не взято или ожидание не вышло.
    local rc deadline=$(( SECONDS + ${RUNNER_WAIT_SEC:-120} + 2 * ${MASTER_GATES_POLL_SEC:-60} ))
    while :; do
        python3 -I "${MASTER_GATES_RUNNER_CLIENT:-$SCRIPTS/remote-run.py}" сироты > /dev/null 2>&1 < /dev/null
        rc=$?
        [ "$rc" = 3 ] && [ "$SECONDS" -lt "$deadline" ] || return "$rc"
        date -Is > "$HEARTBEAT_DIR/master-gates"
        sleep "${MASTER_GATES_POLL_SEC:-60}"
    done
}

child_cpu_seconds() {  # процессорное время ЗАВЕРШЁННЫХ детей этой оболочки (cutime + cstime)
    local tick; tick="$(getconf CLK_TCK)"
    sed 's/^.*) //' "/proc/$$/stat" | awk -v t="$tick" '{ printf "%.1f", ($14 + $15) / t }'
}

mkdir -p "$LOG_DIR" "$HEARTBEAT_DIR"
# Один экземпляр: второй запуск при идущем прогоне выходит сразу. Замок держат и дети (судья).
exec 8> "$LOG_DIR/master-gates.lock"
flock -n 8 || exit 0
date -Is > "$HEARTBEAT_DIR/master-gates"

# Идут ворота выпуска — не отнимать у них машину.
# shellcheck disable=SC1091
source "$SCRIPTS/lib/release_mark.sh"
release_mark_owner > /dev/null 2>&1 && { say "метка выпуска жива — пропуск"; exit 0; }

if [ -n "${MASTER_GATES_PREV:-}" ]; then
    read -r PREV_TAG PREV_SHA <<< "$MASTER_GATES_PREV"
else
    FOUND="$(python3 -I "$TRAIN_JOURNAL_PY" previous "$LOG_DIR/release-train.jsonl" "$PROJECT_DIR" \
        "${PUBLIC_BUILD_DIR:-}" "${PUBLIC_REMOTE:-}" "${PUBLIC_BRANCH:-}")" || FOUND=""
    IFS='|' read -r PREV_TAG PREV_SHA _ <<< "$FOUND"
fi
if [ -z "${PREV_TAG:-}" ] || [ -z "${PREV_SHA:-}" ]; then
    say "прошлого выпуска нет — судить прирост не от чего"
    exit 0
fi

# Пара S/PKG: метка очереди на HEAD пакета называет коммит проекта, из которого очередь сделала
# этот пакет, — пара целая без замка (train_journal.queue_pair), а очередь держит замок десятки
# минут, и демон пропускал ход. Метки нет — HEAD master и HEAD пакета читаются под замком очереди
# слияния: между ними очередь не вольёт. Дерево тоже ставится под замком; к судье замок отпущен.
QUEUE_PAIR="$(python3 -I "$TRAIN_JOURNAL_PY" queue-pair "$PROJECT_DIR" "$STARTER" 2> /dev/null)" || QUEUE_PAIR=""
QUEUE_LOCK="$(python3 -I "$SCRIPTS/lib/queue_lock.py" path "$LOG_DIR" 2>&1)" && [ -n "$QUEUE_LOCK" ] \
    || { say "путь замка очереди не получен: ${QUEUE_LOCK:-пустой ответ}"; exit 1; }
exec 9>> "$QUEUE_LOCK"
[ -n "$QUEUE_PAIR" ] || flock -w 5 9 || { say "замок очереди слияния занят — пропуск"; exit 0; }
read -r S PKG _ <<< "$QUEUE_PAIR"
[ -n "${S:-}" ] || S="$(git -C "$PROJECT_DIR" rev-parse --verify -q 'master^{commit}')" || { say "master не прочитан"; exit 0; }
[ -n "${PKG:-}" ] || PKG="$(git -C "$STARTER" rev-parse --verify -q 'HEAD^{commit}')" || { say "HEAD пакета не прочитан ($STARTER)"; exit 0; }
S0="$(python3 -I "$TRAIN_JOURNAL_PY" judged-from "$JOURNAL" "$PROJECT_DIR" "$PREV_SHA" "$S")"
if [ "$S0" = "$S" ]; then
    exit 0
fi

CPU_DAY="$(python3 -I "$TRAIN_JOURNAL_PY" cpu-today "$JOURNAL")"
if awk -v u="$CPU_DAY" -v m="$CPU_SEC" 'BEGIN { exit !(u >= m) }'; then
    # Отказ не плодится строками каждые 10 минут на одном и том же S.
    if ! python3 -I "$TRAIN_JOURNAL_PY" last-refusal "$JOURNAL" "$S"; then
        python3 -I "$TRAIN_JOURNAL_PY" refusal-row "$JOURNAL" "$S" бюджет
    fi
    say "бюджет: за сутки ${CPU_DAY} цпу-с ≥ $CPU_SEC — судья не зовётся"
    exit 0
fi

harness_run master-gates
mkdir -p "$PROJECT_DIR/.claude/worktrees"
TREE="$(mktemp -d "$PROJECT_DIR/.claude/worktrees/master-gates-XXXXXX")"
cleanup() {
    [ -n "${PULSE_PID:-}" ] && kill "$PULSE_PID" 2> /dev/null
    git -C "$PROJECT_DIR" worktree remove --force "$TREE" > /dev/null 2>&1 || rmdir "$TREE" 2> /dev/null
    git -C "$PROJECT_DIR" worktree prune > /dev/null 2>&1
}
trap 'rc=$?; cleanup; harness_run_end "$rc"' EXIT
git -C "$PROJECT_DIR" worktree add -q --detach "$TREE" "$S" || { say "дерево на $S не создано"; exit 1; }
exec 9>&-

say "судья: $S0..$S, пакет $PKG"
# Тяжёлые пробы задетых предметов (очередь их только называет, поезд не гонит) — имена в файл ДО суда:
# обрыв, предел или выпуск список не теряют, его снимает только дошедшая ступень (heavy_stage).
HEAVY_LIST="$LOG_DIR/master-gates-тяжёлые.txt"
FOUND="$(python3 -I "$TREE/scripts/select-checks.py" --корень "$TREE" --поезд --тяжёлые-предметы --имена \
    --диапазон "$S0..$S" 2> /dev/null)" || { FOUND=""; say "тяжёлые: выбор не получен"; }
[ -z "$FOUND" ] || { touch "$HEAVY_LIST"; tr '|' '\n' <<< "$FOUND" | sort -u -o "$HEAVY_LIST" - "$HEAVY_LIST"; }
# Судья — отдельный процесс, а konf_zagruzit ключи не экспортирует: без признака в среде judge-slice.sh
# судит выбор здесь при любом RUNNER_KINDS. Слово «master» даёт ему признак «ворота» — выбор уходит на runner.
case " ${RUNNER_KINDS:-} " in
    *" master "*) export RUNNER_KINDS="ворота ${RUNNER_KINDS}"; say "постоянный прогон: выбор среза — на runner" ;;
esac
: > "$JUDGE_LOG"
OUT="$(mktemp)"
T0=$(date +%s)
CPU0="$(child_cpu_seconds)"
TAKEN_FILE="$(mktemp)"
# Судья идёт дольше срока метки: пока он жив, метка жизни обновляется. Тот же круг снимает судью, чей
# прирост взял поезд: сигнал — его timeout (pid в TAKEN_FILE), тот гасит всю группу.
( exec > /dev/null 2>&1 8>&-
  while sleep "${MASTER_GATES_POLL_SEC:-60}"; do
      date -Is > "$HEARTBEAT_DIR/master-gates"
      read -r _ judge_pid < "$TAKEN_FILE" && train_covers && { touch "$TAKEN_FILE.поезд"; kill -TERM "$judge_pid"; exit; }
  done ) &
PULSE_PID=$!
unset HARNESS_RELEASE_PID HEAVY_SLOT_HELD
# Предел MAX_MIN — внутри места пула: очередь за местом его не съедает, ожидание — своей строкой.
# Предел MAX_MIN и есть предел зависания судьи, поэтому потолок выбора и предел одной проверки
# ему — сигнал, а не обрыв (слово владельца 15.12; 20.12 оба обрывали работающий прогон под nice 19).
JUDGE_PACKAGE_REPO="$STARTER" GATES_JOBS="${MASTER_GATES_JOBS:-2}" JUDGE_CEILING_SIGNAL=1 GATES_CHECK_TIMEOUT_SEC=0 \
    nice -n 19 bash "$HEAVY_SLOT" -- bash -c 'echo "$(date +%s) $$" > "$0"; exec "$@"' "$TAKEN_FILE" \
    timeout -k 60 "${MAX_MIN}m" bash "$JUDGE" --дерево "$TREE" --пакет-sha "$PKG" --журнал "$JUDGE_LOG" \
    --диапазон "$S0..$S" > "$OUT" 2>&1 < /dev/null
RC=$?
kill "$PULSE_PID" 2> /dev/null; PULSE_PID=""
END=$(date +%s)
WALL=$(( END - T0 ))
read -r TAKEN _ < "$TAKEN_FILE"; rm -f "$TAKEN_FILE"
CUT_BY_TRAIN=""
[ -e "$TAKEN_FILE.поезд" ] && { rm -f "$TAKEN_FILE.поезд"; CUT_BY_TRAIN=1; }
# Код 0 или 1 — судья кончил раньше сигнала: готовый вердикт идёт в строку, как обычно.
if [ -n "$CUT_BY_TRAIN" ] && [ "$RC" -gt 1 ]; then
    rm -f "$OUT"
    say "судья снят через ${WALL} с: поезд везёт срез, в котором $S уже есть"
    # Убитый клиент оставил свой прогон на runner сиротой — снять сейчас, ради этого судья и снят.
    cancel_runner_run
    say "прогон на runner: отмена — код $?"
    exit 0
fi
[ -n "$TAKEN" ] || TAKEN=$END
say "место пула: ожидание места $(( TAKEN - T0 )) с, работа $(( END - TAKEN )) с"
CPU="$(awk -v a="$CPU0" -v b="$(child_cpu_seconds)" 'BEGIN { printf "%.1f", b - a }')"
[ -s "$JUDGE_LOG" ] || cat "$OUT" > "$JUDGE_LOG"
# Уход выбора с runner сюда — не молча: причину судья пишет в свой вывод, а он здесь не сохраняется.
grep -E '^(runner недоступен|выбор среза — здесь|потолок runner)' "$OUT" | while IFS= read -r line; do say "$line"; done
rm -f "$OUT"
# Любой код, кроме 0/1, — судья не дошёл (обрыв, предел, нет файла): итога нет.
case "$RC" in 0|1) CODE="$RC" ;; *) CODE=2 ;; esac

say "$(python3 -I "$TRAIN_JOURNAL_PY" master-row "$JOURNAL" "$TREE" "$PREV_TAG" "$PREV_SHA" "$S0" "$S" "$PKG" \
    "$CODE" "$JUDGE_LOG" "$JUDGE" "$WALL" "$CPU") (код судьи $RC, ${WALL} с стены, ${CPU} цпу-с)"
date -Is > "$HEARTBEAT_DIR/master-gates"

if [ "$CODE" = 2 ]; then
    kanal "Постоянный прогон master: судья не дошёл до итога (код $RC) на $S. Журнал: $(basename "$JUDGE_LOG")" \
        --вид служебное --task master-gates:broken
    exit 1
fi
alert_task --resolve master-gates:broken
say "стоп-линия: $(python3 "$STOP_LINE" --источник постоянный --sha "$S" --чисто true --журнал "$JUDGE_LOG" 2>&1 | tail -1)"

# Замок 6г на том же пакете — заранее: поезд берёт итог из этой же строки и стенд не строит заново.
# Через пул тяжёлых и nice, как судья; метка жизни бьётся, пока идёт. Красная и непокрытая строки — без 6г.
TYPICAL="${MASTER_GATES_TYPICAL:-$SCRIPTS/publish.sh}"
typical_wanted() {  # 6г гнать: срез всё ещё S (пара метки, без метки — master), пакет этого выпуска 6г не судим, выпуска нет
    local now
    now="$(python3 -I "$TRAIN_JOURNAL_PY" queue-pair "$PROJECT_DIR" "$STARTER" 2> /dev/null)" && now="${now%% *}" \
        || now="$(git -C "$PROJECT_DIR" rev-parse --verify -q 'master^{commit}')"
    [ "$now" = "$S" ] || { say "замок 6г: master ушёл от $S — пропуск"; return 1; }
    if python3 -I "$TRAIN_JOURNAL_PY" typical-judged "$JOURNAL" "$PREV_TAG" "$PKG"; then
        say "замок 6г: пакет $PKG этого выпуска уже судим — пропуск"; return 1
    fi
    release_mark_owner > /dev/null 2>&1 && { say "замок 6г: метка выпуска встала — пропуск"; return 1; }
    return 0
}
if python3 -I "$TRAIN_JOURNAL_PY" typical-due "$JOURNAL" "$S" && typical_wanted; then
    ( exec > /dev/null 2>&1 8>&-; while sleep 300; do date -Is > "$HEARTBEAT_DIR/master-gates"; done ) &
    PULSE_PID=$!
    OUT="$(mktemp)"
    T0=$(date +%s)
    CPU0="$(child_cpu_seconds)"
    GATES_JOBS="${MASTER_GATES_JOBS:-2}" nice -n 19 timeout -k 60 "${MAX_MIN}m" \
        bash "$HEAVY_SLOT" -- bash "$TYPICAL" --типовая-копия "$PKG" > "$OUT" 2>&1 < /dev/null
    RC=$?
    kill "$PULSE_PID" 2> /dev/null; PULSE_PID=""
    CPU6="$(awk -v a="$CPU0" -v b="$(child_cpu_seconds)" 'BEGIN { printf "%.1f", b - a }')"
    python3 -I "$TRAIN_JOURNAL_PY" add-cpu "$JOURNAL" "$S" "$CPU6"
    KEY="$(sed -n 's/^замок 6г · ключ //p' "$OUT" | tail -1)"
    # Код 10 (runner недоступен), код 11 (потолок runner), обрыв и предел — итога 6г нет: поля нет, поезд погонит сам.
    if [ "$RC" -le 1 ] && [ -n "$KEY" ] \
        && python3 -I "$TRAIN_JOURNAL_PY" typical-row "$JOURNAL" "$S" "$RC" "$KEY" "$(tail -c 4000 "$OUT")"; then
        say "замок 6г: код $RC за $(( $(date +%s) - T0 )) с, итог в строке $S"
    else
        say "замок 6г: итога нет (код $RC) — поле не записано"
    fi
    rm -f "$OUT"
    date -Is > "$HEARTBEAT_DIR/master-gates"
fi

heavy_stage() {  # тяжёлые пробы из HEAVY_LIST — после всего обычного; выпуск идёт — до следующего прогона
    local names log="$LOG_DIR/master-gates-heavy-last.log" rc
    names="$(paste -sd'|' "$HEAVY_LIST" 2> /dev/null)"
    [ -n "$names" ] || return 0
    release_mark_owner > /dev/null 2>&1 && { say "тяжёлые: идёт выпуск — отложены до следующего прогона: $names"; return 0; }
    ( exec > /dev/null 2>&1 8>&-; while sleep 300; do date -Is > "$HEARTBEAT_DIR/master-gates"; done ) &
    PULSE_PID=$!
    : > "$log"
    CPU0="$(child_cpu_seconds)"
    # HARNESS_GATES_JOBS доходит до коробки runner: начавшийся позже выпуск делит её с малым числом потоков.
    JUDGE_PACKAGE_REPO="$STARTER" GATES_JOBS="${MASTER_GATES_JOBS:-2}" HARNESS_GATES_JOBS="${MASTER_GATES_JOBS:-2}" \
        nice -n 19 bash "$HEAVY_SLOT" -- timeout -k 60 "${MAX_MIN}m" bash "$JUDGE" --дерево "$TREE" \
        --пакет-sha "$PKG" --журнал "$log" --диапазон "$S0..$S" --имена "$names" --всё > /dev/null 2>&1 < /dev/null
    rc=$?
    kill "$PULSE_PID" 2> /dev/null; PULSE_PID=""
    python3 -I "$TRAIN_JOURNAL_PY" add-cpu "$JOURNAL" "$S" \
        "$(awk -v a="$CPU0" -v b="$(child_cpu_seconds)" 'BEGIN { printf "%.1f", b - a }')" цпу_тяжёлых
    case "$rc" in 0|1) ;; *) say "тяжёлые: судья не дошёл (код $rc) — список остаётся: $names"; return 0 ;; esac
    rm -f "$HEAVY_LIST"
    say "тяжёлые: код $rc; $(python3 "$STOP_LINE" --источник тяжёлые --sha "$S" --чисто true --журнал "$log" 2>&1 | tail -1)"
}
heavy_stage
exit 0
}
