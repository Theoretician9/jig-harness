#!/usr/bin/env bash
#
# test_nightly_gates_log_dir_under_live.sh — ночной прогон ворот не пишет пробный
# LOG_DIR внутрь боевого. Улика: пробный прогон
# положил свой каталог с .jsonl под /var/log/harness, и ворота, что обходят
# LOG_DIR рекурсивно («журналы: диск» и соседи), покраснели.
#
# Стенд свой: harness.conf с LOG_DIR=<стенд>/live — это «боевой» каталог стенда;
# демон зовётся с LOG_DIR из окружения. Строго под боевым — отказ, ненулевой
# код, в боевом ничего; равен боевому (обычный ночной) и вне его — работает.
# Дверь для мутаций: NIGHTLY_GATES_UNDER_TEST.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
DAEMON="${NIGHTLY_GATES_UNDER_TEST:-$HERE/../harness/demons/nightly-gates.sh}"
[ -f "$DAEMON" ] || { echo "ПРОБА КРАСНАЯ: механизма нет ($DAEMON)"; exit 1; }

T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

total=0; failed=0
check() {  # $1 = имя случая, $2 = 0/1 (1 — выполнено), $3 = подробность при неудаче
    total=$((total + 1))
    if [ "$2" = 1 ]; then printf '  ок    %s\n' "$1"
    else printf '  ПЛОХО %s: %s\n' "$1" "$3"; failed=$((failed + 1)); fi
}

# Пробные каталоги уже есть (так было в улике): иначе запись в них падает
# сама, и «в боевом пусто» доказывало бы не отказ, а отсутствие каталога.
mkdir -p "$T/live/trial" "$T/live/trial2" "$T/live2" "$T/other" "$T/proekt/scripts" "$T/hb"
printf 'LOG_DIR="%s"\n' "$T/live" > "$T/harness.conf"
: > "$T/install.conf"

run() {  # $1 = LOG_DIR из окружения; код в RC, stderr в $T/err
    env -u HARNESS_HOME HEARTBEAT_DIR="$T/hb" LOG_DIR="$1" PROJECT_DIR="$T/proekt" \
        NIGHTLY_GATES_CMD="printf '=== итог: зелёных 1, красных 0 ===\n'" \
        HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
        bash "$DAEMON" > "$T/out" 2> "$T/err" < /dev/null
    RC=$?
}
under_rule() { grep -q 'под боевым LOG_DIR' "$T/err" && echo 1 || echo 0; }
live_files() { find "$T/live" -type f | tr '\n' ' '; }
live_empty() { [ -z "$(live_files)" ] && echo 1 || echo 0; }

# (1) БОЛЬНОЙ: пробный каталог под боевым — отказ, и в боевом пусто.
run "$T/live/trial"
check "1 БОЛЬНОЙ: под боевым — ненулевой код" "$([ "$RC" != 0 ] && echo 1 || echo 0)" "код $RC"
check "1 БОЛЬНОЙ: под боевым — строка отказа в stderr" "$(under_rule)" \
      "stderr: «$(tr '\n' ' ' < "$T/err")»"
check "1 БОЛЬНОЙ: в боевом ничего не появилось" "$(live_empty)" \
      "в боевом файлы: $(live_files)"

# (2) Под боевым через «..» — то же: сравнение по readlink -m.
run "$T/other/../live/trial2"
check "2 БОЛЬНОЙ: под боевым через «..» — отказ" \
      "$([ "$RC" != 0 ] && [ "$(under_rule)" = 1 ] && echo 1 || echo 0)" "код $RC"
check "2 БОЛЬНОЙ: в боевом ничего не появилось" "$(live_empty)" \
      "в боевом файлы: $(live_files)"

# (3) Равен боевому (обычный ночной) — работает, журнал в боевом.
run "$T/live/"
check "3 равен боевому: код 0, отказа нет" \
      "$([ "$RC" = 0 ] && [ "$(under_rule)" = 0 ] && echo 1 || echo 0)" \
      "код $RC, stderr «$(tr '\n' ' ' < "$T/err")»"
check "3 равен боевому: журнал прогона в боевом" \
      "$(ls "$T/live"/nightly-gates-*.log >/dev/null 2>&1 && echo 1 || echo 0)" "журнала нет"

# (4) Вне боевого — работает.
run "$T/other"
check "4 вне боевого: код 0, отказа нет" \
      "$([ "$RC" = 0 ] && [ "$(under_rule)" = 0 ] && echo 1 || echo 0)" \
      "код $RC, stderr «$(tr '\n' ' ' < "$T/err")»"

# (5) Соседний каталог с общим началом имени (live2) — не «под» боевым.
run "$T/live2"
check "5 live2 не под live: код 0, отказа нет" \
      "$([ "$RC" = 0 ] && [ "$(under_rule)" = 0 ] && echo 1 || echo 0)" "код $RC"

if [ "$failed" = 0 ]; then echo "ПРОБА ЗЕЛЁНАЯ: случаев $total"; exit 0; fi
echo "ПРОБА КРАСНАЯ: неудач $failed из $total"; exit 1
