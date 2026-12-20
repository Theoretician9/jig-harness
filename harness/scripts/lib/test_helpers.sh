#!/usr/bin/env bash
# shellcheck shell=bash
# Общие помощники bash-проб: дожидание условия, «да/нет» из команды, строка
# запуска для фальшивой панели. Каждый жил в 5–15 пробах побайтово или с
# отличием в одной константе; отличие — переменная, не копия.
#
# Подключение: . "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"

# wait_for ПРЕДЕЛ_С КОМАНДА… — повторять команду, пока не вернёт 0 или не выйдет
# предел; последняя попытка отдаёт её код. Шаг опроса — WAIT_FOR_STEP (0,3 с).
wait_for() {
    local end=$(( $(date +%s) + $1 )); shift
    while [ "$(date +%s)" -lt "$end" ]; do
        "$@" && return 0
        sleep "${WAIT_FOR_STEP:-0.3}"
    done
    "$@"
}

# yes_no КОМАНДА… — печатает «да» или «нет» по коду команды. YES_NO_QUIET
# непусто — вывод команды глушится, чтобы $(yes_no …) отдавал одно слово.
yes_no() {
    if [ -n "${YES_NO_QUIET:-}" ]; then
        "$@" >/dev/null 2>&1 && echo да || echo нет
    else
        "$@" && echo да || echo нет
    fi
}

# stand_pane_cmd КОМАНДА — строка для tmux: команда плюс сторож, который убивает
# сервер tmux, когда процесс пробы ушёл или стенд ($STAND, иначе $T) удалён.
# Без сторожа сервер пережил бы пробу сиротой. Имя не pane_cmd: так зовётся
# функция scripts/lib/pane.sh, и проба с обеими библиотеками молча затенила бы одну.
stand_pane_cmd() {
    printf '( { while kill -0 %s && [ -d %q ]; do sleep 2; done; s=${TMUX#*,}; kill "${s%%%%,*}"; } >/dev/null 2>&1 & ); %s' \
        "$$" "${STAND:-$T}" "$1"
}

# bash scripts/lib/test_helpers.sh --selftest
if [ "${BASH_SOURCE[0]}" = "$0" ] && [ "${1:-}" = "--selftest" ]; then
    fail=0
    selftest_expect() { [ "$1" = "$2" ] || { echo "КРАСНО: $3: «$1» вместо «$2»"; fail=1; }; }
    selftest_expect "$(yes_no true)" "да" "yes_no да"
    selftest_expect "$(yes_no false)" "нет" "yes_no нет"
    selftest_expect "$(YES_NO_QUIET=1 yes_no bash -c 'echo шум; exit 1')" "нет" "yes_no тихий"
    selftest_expect "$(yes_no bash -c 'echo шум')" "$(printf 'шум\nда')" "yes_no громкий"
    wait_for 1 true || { echo "КРАСНО: wait_for на истине"; fail=1; }
    wait_for 1 false && { echo "КРАСНО: wait_for на лжи"; fail=1; }
    t0=$(date +%s); WAIT_FOR_STEP=0.1 wait_for 1 false || true
    [ $(( $(date +%s) - t0 )) -le 2 ] || { echo "КРАСНО: wait_for пережил предел"; fail=1; }
    STAND=/nonexistent-x stand_pane_cmd "echo hi" | grep -q '/nonexistent-x' || { echo "КРАСНО: stand_pane_cmd без стенда"; fail=1; }
    T=/t-dir stand_pane_cmd "echo hi" | grep -q 'echo hi$' || { echo "КРАСНО: stand_pane_cmd без команды"; fail=1; }
    [ "$fail" = 0 ] && echo "test_helpers.sh: самотест зелёный"
    exit "$fail"
fi
