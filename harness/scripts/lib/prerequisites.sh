#!/usr/bin/env bash
# shellcheck shell=bash
# Судья предпосылок установки: один список (harness/config/prerequisites.txt), один суд.
#
# Установщики подключают файл через source и зовут функции; осмотр машины
# (harness/demons/server_hygiene_check.py) и обновление (scripts/update.py) запускают его командой:
#
#   prerequisites.sh [пакеты | права]    # строки «уровень<TAB>имя<TAB>слова<TAB>пакеты» о недостающем;
#                                        # всё на месте — пусто; без довода судится весь список
#
# Коды команды: 0 — список осмотрен, 2 — список не прочитан или строка в нём негодная.
# Только bash и awk: python3 — сам предпосылка, и на чистой машине его ещё нет.
# Двери: PREREQUISITES_LIST (список), PREREQUISITES_WHERE (root | своя) — чья установка судится.

_prerequisites_default_list() {  # проект: harness/config, пакет: config
    local lib dir
    lib="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
    for dir in "$lib/../../harness/config" "$lib/../../config"; do
        [ ! -r "$dir/prerequisites.txt" ] || { printf '%s' "$dir/prerequisites.txt"; return 0; }
    done
    printf '%s' "$lib/../../harness/config/prerequisites.txt"
}
PREREQUISITES_LIST="${PREREQUISITES_LIST:-$(_prerequisites_default_list)}"
PREREQUISITES_WHERE="${PREREQUISITES_WHERE:-root}"

prerequisites_rows() {  # $1 = пакеты | права | все → строки списка этой установки, поля через TAB
    [ -r "$PREREQUISITES_LIST" ] || { echo "предпосылки: нет списка $PREREQUISITES_LIST" >&2; return 2; }
    awk -F'|' -v OFS='\t' -v group="$1" -v place="$PREREQUISITES_WHERE" '
        /^[[:space:]]*(#|$)/ { next }
        function reject(why) { print "предпосылки: строка " NR " — " why > "/dev/stderr"; broken = 1 }
        NF != 7 { reject("полей " NF ", нужно 7"); next }
        {
            for (i = 1; i <= 7; i++) {
                gsub(/^[[:space:]]+|[[:space:]]+$/, "", $i)
                if ($i == "") reject("поле " i " пустое")
            }
            if ($2 != "обязательное" && $2 != "желательное") reject("неизвестный уровень «" $2 "»")
            if ($3 != "все" && $3 != "root") reject("неизвестное «где»: «" $3 "»")
            # Имена уходят в команду apt, которую установщик исполняет от root.
            count = split($6, names, /[[:space:]]+/)
            for (i = 1; i <= count; i++)
                if ($6 != "-" && names[i] !~ /^[a-z0-9][a-z0-9+.-]*$/) reject("негодное имя пакета «" names[i] "»")
            rights = ($4 == "группа" || $4 == "запись")
            if ($3 != "все" && $3 != place) next
            if ((group == "пакеты" && rights) || (group == "права" && !rights)) next
            print $1, $2, $3, $4, $5, $6, $7
        }
        END { exit broken ? 2 : 0 }' "$PREREQUISITES_LIST"
}

_prerequisites_as_agent() {  # root пишет всюду, поэтому право агента судится от его имени
    local user="${AGENT_USER:-$(id -un)}"
    if [ "$(id -un)" = "$user" ]; then "$@"; else sudo -u "$user" "$@"; fi
}

_prerequisite_judge() {  # $1 = вид, $2 = довод → 0 на месте, 1 нет, 2 вид неизвестен
    local kind="$1" arg="$2" key out
    # У cron в PATH нет sbin, а logrotate и ldconfig живут там.
    local PATH="$PATH:/usr/sbin:/sbin"
    for key in LOG_DIR HEARTBEAT_DIR PROJECT_DIR OWNER_TZ; do
        [[ "$arg" == *"\$$key"* ]] || continue
        # Паспорт места не назвал — судить нечего.
        [ -n "${!key:-}" ] || return 0
        arg="${arg//"\$$key"/${!key}}"
    done
    case "$kind" in
        программа) command -v "$arg" >/dev/null 2>&1 ;;
        мажор)
            out="$("${arg% *}" --version 2>/dev/null)" || return 1
            out="${out#v}"; out="${out%%.*}"
            [[ "$out" =~ ^[0-9]+$ ]] && [ "$out" -ge "${arg#* }" ] ;;
        модуль) python3 -c 'import importlib, sys; importlib.import_module(sys.argv[1])' "$arg" >/dev/null 2>&1 ;;
        библиотека) out="$(ldconfig -p 2>/dev/null)" || return 1; [[ "$out" == *"$arg"* ]] ;;
        кодер)
            command -v convert >/dev/null 2>&1 || return 1
            out="$(convert -list format 2>/dev/null)" || return 1
            [[ "$out" == *"$arg"* ]] ;;
        файл) [ -f "$arg" ] ;;
        группа)
            getent group "$arg" >/dev/null || return 0
            out="$(id -nG "${AGENT_USER:-$(id -un)}" 2>/dev/null)" || return 1
            [[ " $out " == *" $arg "* ]] ;;
        запись) _prerequisites_as_agent test -d "$arg" && _prerequisites_as_agent test -w "$arg" ;;
        *) echo "предпосылки: неизвестный вид «$kind»" >&2; return 2 ;;
    esac || return 1  # нет самого python3 или sudo — код 127: это «нет предпосылки», а не негодный список
}

