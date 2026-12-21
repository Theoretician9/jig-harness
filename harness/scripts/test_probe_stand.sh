#!/usr/bin/env bash
# Проба: общий стенд проб (scripts/lib/probe_stand.sh) и ограда боевой двери выката
# (konf_dver_ograda в scripts/lib/config.sh, зов в scripts/deploy.sh). С6 часть A.
#
# Что охраняет. Пробы копии sample-11 звали ЖИВОЙ deploy.sh: дверь читает паспорт машины,
# пишет в боевой $LOG_DIR/deploy.log и берёт боевой locks/product-tree.lock (находка 15.12). Под
# меткой проб (HARNESS_PROBE_RUN — её ставят gates.sh, heavy-slot.sh и stand_init) дверь с
# паспортом машины обязана отказать кодом 3 ДО первой записи и назвать стенд.
#
# Своё условие: каталог mktemp, свой паспорт стенда. Файлы машины (deploy.log, замок дерева)
# только читаются — размер и mtime до и после. Живой deploy.sh зовётся лишь тогда, когда
# ограда уже доказана (A1) и стоит в файле до первой записи (A4): иначе зов не делается вовсе.
set -uo pipefail

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
CONFIG_LIB="$HERE/lib/config.sh"
STAND_LIB="$HERE/lib/probe_stand.sh"
DOOR="$HERE/deploy.sh"
paths=0
fails=0

itog() {  # $1=ждём $2=вышло $3=имя
    paths=$((paths + 1))
    if [ "$1" = "$2" ]; then printf '  ок    %s\n' "$3"
    else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$3" "$1" "$2"; fails=$((fails + 1)); fi
}
has() { printf '%s' "$1" | grep -qF -- "$2" && echo да || echo нет; }
snap() { stat -c '%s %Y' "$1" 2>/dev/null || echo нет; }

T=$(mktemp -d -t proba-probe-stand-XXXXXX)
trap 'rm -rf "$T"' EXIT

# Крохотная дверь вне дерева проекта: грузит паспорт как дверь, зовёт ограду и печатает LOG_DIR.
# Ничего не пишет — поэтому зов без ограды (красный прогон) безопасен.
mkdir -p "$T/door"
cat > "$T/door/tiny.sh" <<SH
#!/usr/bin/env bash
source "$CONFIG_LIB"
konf_zagruzit_dveri
konf_dver_ograda
echo "LOG=\$LOG_DIR"
SH

tiny() {  # $@ — окружение (env); печатает вывод, код — в RC
    OUT=$(env -u HARNESS_PROBE_RUN -u HARNESS_DOOR_STAND_HOME "$@" bash "$T/door/tiny.sh" 2>&1)
    RC=$?
}

echo "── A1. ограда: метка проб, паспорт машины → код 3, «боевую дверь», LOG_DIR не напечатан ──"
tiny HARNESS_PROBE_RUN="$T"
A1_RC=$RC
itog "3" "$RC" "A1 код 3"
itog "да" "$(has "$OUT" "боевую дверь")" "A1 отказ называет «боевую дверь»"
itog "да" "$(has "$OUT" "probe_stand.sh")" "A1 отказ называет стенд scripts/lib/probe_stand.sh"
itog "нет" "$(has "$OUT" "LOG=")" "A1 до LOG_DIR дверь не дошла"

echo "── A2. та же дверь со стендом (HARNESS_DOOR_STAND_HOME) → код 0, LOG_DIR стенда ──"
mkdir -p "$T/a2"
printf 'PROJECT_DIR="%s/a2/project"\nLOG_DIR="%s/a2/log"\n' "$T" "$T" > "$T/a2/install.conf"
: > "$T/a2/harness.conf"
tiny HARNESS_PROBE_RUN="$T" HARNESS_DOOR_STAND_HOME="$T/a2"
itog "0" "$RC" "A2 код 0"
itog "LOG=$T/a2/log" "$(printf '%s\n' "$OUT" | grep '^LOG=' | tail -1)" "A2 LOG_DIR — стенда"

echo "── A3. без метки, паспорт машины → код 0 (обычный выкат оградой не задет) ──"
tiny
itog "0" "$RC" "A3 код 0"
HOST_LOG=$(printf '%s\n' "$OUT" | sed -n 's/^LOG=//p' | tail -1)
itog "нет" "$(has "$OUT" "боевую дверь")" "A3 отказа нет"

