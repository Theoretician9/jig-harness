#!/usr/bin/env bash
#
# gates-snapshot.sh — прогон ворот по снимку коммита HEAD, фоном.
#
# Полный прогон идёт десятки минут и читает дерево, в котором работает смена:
# правка посреди прогона меняла его итог, и дерево держали нетронутым. Снимок —
# git worktree коммита HEAD: смена правит живое дерево сразу после запуска.
#
# HEAD, а не индекс: worktree строится только из коммита, и итог относится к
# sha, который можно назвать и выкатить; незакоммиченное судит pre-commit.
#
# Место — ключ GATES_SNAPSHOT_DIR (пусто — ~/gates-snapshots агента): создаётся
# самой командой, без шага от root. Не под $LOG_DIR: удержание, секрет в логах
# и журналы-диск обходят $LOG_DIR рекурсивно и судили бы файлы снимка. Не под
# /tmp: уборка /tmp сносит каталоги посреди многочасового прогона.
# Корень снимку не экспортируется через PROJECT_DIR (секреты и самотест
# сторожа нарочно читают PROJECT_DIR только из паспорта) — ворота снимка
# берут корень от собственного файла, поэтому зовутся по пути в снимке.
#
# Запуск:
#   gates-snapshot.sh [аргументы gates.sh]   # например --всё или --только "секреты|гигиена"
#   gates-snapshot.sh --ждать [аргументы]    # тот же снимок, прогон на переднем плане:
#                                            # вывод в журнал и на экран, выход — код ворот
# Журналы — в $LOG_DIR/gates-snapshots/: общая ротация берёт $LOG_DIR/*.log и обнуляла
# журнал крупного прогона (copytruncate), разбирать красное назавтра было не по чему.
# Удержание своё: последние KEEP_LOGS и всё, что моложе срока брошенного снимка.
# Печатает «снимок: <каталог>» и «журнал: <файл>»; последняя строка журнала —
# «ВОРОТА-КОНЕЦ rc=N» (N — число красных). Снимок убирается по завершении,
# брошенные (старше двух суток) — при следующем запуске.
set -euo pipefail

# shellcheck disable=SC1091
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
konf_zagruzit

# Двое суток: ночной --всё ограничен 20 часами, и каталог моложе может быть
# идущим прогоном.
KEEP_MIN=2880
KEEP_LOGS=20
RUN_LOGS="$LOG_DIR/gates-snapshots"

# Фоновая половина: идёт из копии этого файла В СНИМКЕ, чтобы правка живого
# файла посреди прогона не подменила bash недочитанный текст.
run_in_snapshot() {  # $1 = живой корень, $2 = снимок, далее — аргументы gates.sh
    local live="$1" snap="$2" rc=0 names
    shift 2
    names="$(python3 -c 'import sys, yaml
d = yaml.safe_load(open(sys.argv[1]))["живое"]
print(len(d), "—", ", ".join(x["проверка"] for x in d))' "$snap/harness/config/gates-live.yaml")" \
        || names="? — список harness/config/gates-live.yaml не прочитан"
    echo "снимок $(git -C "$snap" rev-parse HEAD) в $snap"
    echo "судит живое: $names"
    bash "$snap/scripts/gates.sh" "$@" || rc=$?
    git -C "$live" worktree remove --force "$snap" || echo "снимок не убран: $snap"
    echo "ВОРОТА-КОНЕЦ rc=$rc"
    SNAPSHOT_RC=$rc
}

# Файлы scripts/, harness/ и карточки помощников, которых в коммите нет: демон и кроны машины живут с
# ними, а ворота судят без них.
# Без этой строки красное ночного прогона выглядело поломкой проверки. Чисто — молчит.
outside_snapshot() {  # $1 = живой корень
    git -C "$1" -c core.quotepath=false status --porcelain=v1 --untracked-files=all -- scripts harness .claude/agents \
        | cut -c4- \
        | awk -F '\n' '{ n++; if (n <= 10) names = names (n > 1 ? ", " : "") $1 }
               END { if (n) printf "вне снимка: незакоммиченных файлов %d — %s%s. Ворота судят коммит без них: закоммить или верни\n", n, names, (n > 10 ? " и ещё" : "") }'
}

