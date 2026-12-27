#!/usr/bin/env bash
# shellcheck shell=bash
# Одна строка журнала сервиса: «время  текст».
#
# Определение жило в 30 файлах по одной строке и расходилось по мелочам
# (формат времени, метка, куда писать). Здесь оно одно, а отличия — переменные,
# которые вызывающий задаёт до первого say:
#
#   SAY_LOG   файл журнала. Пусто — строка идёт только в stdout.
#   SAY_TEE   непусто вместе с SAY_LOG — строка идёт и в файл, и в stdout.
#   SAY_TAG   метка сервиса. Непусто — формат «время метка: текст»
#             (время — date -Is, если SAY_DATE не задан).
#   SAY_DATE  свой формат date, например '+%Y-%m-%d %H:%M:%S'.
#
# Подключение: . "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/say.sh"
say() {
    local line
    if [ -n "${SAY_TAG:-}" ]; then
        line="$(date "${SAY_DATE:--Is}") $SAY_TAG: $*"
    else
        line="$(date "${SAY_DATE:-+%Y-%m-%d %H:%M:%S}")  $*"
    fi
    if [ -z "${SAY_LOG:-}" ]; then
        printf '%s\n' "$line"
    elif [ -n "${SAY_TEE:-}" ]; then
        printf '%s\n' "$line" | tee -a "$SAY_LOG"
    else
        printf '%s\n' "$line" >>"$SAY_LOG"
    fi
}

# bash scripts/lib/say.sh --selftest
if [ "${BASH_SOURCE[0]}" = "$0" ] && [ "${1:-}" = "--selftest" ]; then
    fail=0
    selftest_expect() { [ "$1" = "$2" ] || { echo "КРАСНО: $3: «$1» вместо «$2»"; fail=1; }; }
    d=$(mktemp -d); trap 'rm -rf "$d"' EXIT
    selftest_expect "$(say привет | sed -E 's/^[0-9-]+ [0-9:]+  //')" "привет" "stdout"
    selftest_expect "$(SAY_TAG=svc say раз | sed -E 's/^[0-9T:+-]+ //')" "svc: раз" "метка"
    # Срезка времени шаблоном не видит его формата; стоящие часы дают сверить строку целиком.
    selftest_expect "$(export TZ=UTC-5; date() { command date -d @1000000000 "$@"; }; say раз; SAY_TAG=svc say два)" \
        "$(printf '%s\n' '2001-09-09 06:46:40  раз' '2001-09-09T06:46:40+05:00 svc: два')" "формат времени"
    selftest_expect "$(SAY_TAG=svc SAY_DATE=+%Y say раз)" "$(date +%Y) svc: раз" "свой формат"
    out=$(SAY_LOG="$d/j.log" say два)
    selftest_expect "$out" "" "в файл — тишина в stdout"
    selftest_expect "$(sed -E 's/^[0-9-]+ [0-9:]+  //' "$d/j.log")" "два" "строка в файле"
    out=$(SAY_LOG="$d/t.log" SAY_TEE=1 say три)
    selftest_expect "$(printf '%s\n' "$out" | sed -E 's/^[0-9-]+ [0-9:]+  //')" "три" "tee: строка в stdout"
    selftest_expect "$(wc -l <"$d/t.log" | tr -d ' ')" "1" "tee: строка и в файле"
    [ "$fail" = 0 ] && echo "say.sh: самотест зелёный"
    exit "$fail"
fi