echo "── A4. разбор deploy.sh: ограда стоит до первой записи в LOG_DIR ──"
fence_line=$(grep -nE '^[[:space:]]*konf_dver_ograda([[:space:]]|$)' "$DOOR" | head -1 | cut -d: -f1)
write_lines=$(grep -nE 'DEPLOY_LOG=|SAY_LOG=|LOG_DIR/locks|mkdir -p "\$LOG_DIR"' "$DOOR" | grep -vE '^[0-9]+:[[:space:]]*#' | cut -d: -f1)
first_write=$(printf '%s\n' "$write_lines" | grep . | head -1)
itog "да" "$([ -n "$first_write" ] && echo да || echo нет)" "A4 строки записи в LOG_DIR найдены разбором ($(printf '%s' "$write_lines" | grep -c .))"
itog "да" "$([ -n "$fence_line" ] && echo да || echo нет)" "A4 зов konf_dver_ograda в deploy.sh есть"
itog "да" "$([ -n "$fence_line" ] && [ -n "$first_write" ] && [ "$fence_line" -lt "$first_write" ] && echo да || echo нет)" \
     "A4 ограда (стр. ${fence_line:-нет}) до первой записи (стр. ${first_write:-нет})"
A4_OK=$([ -n "$fence_line" ] && [ -n "$first_write" ] && [ "$fence_line" -lt "$first_write" ] && echo да || echo нет)

