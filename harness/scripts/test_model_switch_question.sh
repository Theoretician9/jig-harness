#!/usr/bin/env bash
#
# test_model_switch_question.sh — проба подтверждения в scripts/model.sh: Enter уходит только в
# вопрос о смене модели.
#
# ЧТО ОХРАНЯЕТ. После «/model» скрипт жал Enter вслепую или по словам «switch model» где угодно на
# экране. Открытый в этот миг запрос разрешения (rm) получал ответ «Yes» за владельца.
#
# Экраны сняты с Claude Code 2.1.354: fixtures/model-question — вопрос о смене модели и ответ, где он
# процитирован; fixtures/pane-question — чужие вопросы и спокойные экраны.
#
# Стенд: подставные tmux и sudo на PATH, свои LOG_DIR и harness.conf. Экран меняется после Enter,
# которым отправлен «/model», и ещё раз — после следующего Enter (ответ на вопрос).
#
#   bash scripts/test_model_switch_question.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
source "$KOREN/scripts/lib/selftest_cases.sh"
ASKED="$KOREN/scripts/fixtures/model-question"
OTHER="$KOREN/scripts/fixtures/pane-question"
IDLE="$OTHER/calm-idle.txt"
RM="$OTHER/dialog-rm-dangerous.txt"

T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/log" "$T/panel"
printf '#!/usr/bin/env bash\nexec "$@"\n' > "$T/bin/sudo"
cat > "$T/bin/tmux" <<'STUB'
#!/usr/bin/env bash
case "$1" in
    display-message) echo claude ;;
    capture-pane)
        case "$(grep -c '^Enter$' "$STAND/keys")" in
            0) cat "$SCREEN_BEFORE" ;;
            1) cat "$SCREEN_AFTER" ;;
            *) cat "$SCREEN_IDLE" ;;
        esac ;;
    send-keys) printf '%s\n' "${@: -1}" >> "$STAND/keys" ;;
esac
exit 0
STUB
chmod +x "$T/bin/tmux" "$T/bin/sudo"

run() {  # экран до «/model», экран после него, доводы model.sh → RC, KEYS, OUT
    local before="$1" after="$2"; shift 2
    : > "$T/keys"; : > "$T/log/model-switch.jsonl"
    printf 'LOG_DIR="%s"\nAGENT_START_CMD="claude --model opus"\n' "$T/log" > "$T/harness.conf"
    RC=0
    OUT=$(env -u TMUX PATH="$T/bin:$PATH" STAND="$T" SCREEN_BEFORE="$before" SCREEN_AFTER="$after" \
        SCREEN_IDLE="$IDLE" TMUX_SESSION=stand LOG_DIR="$T/log" HARNESS_LOG_DIR="$T/log" \
        HARNESS_CONF="$T/harness.conf" HARNESS_INSTALL_CONF="$T/harness.conf" \
        HARNESS_PANEL_STATE="$T/panel" PANE_ENTER_DELAY=0.1 \
        timeout 150 bash "$KOREN/scripts/model.sh" "$@" 2>&1) || RC=$?
    KEYS=$(paste -sd' ' "$T/keys")
}
saved() { grep -c -- '--model sonnet' "$T/harness.conf"; }
journal() { grep -c . "$T/log/model-switch.jsonl"; }

for mode in "" --только-сессия; do
    way="${mode:-с записью}"
    echo "── model.sh ${mode:+$mode }sonnet ──"
    for screen in model-switch model-switch-80x24; do
        run "$IDLE" "$ASKED/$screen.txt" $mode sonnet
        case_check "$way: $screen — подтверждён одним Enter" "0 /model sonnet Enter Enter" "$RC $KEYS"
    done
    case_check "$way: смена записана в журнал" 1 "$(journal)"

    run "$RM" "$RM" $mode sonnet
    case_check "$way: открыт запрос на rm — ни «/model», ни Enter, код 3" "3 " "$RC $KEYS"
    case_check "$way: отказ назван словами" да "$(text_has "$OUT" 'вопрос на экране' && echo да || echo нет)"
    case_check "$way: отказ не выдан за смену — журнал и конфиг прежние" "0 0" "$(journal) $(saved)"

    for screen in dialog-rm-dangerous dialog-model; do
        run "$IDLE" "$OTHER/$screen.txt" $mode sonnet
        case_check "$way: $screen открылся после «/model» — Enter ему не послан, код 3" \
            "3 /model sonnet Enter" "$RC $KEYS"
        case_check "$way: $screen после «/model» — журнал и конфиг прежние" "0 0" "$(journal) $(saved)"
    done

    run "$IDLE" "$ASKED/model-quote.txt" $mode sonnet
    case_check "$way: вопрос процитирован — второго Enter нет" "0 /model sonnet Enter" "$RC $KEYS"
done
run "$IDLE" "$ASKED/model-switch.txt" sonnet
case_check "выбор владельца записан в команду запуска" 1 "$(saved)"

mkdir -p "$T/tree/harness/config"
cp -r "$KOREN/scripts" "$T/tree/scripts"
mv "$T/tree/scripts/lib/models.sh" "$T/tree/models.sh.away"
RC=0; OUT=$(HARNESS_CONF="$T/harness.conf" HARNESS_INSTALL_CONF="$T/harness.conf" \
    bash "$T/tree/scripts/model.sh" --список 2>&1) || RC=$?
case_check "нет lib/models.sh — отказ с именем файла, а не свой список имён" "1 да" \
    "$RC $(text_has "$OUT" 'lib/models.sh' && echo да || echo нет)"

echo
if [ "$CASES_FAILED" = 0 ]; then echo "SELFTEST: зелёный (случаев $CASES_PATHS)"; exit 0; fi
echo "SELFTEST: КРАСНЫЙ (случаев $CASES_PATHS, провалов $CASES_FAILED)"; exit 1