_prerequisite_field() {  # $1 = имя, $2 = номер поля
    local rows
    rows="$(prerequisites_rows все)" || return 2
    awk -F'\t' -v name="$1" -v field="$2" '$1 == name { print $field; found = 1 } END { exit found ? 0 : 1 }' <<<"$rows" \
        || { echo "предпосылки: в списке нет «$1»" >&2; return 2; }
}

prerequisite_present() {  # $@ = имена → 0, если на месте все
    local name kind arg
    for name in "$@"; do
        kind="$(_prerequisite_field "$name" 4)" && arg="$(_prerequisite_field "$name" 5)" || return 2
        _prerequisite_judge "$kind" "$arg" || return $?
    done
}

prerequisite_packages() { _prerequisite_field "$1" 6; }  # $1 = имя → его пакеты apt

prerequisites_packages() {  # все пакеты обязательных строк, одной строкой
    local rows
    rows="$(prerequisites_rows пакеты)" || return 2
    awk -F'\t' '$2 == "обязательное" && $6 != "-" { printf "%s%s", sep, $6; sep = " " }' <<<"$rows"
}

prerequisites_missing() {  # $1 = пакеты | права | все → «уровень<TAB>имя<TAB>слова<TAB>пакеты»
    local rows name level kind arg packages purpose rc
    rows="$(prerequisites_rows "$1")" || return 2
    # Прав без root не судит ни одна строка: это не пустой список.
    [ -n "$rows" ] || [ "$1" != права ] || return 0
    [ -n "$rows" ] || { echo "предпосылки: в списке нет ни одной строки" >&2; return 2; }
    while IFS=$'\t' read -r name level _ kind arg packages purpose; do
        rc=0; _prerequisite_judge "$kind" "$arg" </dev/null || rc=$?
        [ "$rc" -lt 2 ] || return 2
        [ "$rc" = 0 ] || printf '%s\t%s\tнет предпосылки «%s» (%s %s): %s\t%s\n' \
            "$level" "$name" "$name" "$kind" "$arg" "$purpose" "$packages"
    done <<<"$rows"
}

prerequisites_missing_packages() {  # пакеты недостающих обязательных строк, одной строкой
    local missing
    missing="$(prerequisites_missing пакеты)" || return 2
    awk -F'\t' '$1 == "обязательное" && $4 != "-" { printf "%s%s", sep, $4; sep = " " }' <<<"$missing"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    set -uo pipefail
    # shellcheck source=config.sh
    source "$(dirname "$(readlink -f "$0")")/config.sh"
    konf_zagruzit
    # Установка без root держит корень у пользователя: пакетов и групп машины у неё нет.
    # Судит хозяин корня, а не его путь: путь корня назван только в config.sh.
    [ "$(stat -c %u "$(konf_koren)" 2>/dev/null)" = 0 ] || PREREQUISITES_WHERE=своя
    prerequisites_missing "${1:-все}" || exit 2
fi
