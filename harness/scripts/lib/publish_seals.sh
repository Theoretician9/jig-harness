#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — замки сборки: секреты, обезличивание, чистота, версия.
# Только функции: доводы, замки хода и порядок стадий — в точке входа, она же подключает файл.

# ── Замки сборки одним носителем: их зовут и бой, и чек-лист выпуска ─────────
# Каждый печатает свою строку (зелёную или «ОТКАЗ: …» с подробностями) и отвечает 0/1.
lock_secrets() { # $1=сборка
    local vyvod
    if ! vyvod=$(bash "$SCRIPTS_REAL/check-secrets.sh" "$1" 2>&1); then
        say "ОТКАЗ: в сборке похожее на секрет — публикация отменена"
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
    say "замок 5 · секретов в сборке нет"
}

# Прошлые секции CHANGELOG опубликованы до замка имён копий сети: обезличить их до
# суда тем же кодом, что и version.py --оформить, иначе замок 6 отказывает по старой истории.
anonymize_changelog() { # $1=сборка
    [ -f "$1/CHANGELOG.md" ] || return 0
    python3 -I - "$SCRIPTS_REAL" "$1/CHANGELOG.md" <<'PY' || { say "ОТКАЗ: прошлый CHANGELOG сборки не обезличен"; return 1; }
import sys
sys.path.insert(0, sys.argv[1])
import version
журнал = open(sys.argv[2], encoding="utf-8").read()
журнал = version._судья_чистоты().обезличить_имена_копий(журнал, version._паспорт())
open(sys.argv[2], "w", encoding="utf-8").write(журнал)
PY
}

# Замок следов установки: образцы берутся не из данных сборщика. Зовётся дважды — по дереву
# без заметок релиза (6) и по дереву с ними (6б); отличаются лишь слова отказа и строки «ок».
# Между ними меняются VERSION и CHANGELOG: --память хода отдаёт второму суду только файлы с иным
# содержимым. Файл памяти — в каталоге хода, с ним и умирает: между ходами чистота не переносится.
lock_clean() { # $1=сборка $2=пакет $3=паспорт $4=что судится: «сборке» | «заметках релиза» [$5=доп. довод судье]
    local vyvod
    if ! vyvod=$(python3 -I "$SCRIPTS_REAL/check-public-clean.py" "$1" \
                         --пакет "$2" --проект "$PROJECT_DIR" --паспорт "$3" \
                         ${TYPICAL_RUN_DIR:+--память "$TYPICAL_RUN_DIR/чистота.json"} ${5:+"$5"} 2>&1); then
        if [ "$4" = "сборке" ]; then say "ОТКАЗ: в сборке следы этой установки — публикация отменена"
        else say "ОТКАЗ: следы установки в $4 — публикация отменена"; fi
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
    if [ "$4" = "сборке" ]; then say "замок 6 · следов установки в сборке нет"
    else say "замок 6б · в $4 следов установки нет"; fi
}

# Папка версии (RELEASE_DIR=1) ставится у копий без root: служба или правило sudoers с ней не доедут.
# Судит индекс сборки против прошлого выпуска; прошлого нет — сравнивать не с чем.
lock_release_rights() { # $1=сборка (индекс собран) → 0 годится, 1 отказ
    local vyvod old new
    [ "${RELEASE_DIR:-0}" = 1 ] || return 0
    old=$(release_commit "$1") || { say "замок 6д · прошлого выпуска нет — службы и права не сверяются"; return 0; }
    new=$(git -C "$1" write-tree) || { say "ОТКАЗ: индекс сборки не читается — службы и права не сверены"; return 1; }
    vyvod=$(python3 -I "$SCRIPTS_REAL/lib/release_rights.py" "$1" "$old" "$new" 2>&1) || {
        say "${vyvod:-ОТКАЗ: службы и права выпуска не сверены}"; return 1; }
    say "замок 6д · $vyvod"
}

release_version_write() { # $1=сборка $2=пакет → RELEASE_VERSION
    local otvet
    otvet=$(python3 -I "$SCRIPTS_REAL/version.py" --оформить --пакет "$2" --сборка "$1" \
                    --проект "$PROJECT_DIR" --удалённый "$PUBLIC_REMOTE" --ветка "$PUBLIC_BRANCH" 2>&1) || {
        say "ОТКАЗ: версия релиза не посчитана — $otvet"; return 1; }
    RELEASE_VERSION=$(printf '%s' "$otvet" \
        | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(d["следующая"]); sys.stderr.write(d["почему"])' 2>/dev/null)
    [ -n "$RELEASE_VERSION" ] || { say "ОТКАЗ: ответ version.py не разобран: ${otvet:0:120}"; return 1; }
    say "версия релиза: v$RELEASE_VERSION"
}
