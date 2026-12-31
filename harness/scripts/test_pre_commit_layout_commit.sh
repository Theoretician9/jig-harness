#!/usr/bin/env bash
# Проба: коммит укладки судит только секреты — полные гейты на нём не идут.
#
# Откуда взята. Поезд, шаг 6г, 18.12.2026: обновление копии с самой старой версии
# кладёт ~770 файлов, хук копии гонял на их коммите все гейты дольше предела
# update.py (LAYOUT_COMMIT_TIMEOUT_SEC) — код 124, укладка оставалась грязной, и дверь
# секретов отказывала tg_send.sh «правлен и не закоммичен».
#
# Признак коммита укладки — архив прогона в HARNESS_LAYOUT_COMMIT, и каждый путь коммита
# — blob описи копии (.layout-manifest) или «снят» журнала архива. Чужой путь, правленный
# путь описи или голое имя переменной режим снимают: полные гейты идут. Так же судится коммит
# отката (HARNESS_LAYOUT_ROLLBACK): каждый путь — ровно то, что вернул журнал отката.
# Живых настроек и скилов в описи нет: их судит журнал последней укладки из каталога копий.
#
# Стенд — свой каталог: репозиторий с одним хуком, его библиотекой и дверью секретов;
# первый гейт полного пути (гигиена контекста) подменён медленной заглушкой с меткой.
# Коммит зовётся под пределом времени, как его зовёт update.py.
#
# Дверь мутации: PRE_COMMIT_GATE_UNDER_TEST — хук, LAYOUT_JOURNAL_UNDER_TEST — модуль суда.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
GATE="${PRE_COMMIT_GATE_UNDER_TEST:-$HERE/pre-commit-gate.sh}"
JOURNAL_LIB="${LAYOUT_JOURNAL_UNDER_TEST:-$HERE/lib/layout_journal.py}"
LAID=400            # путей укладки: сотни, как у обновления со старой версии
LIMIT_SEC=20        # предел коммита стенда; заглушка спит дольше
SLOW_SEC=40

T="$(mktemp -d -t proba-precommit-layout-XXXXXX)"
trap 'rm -rf "$T"' EXIT
S="$T/repo"
fails=0; total=0
case_check() {  # имя, условие (код 0 — прошло)
    total=$((total + 1))
    if [ "$2" = 0 ]; then echo "  ок    $1"; else echo "  ПЛОХО $1"; fails=$((fails + 1)); fi
}

mkdir -p "$T/log/inbox" "$T/state" "$S/scripts/lib" "$S/harness/config"
cat > "$T/install.conf" <<EOF
PROJECT_DIR="$S"
LOG_DIR="$T/log"
STATE_DIR="$T/state"
EOF
export HARNESS_INSTALL_CONF="$T/install.conf"
echo "BACKUP_DIR=\"$T/копии\"" > "$T/harness.conf"
export HARNESS_CONF="$T/harness.conf"
unset BACKUP_DIR PROJECT_DIR LOG_DIR STATE_DIR INSTALL_CONF GIT_INDEX_FILE GIT_DIR GIT_WORK_TREE \
      HARNESS_LAYOUT_COMMIT HARNESS_LAYOUT_ROLLBACK HARNESS_COMMIT_MAP_ONLY HEAVY_SLOT_HELD

cp -r "$HERE/lib/." "$S/scripts/lib/"
rm -rf "$S/scripts/lib/__pycache__"
cp "$JOURNAL_LIB" "$S/scripts/lib/layout_journal.py"
cp "$GATE" "$S/scripts/pre-commit-gate.sh"
cp "$HERE/check-secrets.sh" "$S/scripts/check-secrets.sh"
# Источник значений стенда — свой пустой: дверь судит шаблоны, живые источники не читаются.
printf -- '- вид: env\n  путь: %s\n  обязателен: нет\n' "$T/stand.env" > "$S/harness/config/secret-sources.yaml"
MARK="$T/full-gates-called"
cat > "$S/scripts/check-context-hygiene.py" <<EOF
import time
open("$MARK", "a").write("зван\n")
time.sleep(int(open("$T/slow").read()))
EOF
echo 0 > "$T/slow"     # случаи «режим снят» судят метку, не время

