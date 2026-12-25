#!/usr/bin/env bash
#
# test_nightly_gates_stop_line.sh — проба ночного прогона по снимку.
#
# С ключом NIGHTLY_GATES_SNAPSHOT=1 ночной гонит снимок коммита
# (`gates-snapshot.sh --ждать --кроме "<живое>" --всё`), проверки из
# gates-live.yaml — отдельно на живом дереве (`gates.sh --только "<живое>" --всё`)
# в свой журнал, и питает писателя стоп-линии: sha из строки «снимок <sha> в …»,
# «чисто» — из строки ворота-итог.jsonl режима «всё» с этим sha не раньше старта
# (не нашлась — false). Сводная тревога «есть красные» карточку больше не заводит:
# работа живёт в карточках писателя. Без ключа ночной прежний — пробный прогон по
# снимку идёт до переключения, откат — ключ в harness.conf.
#
# Стенд свой: PROJECT_DIR с подставными gates-snapshot.sh, gates.sh, stop-line.py,
# alert-task.py и tg_send.sh (пишут доводы в журналы стенда), свой LOG_DIR и
# harness.conf. Боевой ночной и боевую стоп-линию проба не трогает.
# Дверь для мутаций: NIGHTLY_GATES_UNDER_TEST.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
DAEMON="${NIGHTLY_GATES_UNDER_TEST:-$HERE/../harness/demons/nightly-gates.sh}"
[ -f "$DAEMON" ] || { echo "ПРОБА КРАСНАЯ: механизма нет ($DAEMON)"; exit 1; }

MARK="ngstopline-$$-$RANDOM"
T="$(mktemp -d "/tmp/$MARK.XXXX")"
cleanup() {
    pkill -9 -f "$MARK" 2>/dev/null
    rm -rf "$T"
}
trap cleanup EXIT

total=0; failed=0
check() {  # $1 = имя случая, $2 = 0/1 (1 — выполнено), $3 = подробность при неудаче
    total=$((total + 1))
    if [ "$2" = 1 ]; then printf '  ок    %s\n' "$1"
    else printf '  ПЛОХО %s: %s\n' "$1" "$3"; failed=$((failed + 1)); fi
}

SHA="0123456789abcdef0123456789abcdef01234567"
P="$T/proekt"
mkdir -p "$P/scripts" "$P/harness/config" "$T/hb" "$T/log"