# Самый свежий снимок остаётся всегда: по нему смотрят, что судили последние ворота.
# Итог — в PRUNED_N и PRUNED_KB (их печатает --убрать).
prune_old() {  # $1 = живой корень, $2 = каталог снимков
    local d newest kb
    PRUNED_N=0 PRUNED_KB=0
    # Пустой каталог: ls отвечает кодом 2, а pipefail с set -e уронил бы весь прогон.
    newest="$(ls -1td -- "$2"/*/ 2>/dev/null | head -1)" || true
    for d in "$2"/*/; do
        [ "$d" = "$newest" ] && continue
        # Глоб «*/» разворачивает симлинк, а rm -rf -- "ссылка/" вычистил бы его цель.
        [ -L "${d%/}" ] && continue
        [ -n "$(find "$d" -maxdepth 0 -mmin +"$KEEP_MIN" 2>/dev/null)" ] || continue
        kb="$(du -sk -- "$d" 2>/dev/null | cut -f1)"
        git -C "$1" worktree remove --force "$d" 2>/dev/null || rm -rf -- "$d"
        [ -e "$d" ] || { PRUNED_N=$((PRUNED_N + 1)); PRUNED_KB=$((PRUNED_KB + ${kb:-0})); }
    done
    git -C "$1" worktree prune
}

prune_logs() {
    local log
    PRUNED_LOGS=0
    [ -d "$RUN_LOGS" ] || return 0
    while IFS= read -r log; do
        unlink "$log" && PRUNED_LOGS=$((PRUNED_LOGS + 1))
    done < <(find "$RUN_LOGS" -maxdepth 1 -type f -name '*.log' -printf '%T@ %p\n' | sort -rn \
             | tail -n +"$((KEEP_LOGS + 1))" | cut -d' ' -f2- \
             | while IFS= read -r log; do find "$log" -mmin +"$KEEP_MIN" 2>/dev/null; done)
}

if [ "${1:-}" = "--прогон" ]; then
    shift
    run_in_snapshot "$@"
    exit "$SNAPSHOT_RC"
fi

# shellcheck source=lib/roots.sh
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/roots.sh"
ROOT="$(project_root "$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)")"
BASE="${GATES_SNAPSHOT_DIR:-$HOME/gates-snapshots}"
case "$(readlink -m "$BASE")/" in
    "$(readlink -m "$LOG_DIR")"/*)
        echo "gates-snapshot: место снимков $BASE под \$LOG_DIR — три ворот обходят журналы и судили бы снимок" >&2
        exit 2 ;;
    /tmp/*)
        echo "gates-snapshot: место снимков $BASE под /tmp — уборка /tmp снесла бы снимок посреди прогона" >&2
        exit 2 ;;
esac
# Уборка без прогона — шаг ночной уборки диска (disk-cleanup.sh): снимки копятся и
# тогда, когда ворота не гоняются, а без прогона prune_old не звался.
if [ "${1:-}" = "--убрать" ]; then
    prune_logs
    echo "журналы снимков: убрано $PRUNED_LOGS"
    [ -d "$BASE" ] || { echo "снимки ворот: каталога $BASE нет — убирать нечего"; exit 0; }
    prune_old "$ROOT" "$BASE"
    echo "снимки ворот: убрано $PRUNED_N, $((PRUNED_KB / 1024)) МБ; осталось $(find "$BASE" -mindepth 1 -maxdepth 1 -type d | wc -l) (самый свежий — всегда)"
    exit 0
fi
WAIT=0
if [ "${1:-}" = "--ждать" ]; then
    WAIT=1
    shift
fi
mkdir -p "$BASE"
chmod 700 "$BASE"
prune_old "$ROOT" "$BASE"
mkdir -p "$RUN_LOGS"
prune_logs

SHA="$(git -C "$ROOT" rev-parse HEAD)"
LABEL="$(date +%Y%m%d-%H%M%S)-${SHA:0:8}"
SNAP="$BASE/$LABEL"
LOG="$RUN_LOGS/$LABEL.log"
git -C "$ROOT" worktree add -q --detach "$SNAP" "$SHA"
echo "снимок: $SNAP"
echo "журнал: $LOG"
OUTSIDE="$(outside_snapshot "$ROOT")" || OUTSIDE="вне снимка: git status отказал, незакоммиченное не названо"
if [ "$WAIT" = 1 ]; then
    { [ -z "$OUTSIDE" ] || printf '%s\n' "$OUTSIDE"
      bash "$SNAP/scripts/gates-snapshot.sh" --прогон "$ROOT" "$SNAP" "$@"; } 2>&1 | tee "$LOG"
    exit "${PIPESTATUS[0]}"
fi
{ [ -z "$OUTSIDE" ] || printf '%s\n' "$OUTSIDE"; } > "$LOG"
setsid nohup bash "$SNAP/scripts/gates-snapshot.sh" --прогон "$ROOT" "$SNAP" "$@" \
    >> "$LOG" 2>&1 < /dev/null &
