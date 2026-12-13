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
#   метка жизни → метка выпуска жива? выход → бюджет → HEAD master и HEAD пакета под замком
#   очереди слияния (занят дольше 5 с — пропуск, не ожидание) → дерево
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
# Двери стенда (scripts/test_master_gates.py): MASTER_GATES_JUDGE, MASTER_GATES_HEAVY_SLOT,
# MASTER_GATES_STOP_LINE, MASTER_GATES_PREV="<тег> <sha проекта>".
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

say() { printf '%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }

alert_task() {  # $@ = доводы писателя: --resolve <ключ>
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1 || true
}

kanal() {  # $1 = текст владельцу, дальше --task <ключ>; отказ канала пишется в журнал, прогон не роняет
    if [ ! -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        say "канал: отправителя нет — владелец НЕ извещён"
        return 1
    fi
    if bash "$PROJECT_DIR/scripts/tg_send.sh" "$@" >/dev/null 2>&1; then
        say "канал: отправлено владельцу"
        return 0
    fi
    say "канал: ОТКАЗ отправки — владелец НЕ извещён (причина в $LOG_DIR/tg_failures.log)"
    return 1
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

# HEAD master и HEAD пакета читаются под замком очереди слияния: между ними очередь не вольёт.
# Дерево тоже ставится под замком; к судье замок отпущен.
exec 9> "$LOG_DIR/merge-queue.lock"
flock -w 5 9 || { say "замок очереди слияния занят — пропуск"; exit 0; }
S="$(git -C "$PROJECT_DIR" rev-parse --verify -q 'master^{commit}')" || { say "master не прочитан"; exit 0; }
PKG="$(git -C "$STARTER" rev-parse --verify -q 'HEAD^{commit}')" || { say "HEAD пакета не прочитан ($STARTER)"; exit 0; }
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
: > "$JUDGE_LOG"
OUT="$(mktemp)"
T0=$(date +%s)
CPU0="$(child_cpu_seconds)"
# Судья идёт дольше срока метки: пока он жив, метка жизни обновляется раз в 5 минут.
( exec > /dev/null 2>&1 8>&-; while sleep 300; do date -Is > "$HEARTBEAT_DIR/master-gates"; done ) &
PULSE_PID=$!
unset HARNESS_RELEASE_PID HEAVY_SLOT_HELD
JUDGE_PACKAGE_REPO="$STARTER" GATES_JOBS="${MASTER_GATES_JOBS:-2}" nice -n 19 timeout -k 60 "${MAX_MIN}m" \
    bash "$HEAVY_SLOT" -- bash "$JUDGE" --дерево "$TREE" --пакет-sha "$PKG" --журнал "$JUDGE_LOG" \
    --диапазон "$S0..$S" > "$OUT" 2>&1 < /dev/null
RC=$?
kill "$PULSE_PID" 2> /dev/null; PULSE_PID=""
WALL=$(( $(date +%s) - T0 ))
CPU="$(awk -v a="$CPU0" -v b="$(child_cpu_seconds)" 'BEGIN { printf "%.1f", b - a }')"
[ -s "$JUDGE_LOG" ] || cat "$OUT" > "$JUDGE_LOG"
rm -f "$OUT"
# Любой код, кроме 0/1, — судья не дошёл (обрыв, предел, нет файла): итога нет.
case "$RC" in 0|1) CODE="$RC" ;; *) CODE=2 ;; esac

say "$(python3 -I "$TRAIN_JOURNAL_PY" master-row "$JOURNAL" "$TREE" "$PREV_TAG" "$PREV_SHA" "$S0" "$S" "$PKG" \
    "$CODE" "$JUDGE_LOG" "$JUDGE" "$WALL" "$CPU") (код судьи $RC, ${WALL} с стены, ${CPU} цпу-с)"
date -Is > "$HEARTBEAT_DIR/master-gates"

if [ "$CODE" = 2 ]; then
    kanal "Постоянный прогон master: судья не дошёл до итога (код $RC) на $S. Журнал: $(basename "$JUDGE_LOG")" \
        --task master-gates:broken
    exit 1
fi
alert_task --resolve master-gates:broken
say "стоп-линия: $(python3 "$STOP_LINE" --источник постоянный --sha "$S" --чисто true --журнал "$JUDGE_LOG" 2>&1 | tail -1)"
exit 0
}
