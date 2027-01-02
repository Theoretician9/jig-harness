#!/usr/bin/env bash
# Обёртка запуска фонового процесса харнеса: выключатель BACKGROUND_PROCESSES.
#
#   run-background.sh <id> -- <команда> [доводы]
#   run-background.sh --разрешён <id>      # только вопрос: пойдёт ли запуск (rc 0 — да, 1 — нет)
#
# Стоит в каждой строке крона, в ExecStart таймера sentinel и там, где фоновый
# зовёт фоновый. Хуки, панель и помощники её не видят, поэтому «по действию»
# выключатель не гасит. Значение ключа читается ИЗ ФАЙЛА конфига, а не из
# окружения: окружению выключатель не хозяин.
#   on или ключа нет в непустом файле — работает;
#   off, любое иное значение, файла нет / пуст / не читается — выключено:
#   одна строка в вывод задания, process.skip в журнал, выход 0.
# Выключатель харнеса (harness-off.json) сильнее всего ниже: исключения и служба-проверок не помогают.
# Исключения (выключатель.исключения в process-library.yaml) работают при off;
# записи с признаком `запуск: служба-проверок` под этой обёрткой не идут: ключ для них не действует.
set -u
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck disable=SC1091
source "$HERE/lib/config.sh"
# shellcheck disable=SC1091
source "$HERE/lib/events.sh"
# shellcheck disable=SC1091
source "$HERE/lib/install_mark.sh"
konf_zagruzit

# --разрешён <id>: только ответ «пойдёт ли запуск» (rc 0 — да, 1 — погашен), без записи.
# Нужен кнопке ревизии: флаг кнопки снимается, лишь если запуск не будет погашен.
probe_only=0
if [ "${1:-}" = "--разрешён" ] && [ "$#" -eq 2 ]; then
    probe_only=1; set -- "$2" -- true
fi
if [ "$#" -lt 3 ] || [ "$2" != "--" ]; then
    echo "run-background.sh <id> -- <команда> [доводы]" >&2
    exit 2
fi
id="$1"; shift 2
# id идёт в JSON строкой: лишнее заменяем, чтобы запись не ломалась.
id_json="${id//[^A-Za-z0-9._-]/_}"
# Журнал запусков судит сторож меток. Проба установки (шаг 13) гоняет демонов до
# входа владельца, и их rc≠0 там стал бы ложным «демон падает»: ей — свой каталог.
runs_dir="${HARNESS_RUNS_DIR:-$LOG_DIR}"

# Одно место пропуска для выключателя харнеса, режима и выключателя фоновых:
# $1 — строка в вывод, $2 — поле записи.
skip_run() {
    [ "$probe_only" -eq 0 ] || exit 1
    echo "$1"
    HARNESS_TASK=- HARNESS_LOG_DIR="$runs_dir" harness_event process-runs scripts/run-background.sh process.skip skipped --json "{\"id\":\"$id_json\",$2}"
    exit 0
}

# Ворота выключателя харнеса (harness-switch.py): файл есть — не работать. Стоят
# ДО исключений выключателя фоновых и службы проверок: «вообще все процессы».
# Файл битый — тоже закрыто: выключенный владельцем харнес не должен подняться.
if [ -e "${HARNESS_SWITCH_STATE_DIR:-$PANEL_STATE_DIR}/harness-off.json" ]; then
    skip_run "[$id] харнес выключен" "\"значение\":\"harness-off\""
fi

conf_dir="$(konf_koren)"
conf_file="${HARNESS_CONF:-$conf_dir/harness.conf}"
install_file="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$conf_dir/install.conf}}"

# Пустой файл — окно `sudo tee` (усечение, потом запись): открывать в нём всё нельзя.
state=on; why=""
if [ ! -r "$conf_file" ] || [ ! -s "$conf_file" ]; then
    state=off; value="?"; why="конфиг не прочитан"
