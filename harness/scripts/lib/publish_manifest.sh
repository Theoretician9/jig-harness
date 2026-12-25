#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — манифест слоя 1: смена личности и стандартов в выпуске.
# Только функции: доводы, замки хода, самотест и порядок стадий — в точке входа, она же подключает файл.

# ── Манифест слоя 1: что в выпуске личность и стандарты ────────────────────
# Эталон личности печатает root-скрипт self-seal по ЭТОМУ манифесту, поэтому
# манифест пишется тут, на выпуске, а не в момент печати. Слой 2 (instance.yaml)
# в манифест не входит: он у каждой установки свой. Прошлый манифест читается
# ДО записи нового — он может лежать там же, куда пишем.
# Строка, различная в старом и новом, — файл изменён, добавлен или удалён.
# $1=прошлый манифест (текст), $2=новый (текст).
сказать_смену_слоя1() {
    local changed
    changed="$(printf '%s\n%s\n' "$1" "$2" | grep . | LC_ALL=C sort | uniq -u \
        | sed 's/^[0-9a-f]\{64\}  //' | LC_ALL=C sort -u | paste -sd, | sed 's/,/, /g')"
    [ -z "$changed" ] || say "меняются личность/стандарты: $changed"
}

# Дверь для запроса согласия (ask-consent.py): считает и пишет манифест в пакет.
# Выпуск его не использует — манифест публичной сборки пишет build-public.py.
# $1=пакет, $2=прошлый манифест (нет файла — прошлого нет, названы все файлы).
layer1_sums() { # $1=каталог self → строки sha256sum слоя 1
    (cd "$1" && find . -type f ! -path ./MANIFEST.sha256 ! -path ./instance.yaml -printf '%P\n' \
        | LC_ALL=C sort | xargs -d '\n' -r sha256sum)
}

manifest_sloya1() {
    local self="$1/harness/self" prev="$2" old="" new
    [ -d "$self" ] || { say "ОТКАЗ: у пакета нет каталога $self"; return 1; }
    [ -f "$prev" ] && old="$(LC_ALL=C sort "$prev")"
    new="$(layer1_sums "$self")"
    [ -n "$new" ] || { say "ОТКАЗ: в $self нет файлов слоя 1"; return 1; }
    printf '%s\n' "$new" > "$self/.MANIFEST.sha256.new" && mv -f "$self/.MANIFEST.sha256.new" "$self/MANIFEST.sha256" \
        || { say "ОТКАЗ: манифест слоя 1 не записан в $self"; return 1; }
    сказать_смену_слоя1 "$old" "$new"
    return 0
}

# Срез поезда: слой 1 читается из коммита среза. Манифест в пакет не пишется — манифест
# пакета описывает его рабочее дерево (его сверяет check-self-manifest.py), а не срез.
# $1=пакет, $2=прошлый манифест, $3=sha среза.
manifest_sloya1_srez() {
    local view old="" new=""
    view=$(mktemp -d) || { say "ОТКАЗ: временный каталог среза не создан"; return 1; }
    if git -C "$1" archive "$3" harness/self 2>/dev/null | tar -x -C "$view" 2>/dev/null; then
        new="$(layer1_sums "$view/harness/self")"
    fi
    rm -rf "$view"
    [ -n "$new" ] || { say "ОТКАЗ: в срезе ${3:0:12} пакета нет файлов слоя 1"; return 1; }
    [ -f "$2" ] && old="$(LC_ALL=C sort "$2")"
    сказать_смену_слоя1 "$old" "$new"
}