g() { git -C "$S" -c user.name=proba -c user.email=proba@stend -c core.quotepath=false "$@"; }
g init -q . && echo "уйдёт" > "$S/old.txt" && echo "своё копии" > "$S/own.txt"
g add -A && g commit -q -m "стенд" || { echo "ПЛОХО: коммит стенда"; echo "ИТОГ: путей 1, неудач 1"; exit 1; }
echo "/.layout-manifest" >> "$S/.git/info/exclude"
ln -sf ../../scripts/pre-commit-gate.sh "$S/.git/hooks/pre-commit"
BASE="$(g rev-parse HEAD)"

# Укладка: LAID новых файлов, снятие old.txt, опись и журнал архива — как пишет дверь укладки.
ARCH="$T/копии/раскладка/стенд-20261218-101010-1"
mkdir -p "$ARCH" "$S/harness/laid"
{ echo "# layout-manifest 2"; echo "# пакет $(printf 'c%.0s' {1..40})"; } > "$S/.layout-manifest"
{ echo "# прогон 1 обновление план=$((LAID + 1)) перекрыть=0"
  printf 'снят\t%s\t-\told.txt\nготово\t-\t-\told.txt\n' "$(git hash-object "$S/old.txt")"; } > "$ARCH/journal.tsv"
LAID_PATHS=()
for i in $(seq 1 "$LAID"); do
    p="harness/laid/f$i.txt"
    echo "файл укладки $i" > "$S/$p"
    b="$(git hash-object "$S/$p")"
    printf '%s\tharness\t%s\n' "$b" "$p" >> "$S/.layout-manifest"
    printf 'положен-новый\t-\t%s\t%s\nготово\t-\t-\t%s\n' "$b" "$p" "$p" >> "$ARCH/journal.tsv"
    LAID_PATHS+=("$p")
done
echo "# оставлено" >> "$S/.layout-manifest"
printf 'итог\t-\t-\t%s\n' "$((LAID + 1))" >> "$ARCH/journal.tsv"
rm "$S/old.txt"

OUT=""; RC=0
commit_paths() {  # пути... — коммит под пределом, как update.py: git commit -- пути
    rm -f "$MARK"
    g add -N -- "$@" 2>/dev/null
    OUT="$(timeout "$LIMIT_SEC" git -C "$S" -c user.name=proba -c user.email=proba@stend \
           commit -q -m "укладка" -- "$@" 2>&1)"; RC=$?
}
full_gates_called() { [ -s "$MARK" ]; }
landed() { [ "$(g log -1 --format=%s)" = "укладка" ]; }

echo "── 1. чужой путь вне описи снимает режим — полные гейты идут"
echo "правка копии" > "$S/own.txt"
export HARNESS_LAYOUT_COMMIT="$ARCH"
commit_paths "${LAID_PATHS[@]:0:3}" own.txt
case_check "чужой own.txt в коммите — полные гейты званы" "$(full_gates_called; echo $?)"
case_check "чужой own.txt в коммите — режим укладки не объявлен" \
    "$(! grep -q "^\[pre-commit\] коммит укладки $ARCH$" <<< "$OUT"; echo $?)"

echo "── 2. путь описи, правленный после описи, снимает режим"
echo "правка поверх укладки" > "$S/${LAID_PATHS[0]}"
commit_paths "${LAID_PATHS[@]:0:3}"
case_check "blob пути не тот, что в описи — полные гейты званы" "$(full_gates_called; echo $?)"
echo "файл укладки 1" > "$S/${LAID_PATHS[0]}"

echo "── 3. голое имя переменной без архива укладки режим не включает"
export HARNESS_LAYOUT_COMMIT="$T/не-архив"
commit_paths "${LAID_PATHS[@]:0:3}"
case_check "переменная без архива — полные гейты званы" "$(full_gates_called; echo $?)"