# Весть и писатель тревог пишут ещё и в общий order.log: «поднято после
# погашенного» судится порядком, а не наличием.
cat > "$P/scripts/tg_send.sh" <<'TG'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STAND/tg.log"
printf 'весть %s\n' "$*" >> "$STAND/order.log"
TG
chmod +x "$P/scripts/tg_send.sh"
cat > "$P/scripts/alert-task.py" <<'AT'
import os, sys
with open(os.path.join(os.environ["STAND"], "alert.log"), "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
with open(os.path.join(os.environ["STAND"], "order.log"), "a", encoding="utf-8") as f:
    f.write("писатель " + " ".join(sys.argv[1:]) + "\n")
AT
# Писатель стоп-линии стенда: доводы — JSON-строкой (пути и имена с пробелами
# не склеиваются), в вывод — строка итога, как у настоящего.
cat > "$P/scripts/stop-line.py" <<'SL'
import json, os, sys
with open(os.path.join(os.environ["STAND"], "stopline.log"), "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
print("стоп-линия: красных 1, переходов 1, заведено 1, повторов 0, снято 0, массовое 0")
SL
cp "$P/scripts/stop-line.py" "$T/stop-line.py.keep"

# Снимок стенда: доводы — в snap-args.log, вывод — out-snap, строка итога ворот —
# по файлу row («режим чисто» или «режим чисто sha»), ts — момент прогона.
cat > "$P/scripts/gates-snapshot.sh" <<'SNAP'
#!/usr/bin/env bash
printf '[%s]' "$@" > "$STAND/snap-args.log"
[ -f "$STAND/out-snap" ] && cat "$STAND/out-snap"
if [ -f "$STAND/row" ]; then
    read -r mode clean sha < "$STAND/row"
    printf '{"ts":"%s","режим":"%s","зелёных":1,"красных":1,"sha":"%s","чисто":%s,"код":1}\n' \
        "$(date -Is)" "$mode" "${sha:-$STAND_SHA}" "$clean" >> "$LOG_DIR/ворота-итог.jsonl"
fi
exit "$(cat "$STAND/snap-rc" 2>/dev/null || echo 0)"
SNAP
# Ворота живого дерева стенда: --только — живая выборка (out-live), иначе —
# прежний полный прогон в живом дереве (out-full).
cat > "$P/scripts/gates.sh" <<'GATES'
#!/usr/bin/env bash
printf '[%s]' "$@" >> "$STAND/gates-args.log"; echo >> "$STAND/gates-args.log"
if [ "${1:-}" = "--только" ]; then
    [ -f "$STAND/out-live" ] && cat "$STAND/out-live"
else
    [ -f "$STAND/out-full" ] && cat "$STAND/out-full"
fi
exit 0
GATES

cat > "$T/gates-live.yaml" <<'LIVE'
живое:
  - проверка: "живая"
    почему: стенд
  - проверка: "вторая живая"
    почему: стенд
LIVE
# Список живого — разбором файла стенда: пустой — проба не судит ничего.
LIVE_NAMES="$(python3 -c 'import sys, yaml
print("|".join(x["проверка"] for x in yaml.safe_load(open(sys.argv[1]))["живое"]))' "$T/gates-live.yaml")"
[ -n "$LIVE_NAMES" ] || { echo "ПРОБА КРАСНАЯ: список живого стенда пуст"; exit 1; }

SNAP_HEAD="снимок: $T/snap
журнал: $T/log/gates-snapshot-x.log
снимок $SHA в $T/snap
судит живое: 2 — живая, вторая живая"
SNAP_RED_ITOG="=== итог: зелёных 1, красных 1 ==="
SNAP_RED="$SNAP_HEAD
  ок · первый
  ПЛОХО · второй (код 1)
$SNAP_RED_ITOG
ВОРОТА-КОНЕЦ rc=1"
SNAP_GREEN="$SNAP_HEAD
  ок · первый
=== итог: зелёных 1, красных 0 ===
ВОРОТА-КОНЕЦ rc=0"
LIVE_GREEN="  ок · живая
  ок · вторая живая
=== итог: зелёных 2, красных 0 ==="
LIVE_RED="  ПЛОХО · живая (код 1)
  ок · вторая живая
=== итог: зелёных 1, красных 1 ==="
FULL_RED="  ок · первый
  ПЛОХО · второй (код 1)
=== итог: зелёных 1, красных 1 ==="

# Готовит сценарий. $1 = вывод снимка, $2 = вывод живой выборки, $3 = строка итога
# ворот («режим чисто [sha]» или пусто — строки нет), $4 = код снимка.
scenario() {
    rm -f "$T"/out-* "$T/row" "$T/snap-rc" "$T"/*.log "$T/log"/*
    printf '%s\n' "$1" > "$T/out-snap"
    [ -n "$2" ] && printf '%s\n' "$2" > "$T/out-live"
    [ -n "$3" ] && printf '%s\n' "$3" > "$T/row"
    printf '%s\n' "${4:-0}" > "$T/snap-rc"
    : > "$T/tg.log"; : > "$T/alert.log"; : > "$T/stopline.log"; : > "$T/gates-args.log"
    cp "$T/gates-live.yaml" "$P/harness/config/gates-live.yaml"
    cp "$T/stop-line.py.keep" "$P/scripts/stop-line.py"
}

# Гонит ночной на стенде. $1 = значение ключа NIGHTLY_GATES_SNAPSHOT в harness.conf
# стенда (пусто — ключа нет). Команда прогона — умолчание демона (NIGHTLY_GATES_CMD
# снят): она и судится.
run_daemon() {
    { echo "NIGHTLY_GATES_MAX_MIN=5"; [ -n "$1" ] && echo "NIGHTLY_GATES_SNAPSHOT=$1"; } > "$T/harness.conf"
    : > "$T/install.conf"
    env -u NIGHTLY_GATES_MAX_MIN -u NIGHTLY_GATES_CMD -u NIGHTLY_GATES_SNAPSHOT -u HARNESS_HOME \
        HEARTBEAT_DIR="$T/hb" LOG_DIR="$T/log" PROJECT_DIR="$P" STAND="$T" STAND_SHA="$SHA" \
        HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
        timeout -k 5 30 bash "$DAEMON" > "$T/daemon.log" 2>&1 < /dev/null
    DAEMON_RC=$?
    ZHURNAL="$(ls "$T/log"/nightly-gates-[0-9]*.log 2>/dev/null | head -1)"
    LIVE_ZHURNAL="$(ls "$T/log"/nightly-gates-live-*.log 2>/dev/null | head -1)"
}

yes_no() { "$@" && echo 1 || echo 0; }
called() { grep -qx -- "$1" "$T/alert.log" 2>/dev/null && echo 1 || echo 0; }
calls() { tr '\n' ';' < "$T/alert.log"; }
sent() { grep -q -- "$1" "$T/tg.log" 2>/dev/null && echo 1 || echo 0; }
told() { tr '\n' ' ' < "$T/tg.log"; }
# Значение довода $1 в последнем вызове писателя стоп-линии; «нет довода» — нет его.
sl_arg() {
    python3 - "$T/stopline.log" "$1" <<'PY'
import json, sys
lines = [l for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
if not lines:
    print("писатель не позван"); sys.exit()
args = json.loads(lines[-1])
print(args[args.index(sys.argv[2]) + 1] if sys.argv[2] in args else "нет довода")
PY
}
sl_calls() { grep -c . "$T/stopline.log" 2>/dev/null || true; }

# ── снимок красный, живая выборка зелёная, итог ворот с этим sha чист ─────────
scenario "$SNAP_RED" "$LIVE_GREEN" "всё true"
run_daemon 1
check "1 БОЛЬНОЙ: писатель стоп-линии позван один раз" "$([ "$(sl_calls)" = 1 ] && echo 1 || echo 0)" \
      "вызовов $(sl_calls); журнал демона: «$(tail -3 "$T/daemon.log" | tr '\n' ' ')»"
check "1 писатель: --источник ночной" "$([ "$(sl_arg --источник)" = ночной ] && echo 1 || echo 0)" \
      "«$(sl_arg --источник)»"
check "1 БОЛЬНОЙ: писатель: --sha из строки «снимок <sha> в …»" "$([ "$(sl_arg --sha)" = "$SHA" ] && echo 1 || echo 0)" \
      "«$(sl_arg --sha)»"
check "1 писатель: --чисто true по строке ворота-итог" "$([ "$(sl_arg --чисто)" = true ] && echo 1 || echo 0)" \
      "«$(sl_arg --чисто)»"
check "1 писатель: --журнал — журнал снимка" \
      "$([ -n "$ZHURNAL" ] && [ "$(sl_arg --журнал)" = "$ZHURNAL" ] && echo 1 || echo 0)" \
      "«$(sl_arg --журнал)», журнал снимка «$ZHURNAL»"
check "1 БОЛЬНОЙ: писатель: --живой-журнал — отдельный журнал живой выборки" \
      "$([ -n "$LIVE_ZHURNAL" ] && [ "$(sl_arg --живой-журнал)" = "$LIVE_ZHURNAL" ] && echo 1 || echo 0)" \
      "«$(sl_arg --живой-журнал)», журнал живой «$LIVE_ZHURNAL»"
check "1 строка писателя — в журнале демона" "$(yes_no grep -q 'стоп-линия: красных 1' "$T/daemon.log")" \
      "журнал демона: «$(tail -3 "$T/daemon.log" | tr '\n' ' ')»"
check "2 красный итог снимка без своей карточки — владельцу аварией" "$(sent '--вид авария')" "вид не авария"
check "2 БОЛЬНОЙ: красный итог — --task nightly-gates:red не позван" "$(sent 'nightly-gates:red' | tr 01 10)" \
      "в вести: «$(told)»"
check "2 красный итог — --resolve nightly-gates:red позван" "$(called '--resolve nightly-gates:red')" \
      "вызовы писателя тревог: «$(calls)»"
check "2 красный итог — весть владельцу ушла и называет красную снимка" "$(sent 'второй')" \
      "в вести: «$(told)»"
check "4 БОЛЬНОЙ: итог в журнале снимка — итог снимка, не живой выборки" \
      "$([ "$(grep -E '^=== итог' "$ZHURNAL" 2>/dev/null | tail -1)" = "$SNAP_RED_ITOG" ] && echo 1 || echo 0)" \
      "последний итог журнала снимка: «$(grep -E '^=== итог' "$ZHURNAL" 2>/dev/null | tail -1)»"
check "4 журнал живой выборки несёт её итог" \
      "$(yes_no grep -qs '^=== итог: зелёных 2, красных 0' "${LIVE_ZHURNAL:-/nonexistent}")" "журнал живой «$LIVE_ZHURNAL»"
check "8 БОЛЬНОЙ: команда по умолчанию — снимок с --ждать --кроме <живое> --всё" \
      "$([ "$(cat "$T/snap-args.log" 2>/dev/null)" = "[--ждать][--кроме][$LIVE_NAMES][--всё]" ] && echo 1 || echo 0)" \
      "доводы снимка: «$(cat "$T/snap-args.log" 2>/dev/null)», ждали «[--ждать][--кроме][$LIVE_NAMES][--всё]»"
check "8 живая выборка — gates.sh --только <живое> --всё в живом дереве" \
      "$(yes_no grep -qxF "[--только][$LIVE_NAMES][--всё]" "$T/gates-args.log")" \
      "доводы ворот живого дерева: «$(tr '\n' ';' < "$T/gates-args.log")»"
check "8 полного прогона в живом дереве нет" "$(yes_no grep -qxF '[--всё]' "$T/gates-args.log" | tr 01 10)" \
      "доводы ворот живого дерева: «$(tr '\n' ';' < "$T/gates-args.log")»"

# ── снимок зелёный, живая выборка красная ────────────────────────────────────
scenario "$SNAP_GREEN" "$LIVE_RED" "всё true"
run_daemon 1
check "3 БОЛЬНОЙ: весть владельцу называет красную живой выборки" "$(sent 'живая')" "в вести: «$(told)»"
check "3 красная живой выборки — --task nightly-gates:red не позван" "$(sent 'nightly-gates:red' | tr 01 10)" \
      "в вести: «$(told)»"
check "3 писатель стоп-линии получил журнал живой выборки" \
      "$([ -n "$LIVE_ZHURNAL" ] && [ "$(sl_arg --живой-журнал)" = "$LIVE_ZHURNAL" ] && echo 1 || echo 0)" \
      "«$(sl_arg --живой-журнал)»"

# ── «чисто» неизвестно — значит грязно ───────────────────────────────────────
scenario "$SNAP_RED" "$LIVE_GREEN" "всё true ffffffffffffffffffffffffffffffffffffffff"
run_daemon 1
check "5 БОЛЬНОЙ: строки ворота-итог с этим sha нет — --чисто false" \
      "$([ "$(sl_arg --чисто)" = false ] && echo 1 || echo 0)" "«$(sl_arg --чисто)»"
scenario "$SNAP_RED" "$LIVE_GREEN" ""
printf '{"ts":"2026-01-01T00:00:00+05:00","режим":"всё","зелёных":1,"красных":0,"sha":"%s","чисто":true,"код":0}\n' \
    "$SHA" > "$T/log/ворота-итог.jsonl"
run_daemon 1
check "5 строка с этим sha старше старта — --чисто false" \
      "$([ "$(sl_arg --чисто)" = false ] && echo 1 || echo 0)" "«$(sl_arg --чисто)»"
scenario "$SNAP_RED" "$LIVE_GREEN" "выборка true"
run_daemon 1
check "5 строка с этим sha режима «выборка» — --чисто false" \
      "$([ "$(sl_arg --чисто)" = false ] && echo 1 || echo 0)" "«$(sl_arg --чисто)»"
scenario "$SNAP_RED" "$LIVE_GREEN" "всё false"
run_daemon 1
check "5 строка с этим sha «чисто: false» — --чисто false" \
      "$([ "$(sl_arg --чисто)" = false ] && echo 1 || echo 0)" "«$(sl_arg --чисто)»"

# ── без gates-live.yaml живой выборки нет ────────────────────────────────────
scenario "$SNAP_RED" "$LIVE_GREEN" "всё true"
rm -f "$P/harness/config/gates-live.yaml"
run_daemon 1
check "6 без gates-live.yaml — снимок без --кроме" \
      "$([ "$(cat "$T/snap-args.log" 2>/dev/null)" = "[--ждать][--всё]" ] && echo 1 || echo 0)" \
      "доводы снимка: «$(cat "$T/snap-args.log" 2>/dev/null)»"
check "6 без gates-live.yaml — живой выборки нет" "$([ -s "$T/gates-args.log" ] && echo 0 || echo 1)" \
      "доводы ворот живого дерева: «$(tr '\n' ';' < "$T/gates-args.log")»"
check "6 без gates-live.yaml — писатель позван без --живой-журнал" \
      "$([ "$(sl_arg --живой-журнал)" = "нет довода" ] && echo 1 || echo 0)" "«$(sl_arg --живой-журнал)»"

# ── живая выборка без итога ──────────────────────────────────────────────────
scenario "$SNAP_GREEN" "  ок · живая" "всё true"
run_daemon 1
check "7 БОЛЬНОЙ: живая выборка без итога — весть с ключом nightly-gates:broken" "$(sent 'nightly-gates:broken')" \
      "в вести: «$(told)»"
check "7 весть называет журнал живой выборки" "$(sent 'nightly-gates-live-')" "в вести: «$(told)»"
LAST_BROKEN="$(grep -s 'nightly-gates:broken' "$T/order.log" | tail -1)"
check "7 поднятое broken не гасится тем же прогоном: последнее о broken — весть с ключом" \
      "$(case "$LAST_BROKEN" in "весть "*"--task nightly-gates:broken"*) echo 1 ;; *) echo 0 ;; esac)" \
      "порядок: «$(tr '\n' ';' < "$T/order.log")»"

# ── снимок без строки «снимок <sha>» и писателя нет ──────────────────────────
scenario "$(printf '%s\n' "$SNAP_RED" | grep -v "^снимок $SHA")" "$LIVE_GREEN" "всё true"
run_daemon 1
check "9 нет строки «снимок <sha>» — писатель не позван" "$([ "$(sl_calls)" = 0 ] && echo 1 || echo 0)" \
      "вызовов $(sl_calls)"
check "9 нет строки «снимок <sha>» — названо в журнале демона" "$(yes_no grep -q 'стоп-линия: sha снимка нет' "$T/daemon.log")" \
      "журнал демона: «$(tail -3 "$T/daemon.log" | tr '\n' ' ')»"
scenario "$SNAP_RED" "$LIVE_GREEN" "всё true"
rm -f "$P/scripts/stop-line.py"
run_daemon 1
check "10 писателя нет — названо в журнале демона" "$(yes_no grep -q 'стоп-линия: писателя нет' "$T/daemon.log")" \
      "журнал демона: «$(tail -3 "$T/daemon.log" | tr '\n' ' ')»"
check "10 писателя нет — демон дошёл до кода 0" "$([ "$DAEMON_RC" = 0 ] && echo 1 || echo 0)" "код $DAEMON_RC"

# ── без ключа ночной прежний: пробный прогон по снимку идёт до переключения ───
scenario "$SNAP_RED" "$LIVE_GREEN" "всё true"
printf '%s\n' "$FULL_RED" > "$T/out-full"
run_daemon ""
check "11 без ключа — прежний полный прогон gates.sh --всё в живом дереве" \
      "$(yes_no grep -qxF '[--всё]' "$T/gates-args.log")" "доводы: «$(tr '\n' ';' < "$T/gates-args.log")»"
check "11 без ключа — снимка нет" "$([ -e "$T/snap-args.log" ] && echo 0 || echo 1)" \
      "доводы снимка: «$(cat "$T/snap-args.log" 2>/dev/null)»"
check "11 без ключа — писатель стоп-линии не позван" "$([ "$(sl_calls)" = 0 ] && echo 1 || echo 0)" "вызовов $(sl_calls)"
check "11 без ключа — красный итог заводит nightly-gates:red, как прежде" "$(sent 'nightly-gates:red')" \
      "в вести: «$(told)»"

# ── образец harness.conf включает путь по снимку ─────────────────────────────
# Решение Ф3.3а (приёмка пробного ночного): новая установка ночью судит снимок,
# откат — ключ =0 в своём harness.conf. Значение — последнее присваивание в
# образце, как его прочтёт config.sh; ключа нет — пусто, и случай красный.
SAMPLE_CONF="${NIGHTLY_GATES_CONF_UNDER_TEST:-$HERE/../harness/config/harness.conf}"
SAMPLE_VAL="$(sed -n 's/^NIGHTLY_GATES_SNAPSHOT=\([^[:space:]#]*\).*/\1/p' "$SAMPLE_CONF" 2>/dev/null | tail -1)"
check "12 образец harness.conf несёт NIGHTLY_GATES_SNAPSHOT=1" "$([ "$SAMPLE_VAL" = 1 ] && echo 1 || echo 0)" \
      "в $SAMPLE_CONF: «${SAMPLE_VAL:-ключа нет}»"
scenario "$SNAP_RED" "$LIVE_GREEN" "всё true"
run_daemon "$SAMPLE_VAL"
check "12 БОЛЬНОЙ: ключ образца без окружения — ночной идёт по снимку, писатель позван" \
      "$([ -e "$T/snap-args.log" ] && [ "$(sl_calls)" = 1 ] && echo 1 || echo 0)" \
      "доводы снимка: «$(cat "$T/snap-args.log" 2>/dev/null)», вызовов писателя $(sl_calls)"

if [ "$failed" = 0 ]; then echo "ПРОБА ЗЕЛЁНАЯ: случаев $total"; exit 0; fi
echo "ПРОБА КРАСНАЯ: неудач $failed из $total"; exit 1