else
    value="$(konf_iz_fajla BACKGROUND_PROCESSES)"
    value="${value#"${value%%[![:space:]]*}"}"; value="${value%"${value##*[![:space:]]}"}"
    if [ -z "$value" ] && ! grep -Eqs '^[[:space:]]*BACKGROUND_PROCESSES=' "$install_file" "$conf_file"; then
        value=on
    fi
    [ "$value" = on ] || state=off
fi

# Режим харнеса (harness/config/modes.yaml): задание вне списка режима погашено, службы
# проверок тоже — выключатель ниже их не гасит, а режим гасит. Питон зовём, только если в файле
# конфига режим записан: без режима цена обёртки та же, что до режимов.
# --разрешён: 1 — погашено.
mode_name="$(konf_iz_fajla HARNESS_MODE)"
if [ -z "$mode_name" ]; then
    mode_why=""
else
mode_why="$(python3 -I "$HERE/lib/harness_modes.py" gated "$id")"
fi

if [ -n "$mode_why" ]; then
    mode_json="${mode_why//[^[:alnum:]._ -]/_}"
    skip_run "[$id] выключено: $mode_why" "\"режим\":\"$mode_json\""
fi

# При off запуск пускают исключение и запись с признаком «служба-проверок» (её гонит
# служба systemd, признак — данные библиотеки). Вопрос — один вызов и только при off:
# старт python с разбором библиотеки стоит ≈90 мс CPU, и при on он лишний.
if [ "$state" = off ] && ! python3 -I "$HERE/lib/process_library.py" runs-when-off "$id"; then
    msg="[$id] выключено выключателем (BACKGROUND_PROCESSES=$value)"
    [ -z "$why" ] || msg="[$id] выключено выключателем (BACKGROUND_PROCESSES=$value, $why)"
    value_json="${value//[^A-Za-z0-9._?-]/_}"
    skip_run "$msg" "\"значение\":\"$value_json\""
fi

# Свой ключ задания (`если_задан` библиотеки) гасит и уже поставленную строку крона: установщик
# строк не снимает, и LIVE_MAP_ENABLED=0 сборщика не останавливал. Python — только заданию с ключом.
library="${HARNESS_PROCESS_LIBRARY:-}"
for candidate in "$HERE/../harness/config/process-library.yaml" "$HERE/../config/process-library.yaml"; do
    [ -n "$library" ] || [ ! -r "$candidate" ] || library="$candidate"
done
gate_key="$(awk -v id="  $id:" '/^  [^ #]/ {here = ($0 == id)} here && $1 == "если_задан:" {print $2; exit}' \
    "$library" 2>/dev/null)"
if [ -n "$gate_key" ] && python3 -I "$HERE/lib/process_library.py" gated-off "$id"; then
    skip_run "[$id] выключено своим ключом $gate_key" "\"ключ\":\"${gate_key//[^A-Za-z0-9_]/_}\""
fi

# Механизм, которым владеет исполнитель поводов (строка в его owned), идёт только
# по его билету: иначе он шёл бы двумя путями — по расписанию и по поводу (M6).
# Только встроенные bash: проверка стоит в каждом запуске, вилка утопила бы цену CPU.
# Возраст билета — по эпохе выдачи в его первой строке: mtime без stat не узнать.
trigger_dir="${TRIGGER_STATE_DIR:-$LOG_DIR/trigger-runner}"
owned_by_triggers() {
    local line
    [ -r "$trigger_dir/owned" ] || return 1
    while IFS= read -r line || [ -n "$line" ]; do
        [ "$line" = "$id" ] && return 0
    done <"$trigger_dir/owned"
    return 1
}
ticket_fresh() {
    local issued=""
    [ -r "$trigger_dir/tickets/$id" ] && read -r issued <"$trigger_dir/tickets/$id"
    [[ "$issued" =~ ^[0-9]+$ ]] && (( EPOCHSECONDS - issued < ${TRIGGER_TICKET_TTL_S:-120} ))
}
if owned_by_triggers; then
    if ! ticket_fresh; then
        [ "$probe_only" -eq 0 ] || exit 1
        echo "[$id] владелец — поводы: запуск по расписанию отклонён"
        HARNESS_TASK=- HARNESS_LOG_DIR="$runs_dir" harness_event process-runs scripts/run-background.sh process.skip skipped --json "{\"id\":\"$id_json\",\"причина\":\"владелец-поводы\"}"
        exit 0
    fi
    # Билет — на один запуск: снят до ребёнка, второй вызов по нему не пройдёт.
    [ "$probe_only" -eq 1 ] || rm -f -- "$trigger_dir/tickets/$id"
fi

[ "$probe_only" -eq 0 ] || exit 0

# Идёт установка: владелец ещё ничего не выбрал. Канал заглушён (tg_send.sh,
# emergency-send.sh), остальное решает сам процесс по HARNESS_INSTALLING.
if install_running "$STATE_DIR"; then
    export HARNESS_INSTALLING=1 HARNESS_CHANNEL_MUTE="идёт установка"
fi

# Ребёнок идёт ФОНОМ с ожиданием: ловушку bash исполняет только после конца
# переднего ребёнка, и TERM обёртке дошёл бы до ребёнка уже после его смерти.
# Фоновый ребёнок неинтерактивного bash игнорирует INT и QUIT, поэтому ему шлём TERM.
child=0; got=""
forward() {
    got=TERM
    [ "$child" -gt 0 ] && kill -TERM "$child" 2>/dev/null
}
trap forward TERM INT HUP

sid="$(ps -o sid= -p $$ 2>/dev/null | tr -d ' ')"
# Запись process.start идёт фоном параллельно ребёнку (она дорога: одна вилка
# на запись); process.end ждёт её по pid, чтобы start в журнале стоял раньше end.
HARNESS_TASK=- HARNESS_LOG_DIR="$runs_dir" harness_event process-runs scripts/run-background.sh process.start ok --json "{\"id\":\"$id_json\",\"pid\":$$,\"sid\":${sid:-0}}" &
start_pid=$!
# CPU дождавшихся потомков берём разностью: запись process.start и ps тоже
# числятся потомками, а сверка В1 ждёт только ребёнка. `times` пишем в файл, а не
# в подстановку: в подстановке она показала бы нули новой вилки.
times_file="$(mktemp)"
children_cpu_ms() {
    times >"$times_file"
    cpu_now_ms=0
    local cu cs v m s
    { read -r _; read -r cu cs; } <"$times_file"
    for v in $cu $cs; do
        m="${v%%m*}"; s="${v#*m}"; s="${s%s}"
        cpu_now_ms=$(( cpu_now_ms + 10#$m * 60000 + 10#${s/./} ))
    done
}
children_cpu_ms; cpu_before_ms=$cpu_now_ms
t0="$EPOCHREALTIME"
"$@" </dev/null &
child=$!
wait "$child"; rc=$?
# Первый wait, прерванный ловушкой, вернул 128+n обёртки, а не rc ребёнка. Повтор
# без проверки «жив ли»: bash помнит статус убранного ребёнка; 127 — статуса нет,
# тогда остаётся rc первого wait.
if [ -n "$got" ]; then
    wait "$child"; rc_again=$?
    [ "$rc_again" -eq 127 ] || rc=$rc_again
fi
t1="$EPOCHREALTIME"

# Секунды: микросекунды целым, без вилок.
us=$(( 10#${t1/./} - 10#${t0/./} ))
elapsed="$(( us / 1000000 )).$(printf '%03d' $(( us % 1000000 / 1000 )))"

children_cpu_ms
cpu_ms=$(( cpu_now_ms - cpu_before_ms ))
rm -f "$times_file"
# CPU снят до wait записи start: недождавшийся потомок в `times` не числится.
wait "$start_pid" 2>/dev/null
cpu_s="$(( cpu_ms / 1000 )).$(printf '%03d' $(( cpu_ms % 1000 )))"

sig=""
if [ -n "$got" ]; then
    sig=TERM
elif [ "$rc" -gt 128 ] && [ "$rc" -le 192 ]; then
    sig="$(kill -l $(( rc - 128 )) 2>/dev/null)"
fi
# След последнего запуска: сторож меток отличает по нему упавшую службу от незапущенной.
# Журнал для этого короток — запуск недельной службы из него уходит раньше срока.
if [ -d "$runs_dir/last-run" ] || mkdir -p "$runs_dir/last-run" 2>/dev/null; then
    printf '%s %s\n' "$EPOCHSECONDS" "$rc" 2>/dev/null >"$runs_dir/last-run/$id_json" || true
fi
outcome=ok; [ "$rc" -eq 0 ] || outcome=error
extra=""; [ -z "$sig" ] || extra=",\"сигнал\":\"$sig\""
HARNESS_TASK=- HARNESS_LOG_DIR="$runs_dir" harness_event process-runs scripts/run-background.sh process.end "$outcome" --json "{\"id\":\"$id_json\",\"pid\":$$,\"rc\":$rc,\"с\":$elapsed,\"cpu_с\":$cpu_s$extra}"
exit "$rc"