echo "── 4. секрет в файле укладки по описи — дверь секретов отказывает"
TAINTED="harness/laid/tainted.txt"
printf 'DSN = "postgresql://admin:Zq8vLm2pXr7tKw4n@db.internal:5432/main"\n' > "$S/$TAINTED"  # не-секрет: выдумка стенда
TB="$(git hash-object "$S/$TAINTED")"
sed -i "s|^# оставлено$|$TB\tharness\t$TAINTED\n# оставлено|" "$S/.layout-manifest"
printf 'положен-новый\t-\t%s\t%s\nготово\t-\t-\t%s\n' "$TB" "$TAINTED" "$TAINTED" >> "$ARCH/journal.tsv"
export HARNESS_LAYOUT_COMMIT="$ARCH"
commit_paths "$TAINTED"
case_check "секрет в коммите укладки — коммит отказан" "$([ "$RC" != 0 ] && ! landed; echo $?)"
case_check "секрет в коммите укладки — отказ двери секретов" "$(grep -q "GATE FAIL: secrets" <<< "$OUT"; echo $?)"
g rm -q --cached -- "$TAINTED"; rm -f "$S/$TAINTED"

echo "── 5. коммит укладки ($LAID путей и снятие) — только секреты, в пределе $LIMIT_SEC с"
echo "$SLOW_SEC" > "$T/slow"
g reset -q -- . 2>/dev/null
[ "$(g rev-parse HEAD)" = "$BASE" ] || { echo "ПЛОХО: стенд сдвинулся до случая 4"; fails=$((fails + 1)); }
started=$SECONDS
commit_paths "${LAID_PATHS[@]}" old.txt
took=$((SECONDS - started))
echo "  код $RC за $took с"
[ "$RC" = 0 ] || grep '^\[pre-commit\]' <<< "$OUT" | grep -v '^\[pre-commit\]   ' | head -5 | sed 's/^/    хук: /'
case_check "коммит укладки удался (код 0, не 124)" "$([ "$RC" = 0 ]; echo $?)"
case_check "коммит укладки в истории" "$(landed; echo $?)"
case_check "полные гейты не званы" "$(! full_gates_called; echo $?)"
case_check "в коммите $LAID путей и снятие old.txt" \
    "$([ "$(g show --name-only --format= HEAD | grep -c .)" = $((LAID + 1)) ]; echo $?)"
case_check "own.txt остался грязным" "$([ -n "$(g status --porcelain -- own.txt)" ]; echo $?)"

echo "── 6. коммит отката: чужой и правленный после отката путь — полные гейты"
unset HARNESS_LAYOUT_COMMIT
echo 0 > "$T/slow"
LAYOUT_REV="$(g rev-parse HEAD)"
BACK="$ARCH-откат"
mkdir -p "$BACK"
echo "уйдёт" > "$S/old.txt"
{ echo "# прогон 1 откат план=$((LAID + 1)) перекрыть=0"
  printf 'возвращён\t-\t%s\told.txt\nготово\t-\t-\told.txt\n' "$(git hash-object "$S/old.txt")"
  for p in "${LAID_PATHS[@]}"; do
      printf 'снят\t%s\t-\t%s\nготово\t-\t-\t%s\n' "$(g rev-parse "HEAD:$p")" "$p" "$p"
  done
  printf 'итог\t-\t-\t%s\n' "$((LAID + 1))"; } > "$BACK/journal.tsv"
( cd "$S" && rm -- "${LAID_PATHS[@]}" )
export HARNESS_LAYOUT_ROLLBACK="$BACK"
back_to_layout() { g reset -q --soft "$LAYOUT_REV"; g reset -q; }
commit_paths old.txt own.txt
case_check "чужой own.txt в коммите отката — полные гейты званы" "$(full_gates_called; echo $?)"
back_to_layout
echo "правка после отката" > "$S/old.txt"
commit_paths old.txt "${LAID_PATHS[0]}"
case_check "путь правлен после отката — полные гейты званы" "$(full_gates_called; echo $?)"
back_to_layout
echo "уйдёт" > "$S/old.txt"
mkdir -p "$T/чужое" && cp -r "$BACK" "$T/чужое/"
HARNESS_LAYOUT_ROLLBACK="$T/чужое/${BACK##*/}"
commit_paths old.txt "${LAID_PATHS[@]}"
case_check "журнал отката вне каталога копий — полные гейты званы" "$(full_gates_called; echo $?)"
back_to_layout
HARNESS_LAYOUT_ROLLBACK="$BACK"