echo "── A5. stand_init: git, панель, журналы и состояние — стенда, метка выставлена ──"
mkdir -p "$T/home"
printf '[user]\n\tname = Машина\n' > "$T/home/.gitconfig"
if [ -r "$STAND_LIB" ]; then
    A5=$(HOME="$T/home" bash -c '
        . "$1"; stand_init "$2" || exit 9
        printf "git=%s\n" "$(git config --global user.name)"
        printf "panel=%s\nlog=%s\nstate=%s\nmark=%s\nlc=%s\n" "$HARNESS_PANEL_STATE" "$LOG_DIR" "$STATE_DIR" \
            "$HARNESS_PROBE_RUN" "$LC_ALL"' _ "$STAND_LIB" "$T/a5" 2>&1)
else A5="нет $STAND_LIB"; fi
S5=$(readlink -f "$T/a5" 2>/dev/null || echo "$T/a5")
itog "да" "$(has "$A5" "panel=")" "A5 stand_init прошёл ($(printf '%s' "$A5" | head -1))"
itog "git=" "$(printf '%s\n' "$A5" | grep '^git=')" "A5 git --global не видит ~/.gitconfig машины"
itog "panel=$S5/panel" "$(printf '%s\n' "$A5" | grep '^panel=')" "A5 HARNESS_PANEL_STATE — стенда"
itog "log=$S5/log" "$(printf '%s\n' "$A5" | grep '^log=')" "A5 LOG_DIR — стенда"
itog "state=$S5/state" "$(printf '%s\n' "$A5" | grep '^state=')" "A5 каталог состояния — стенда"
itog "mark=$S5" "$(printf '%s\n' "$A5" | grep '^mark=')" "A5 HARNESS_PROBE_RUN выставлена"
itog "да" "$(printf '%s\n' "$A5" | grep -qiE '^lc=.*\.utf-?8$' && echo да || echo нет)" "A5 LC_ALL — UTF-8"

echo "── A6. копия deploy.sh на стенде: пишет deploy.log стенда, файлы машины не тронуты ──"
host_log="${HOST_LOG:-/нет-паспорта}/deploy.log"
host_lock="${HOST_LOG:-/нет-паспорта}/locks/product-tree.lock"
before="$(snap "$host_log")|$(snap "$host_lock")"
if [ -r "$STAND_LIB" ]; then
    A6=$(bash -c '
        . "$1"; stand_init "$2" || exit 9
        stand_copy_door "$3/deploy.sh" "$3/check-secrets.sh" || exit 8
        timeout 120 bash "$PROBE_STAND/scripts/deploy.sh" --план; echo "rc=$?"' _ "$STAND_LIB" "$T/a6" "$HERE" 2>&1)
else A6="нет $STAND_LIB"; fi
S6=$(readlink -f "$T/a6" 2>/dev/null || echo "$T/a6")
printf '%s\n' "$A6" | tail -3 | sed 's/^/      /'
itog "rc=0" "$(printf '%s\n' "$A6" | grep '^rc=' | tail -1)" "A6 deploy.sh --план стенда, код 0"
itog "да" "$([ -s "$S6/log/deploy.log" ] && echo да || echo нет)" "A6 deploy.log стенда записан"
itog "$before" "$(snap "$host_log")|$(snap "$host_lock")" "A6 deploy.log и product-tree.lock машины не тронуты (${HOST_LOG:-паспорта нет})"

echo "── A7. метку проб ставят gates.sh и heavy-slot.sh ──"
gates_tmp=$(grep -nE '^export TMPDIR="\$RUN_TMP"' "$HERE/gates.sh" | head -1 | cut -d: -f1)
gates_mark=$(grep -nE '^export HARNESS_PROBE_RUN=' "$HERE/gates.sh" | head -1 | cut -d: -f1)
itog "да" "$([ -n "$gates_tmp" ] && [ -n "$gates_mark" ] && [ "$gates_mark" -gt "$gates_tmp" ] && echo да || echo нет)" \
     "A7 gates.sh экспортирует метку после RUN_TMP (стр. ${gates_mark:-нет})"
slot_mark=$(grep -nE '^export HARNESS_PROBE_RUN=' "$HERE/heavy-slot.sh" | head -1 | cut -d: -f1)
slot_exec=$(grep -nE 'exec "\$@"' "$HERE/heavy-slot.sh" | head -1 | cut -d: -f1)
itog "да" "$([ -n "$slot_mark" ] && [ -n "$slot_exec" ] && [ "$slot_mark" -lt "$slot_exec" ] && echo да || echo нет)" \
     "A7 heavy-slot.sh экспортирует метку до первого зова команды (стр. ${slot_mark:-нет})"
# Повторный вход (HEAVY_SLOT_HELD) идёт сразу, места не берёт и в LOG_DIR машины не пишет.
A7=$(env -u HARNESS_PROBE_RUN HEAVY_SLOT_HELD=1 bash "$HERE/heavy-slot.sh" -- env 2>&1)
itog "да" "$(printf '%s\n' "$A7" | grep -qE '^HARNESS_PROBE_RUN=.' && echo да || echo нет)" "A7 heavy-slot.sh -- env: метка есть"
A7=$(HARNESS_PROBE_RUN="$T/svoya" HEAVY_SLOT_HELD=1 bash "$HERE/heavy-slot.sh" -- env 2>&1)
itog "HARNESS_PROBE_RUN=$T/svoya" "$(printf '%s\n' "$A7" | grep '^HARNESS_PROBE_RUN=')" "A7 метку вызывающего heavy-slot.sh не переписывает"

echo "── A8. test_deploy_boundary.sh на общем стенде: зелёная, случаев не меньше 23 ──"
itog "да" "$(grep -qE '^\. .*lib/probe_stand\.sh' "$HERE/test_deploy_boundary.sh" && grep -qE '^stand_init ' "$HERE/test_deploy_boundary.sh" && echo да || echo нет)" \
     "A8 проба границы берёт стенд из probe_stand.sh"
B=$(env -u HARNESS_PROBE_RUN bash "$HERE/test_deploy_boundary.sh" 2>&1)
B_LAST=$(printf '%s\n' "$B" | grep 'ГРАНИЦА-ВЫКАТА' | tail -1)
B_PATHS=$(printf '%s' "$B_LAST" | sed -n 's/.*путей \([0-9]*\).*/\1/p')
itog "неудач 0" "$(printf '%s' "$B_LAST" | grep -o 'неудач [0-9]*')" "A8 граница выката зелёная ($B_LAST)"
itog "да" "$([ "${B_PATHS:-0}" -ge 23 ] && echo да || echo нет)" "A8 случаев ${B_PATHS:-0} ≥ 23 (до перевода)"

echo "── A9. ГЛАВНЫЙ: живой deploy.sh под меткой проб без стенда — отказ, файлы машины не тронуты ──"
if [ "$A1_RC" = 3 ] && [ "$A4_OK" = да ]; then
    before="$(snap "$host_log")|$(snap "$host_lock")"
    OUT=$(env -u HARNESS_DOOR_STAND_HOME HARNESS_PROBE_RUN="$T" timeout 60 bash "$DOOR" --план 2>&1)
    RC=$?
    printf '%s\n' "$OUT" | tail -2 | sed 's/^/      /'
    itog "3" "$RC" "A9 живая дверь: код 3"
    itog "да" "$(has "$OUT" "боевую дверь")" "A9 отказ называет «боевую дверь»"
    itog "$before" "$(snap "$host_log")|$(snap "$host_lock")" "A9 deploy.log и product-tree.lock машины не тронуты"
else
    itog "ограда доказана" "A1 код $A1_RC, A4 $A4_OK" "A9 живую дверь не зову: ограда не доказана"
fi

printf '\nСТЕНД-ПРОБ: путей %d, неудач %d\n' "$paths" "$fails"
[ "$fails" -eq 0 ]
