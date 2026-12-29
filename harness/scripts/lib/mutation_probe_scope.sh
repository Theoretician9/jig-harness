#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/mutation-probe.sh — чего прогон не гоняет заново: известное из кэша и мутации вне правок задачи.

# ── Кэш мутаций ────────────────────────────────────────────────────────────
# Ночной полный набор (~1520 мутаций × ~37 с) не укладывается в ночь, а почти
# все механизмы за сутки не меняются. Мутация пропускается, если ключ совпал с
# зелёным прогоном не старше MUT_CACHE_DAYS суток. Ключ — хеши файла механизма,
# каждого файла из команды доказательства (там проба), файла пробы класса D и
# самого прибора плюс текст мутации, команда и подмена: смена ЛЮБОГО из них —
# другой ключ. Соседи вне ключа (общие библиотеки, конфиги) ловятся сроком:
# каждая мутация раз в N суток гоняется по-настоящему. Дыра, найденная прогоном
# пробы, тоже кэшируется со своей причиной: повтор известной дыры ночь платила
# ~6 ч, а вердикт от кэша не меняется — дыра считается в BAD и называется.
cache_key() { # $1=файл $2=выражение $3=доказательство $4=подмена $5=путь пробы
    local -a files=("$1") words; local w hashes
    read -ra words <<< "$3"
    for w in "${words[@]}"; do [ -f "$w" ] && files+=("$w"); done
    [ -n "$5" ] && [ "$5" != "-" ] && files+=("$5")
    # Нечитаемый файл — нет ключа, а не ключ без него: иначе кэш врёт.
    hashes=$(sha256sum -- "${files[@]}" 2>/dev/null) || return 1
    printf '%s\n' "$SELF_SHA" "$2" "$3" "$4" "$5" "$hashes" | sha256sum | cut -c1-64
}

cache_put() { # $1=ключ $2=имя случая $3=причина дыры (пусто — зелёная)
    local hole="${3:-}"
    printf '%s\t%s\t%s\t%s\n' "$1" "$NOW" "${2//$'\t'/ }" "${hole//$'\t'/ }" >> "$CACHE_FILE" \
        || echo "mutation-probe: кэш не записан: $CACHE_FILE" >&2
}

# Шаг задачи сужает набор: MUT_ONLY_LINES — номера строк механизма, изменённых
# задачей (через запятую). Мутация, чьё выражение не трогает ни одной из них,
# в прогон не входит; мутация, не меняющая файл, входит (она сама дыра).
# COVERED — строки правок, которые задела хоть одна мутация: диапазон правок
# без них — дыра, даже если соседний диапазон покрыт.
SCOPED=0
COVERED=","
line_ranges() { # $1=номера через запятую; печатает «10–12,40–40»
    tr ',' '\n' <<< "$1" | sort -n -u | awk '
        NR == 1 { a = b = $1; next }
        $1 == b + 1 { b = $1; next }
        { out = out (out ? "," : "") a "–" b; a = b = $1 }
        END { print out (out ? "," : "") a "–" b }'
}

outside_task_edits() { # $1=файл $2=выражение
    [ -n "${MUT_ONLY_LINES:-}" ] || return 1
    local changed line
    changed=$(diff --unchanged-line-format= --old-line-format='%dn'$'\n' --new-line-format= \
        "$1" <(sed --sandbox "$2" "$1" 2>/dev/null)) || true
    [ -n "$changed" ] || return 1
    local outside=0
    for line in $changed; do
        case ",$MUT_ONLY_LINES," in *",$line,"*) COVERED+="$line,"; outside=1 ;; esac
    done
    return "$outside"
}

uncovered_edits() { # диапазоны MUT_ONLY_LINES, которых не задела ни одна мутация: «10–10,…»
    [ "$MUT_PARTIAL_EDIT_HOLES" = 1 ] || [ "$COVERED" = "," ] || return 0
    local range n out=""
    for range in $(line_ranges "$MUT_ONLY_LINES" | tr ',' ' '); do
        for ((n = ${range%–*}; n <= ${range#*–}; n++)); do
            case "$COVERED" in *",$n,"*) continue 2 ;; esac
        done
        out+="${out:+,}$range"
    done
    printf '%s' "$out"
}
