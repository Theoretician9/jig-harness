#!/usr/bin/env bash
# Проба: справка и незнакомый ключ сторожа сессий не запускают обход.
#
# Находка копии 24.12.2026: `session-warden.sh --help` прошёл полный обход под замком — с правом
# ротировать сессию и писать в панель. Обход виден по следам: замок, метка запуска, вызов tmux.
#
# Стенд: свой конфиг и LOG_DIR, подставной tmux (пишет вызовы в файл). Боевой панели не касается.
# Дверь мутаций — HARNESS_SESSION_WARDEN. Имена переменных латиницей.
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/lib/selftest_cases.sh"
WARDEN="${HARNESS_SESSION_WARDEN:-$HERE/../harness/demons/session-warden.sh}"
[ -f "$WARDEN" ] || WARDEN="$HERE/../demons/session-warden.sh"
[ -f "$WARDEN" ] || { echo "ПЛОХО: сторожа нет по пути раскладки — проверять нечего"; exit 1; }
SAMPLE="$HERE/../harness/config/harness.conf"
[ -f "$SAMPLE" ] || SAMPLE="$HERE/../config/harness.conf"

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/project" "$T/projects"
printf '#!/bin/sh\necho "$*" >> "%s"\nexit 1\n' "$T/tmux.calls" > "$T/bin/tmux"
chmod +x "$T/bin/tmux"
cp "$SAMPLE" "$T/harness.conf"
cat >> "$T/harness.conf" <<CONF
AGENT_USER="$(id -un)"
LOG_DIR="$T/log"
PROJECT_DIR="$T/project"
STATE_DIR="$T/state"
HEARTBEAT_DIR="$T/state/heartbeat"
TMUX_SESSION="ключи-$$"
CTX_WINDOW_TOKENS=0
TG_CHAT_ID=""
TG_TOKEN_FILE="/nonexistent"
CONF

# Окно 0 обрывает обход сразу после загрузки конфига: дошёл до него — значит, ключ пропущен.
run() {  # ключи сторожа → OUT, ERR, RC
    RC=0
    env -u TMUX PATH="$T/bin:$PATH" HARNESS_CONF="$T/harness.conf" HARNESS_INSTALL_CONF="$T/harness.conf" \
        HARNESS_PANEL_STATE="$T/state/panel" CLAUDE_PROJECTS_DIR="$T/projects" \
        timeout 120 bash "$WARDEN" "$@" > "$T/out" 2> "$T/err" < /dev/null || RC=$?
    OUT=$(cat "$T/out"); ERR=$(cat "$T/err")
}
has() { [[ "$1" == *"$2"* ]] && echo да || echo нет; }
traces() { { ls -A "$T/log" "$T/state" 2>/dev/null; cat "$T/tmux.calls" 2>/dev/null; } | grep -c . ; }

for key in --help -h; do
    run "$key"
    case_check "$key: код 0" 0 "$RC"
    case_check "$key: справка называет ключ --rotate-now" да "$(has "$OUT" "--rotate-now")"
    case_check "$key: обхода не было" "нет 0" "$(has "$OUT" CTX_WINDOW_TOKENS) $(traces)"
done
for key in --hepl --статус помощь; do
    run "$key"
    case_check "незнакомый «$key»: код 2" 2 "$RC"
    case_check "незнакомый «$key»: назван в ошибке" да "$(has "$ERR" "«$key»")"
    case_check "незнакомый «$key»: обхода не было" "нет 0" "$(has "$OUT" CTX_WINDOW_TOKENS) $(traces)"
done
# Справка обязана знать каждый ключ, который читает код: список берётся разбором сторожа.
KEYS=$(grep -oE '"\$\{1:-\}" = "--[^"]+"' "$WARDEN" | grep -oE -- '--[^"]+' | sort -u)
case_check "ключи вынуты разбором" да "$([ "$(wc -l <<< "$KEYS")" -ge 6 ] && echo да || echo нет)"
run --help
while read -r key; do
    case_check "справка знает ключ $key" да "$(has "$OUT" "  $key")"
done <<< "$KEYS"
run
case_check "контроль: без ключа обход начинается" да "$(has "$OUT" CTX_WINDOW_TOKENS)"
run --kick
case_check "контроль: известный ключ проходит дальше разбора" да "$(has "$OUT" CTX_WINDOW_TOKENS)"

[ "$CASES_FAILED" = 0 ] && { echo "ИТОГ: зелёный ($CASES_PATHS путей)"; exit 0; }
echo "ИТОГ: КРАСНЫЙ ($CASES_FAILED из $CASES_PATHS)"; exit 1
