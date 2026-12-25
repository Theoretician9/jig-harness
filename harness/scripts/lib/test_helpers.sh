#!/usr/bin/env bash
# shellcheck shell=bash
# Общие помощники bash-проб: дожидание условия, «да/нет» из команды, строка
# запуска для фальшивой панели, текст разрезанного демона целиком. Каждый жил в 5–15 пробах побайтово или с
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

# demon_text ТОЧКА_ВХОДА — текст разрезанного файла (сторож сессий, диспетчер канала, дверь выпуска)
# целиком: части lib/warden_*.sh, lib/dispatcher_*.sh и lib/publish_*.sh раскрыты на месте своих source, порядок строк —
# порядок исполнения. Для проб, которые вырезают из него функции или ищут в нём строки. Каталог
# скриптов ищется так же, как его ищет сама точка входа: копия дерева судит свои части.
demon_text() {
    local here lib; here="$(dirname "$(readlink -f "$1")")"
    for lib in "$here/lib" "$here/../../scripts/lib" "$here/../scripts/lib"; do
        [ ! -d "$lib" ] || break
    done
    awk -v lib="$lib" '
        /^ *source "[$](HARNESS_SCRIPTS|SCRIPTS_REAL)\/lib\/(warden|dispatcher|publish)_[a-z_]+[.]sh"$/ {
            part = $0; sub(/^.*\//, "", part); sub(/"$/, "", part)
            while ((getline line < (lib "/" part)) > 0) print line
            next
        }
        { print }' "$1"
}
warden_text() { demon_text "$@"; }   # под этим именем текст сторожа зовут его пробы

# shell_library [ФАЙЛ…] — функции верхнего уровня и константы-литералы текста: их проба подключает через
# source, а верхний код не исполняет. Функция в одну строку закрыта на ней же: без этого правила за ней
# уезжал бы весь код до ближайшей «}» — у двери выпуска это сам ход публикации.
shell_library() {
    awk '
        /^[A-Za-z_][A-Za-z0-9_]*=[^$`(]*$/ && !on { print; next }
        !on && /^[^[:space:]#][^[:space:]]*\(\) *\{ [^#].*; *\}[[:space:]]*(#.*)?$/ { print; next }
        /^[^[:space:]#][^[:space:]]*\(\) *\{/ { on = 1 }
        on { print }
        on && /^}$/ { on = 0 }' "$@"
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
    d=$(mktemp -d); mkdir -p "$d/pkg/demons" "$d/pkg/scripts/lib" "$d/proj/harness/demons" "$d/proj/scripts/lib"
    for f in pkg/demons/w.sh proj/harness/demons/w.sh; do
        printf '%s\n' вход '    source "$HARNESS_SCRIPTS/lib/warden_a.sh"' выход > "$d/$f"
    done
    for f in pkg proj; do echo "часть $f" > "$d/$f/scripts/lib/warden_a.sh"; done
    selftest_expect "$(warden_text "$d/pkg/demons/w.sh")" "$(printf 'вход\nчасть pkg\nвыход')" "warden_text: пакет"
    selftest_expect "$(warden_text "$d/proj/harness/demons/w.sh")" "$(printf 'вход\nчасть proj\nвыход')" "warden_text: проект"
    printf '%s\n' вход 'source "$HARNESS_SCRIPTS/lib/dispatcher_a.sh"' выход > "$d/proj/scripts/t.sh"
    echo "часть канала" > "$d/proj/scripts/lib/dispatcher_a.sh"
    selftest_expect "$(demon_text "$d/proj/scripts/t.sh")" "$(printf 'вход\nчасть канала\nвыход')" "demon_text: диспетчер"
    printf '%s\n' вход 'source "$SCRIPTS_REAL/lib/publish_a.sh"' выход > "$d/proj/scripts/p.sh"
    echo "часть выпуска" > "$d/proj/scripts/lib/publish_a.sh"
    selftest_expect "$(demon_text "$d/proj/scripts/p.sh")" "$(printf 'вход\nчасть выпуска\nвыход')" "demon_text: дверь выпуска"
    printf '%s\n' 'A=1' 'one() { echo "$1"; }' 'echo ВЕРХ' 'two() { echo "$2"; } # $1=имя' 'echo ВЕРХ' \
        'many() { # $1=имя; }' '    echo "$1"' '}' 'echo ВЕРХ' > "$d/lib"
    selftest_expect "$(shell_library "$d/lib")" "$(grep -v ВЕРХ "$d/lib")" "shell_library: верхний код за однострочной функцией не берётся"
    rm -rf "$d"
    [ "$fail" = 0 ] && echo "test_helpers.sh: самотест зелёный"
    exit "$fail"
fi