echo "── 7. коммит отката целиком — только секреты, в пределе $LIMIT_SEC с"
echo "$SLOW_SEC" > "$T/slow"
commit_paths old.txt "${LAID_PATHS[@]}"
case_check "коммит отката удался (код 0, не 124)" "$([ "$RC" = 0 ]; echo $?)"
case_check "коммит отката: полные гейты не званы" "$(! full_gates_called; echo $?)"
case_check "история вернулась к виду до укладки" "$(g diff --quiet "$BASE" HEAD; echo $?)"

echo "── 8. живые настройки и скилы: только содержимое последней укладки из каталога копий"
unset HARNESS_LAYOUT_ROLLBACK
echo 0 > "$T/slow"
SETTINGS_REV="$(g rev-parse HEAD)"
PIPE=harness/config/pipeline.yaml SKILL=harness/skills/built/SKILL.md
mkdir -p "$S/harness/skills/built"
lay() {  # архив путь содержимое — строка журнала; архива нет — с шапкой
    mkdir -p "$1"
    [ -f "$1/journal.tsv" ] || echo "# прогон 1 обновление план=1 перекрыть=0" > "$1/journal.tsv"
    printf 'положен-новый\t-\t%s\t%s\nготово\t-\t-\t%s\n' \
        "$(printf '%s' "$3" | git hash-object --stdin)" "$2" "$2" >> "$1/journal.tsv"
}
OLDER="$T/копии/раскладка/стенд-20261218-111111-1"
LAST="$T/копии/раскладка/стенд-20261218-121212-1"
lay "$OLDER" "$PIPE" "прежняя: 1"
lay "$LAST" "$PIPE" "новая: 1"
lay "$LAST" "$SKILL" "скил"
lay "$LAST" "$PIPE.sh" "рядом"
lay "$LAST" harness/config/gates-quarantine.yaml "карантин: []"
settings_judged() {  # имя, ждём (укладка|полные), путь, содержимое (ссылка:<цель> — ссылкой)
    rm -f "$S/$3"
    case "$4" in ссылка:*) ln -s "${4#ссылка:}" "$S/$3" ;; *) printf '%s' "$4" > "$S/$3" ;; esac
    commit_paths "$3"
    local got=полные
    grep -qF "[pre-commit] коммит укладки $HARNESS_LAYOUT_COMMIT" <<< "$OUT" && ! full_gates_called && got=укладка
    case_check "$1 — $2" "$([ "$got" = "$2" ]; echo $?)"
    g reset -q --soft "$SETTINGS_REV"; g reset -q; rm -f "$S/$3"
}
export HARNESS_LAYOUT_COMMIT="$LAST"
settings_judged "настройка, как её положила укладка" укладка "$PIPE" "новая: 1"
settings_judged "скил, как его положила укладка" укладка "$SKILL" "скил"
settings_judged "настройка правлена между записью и коммитом" полные "$PIPE" "новая: 2"
settings_judged "содержимое прежней укладки поверх последней" полные "$PIPE" "прежняя: 1"
settings_judged "ссылка с целью, равной содержимому" полные "$PIPE" "ссылка:новая: 1"
settings_judged "имя, начатое именем настройки" полные "$PIPE.sh" "рядом"
settings_judged "настройка вне четырёх" полные harness/config/gates-quarantine.yaml "карантин: []"
HARNESS_LAYOUT_COMMIT="$T/чужое/${LAST##*/}"
cp -r "$LAST" "$T/чужое/"
settings_judged "журнал вне каталога копий" полные "$PIPE" "новая: 1"

echo "ИТОГ: путей $total, неудач $fails"
[ "$fails" = 0 ]
