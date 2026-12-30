#!/usr/bin/env bash
# Переход при лимите аккаунта без хода модели — стенд сторожа сессий
# (спека перехода при лимите без модели, §4.2, §9: С-1, С-6).
#
# Что держат пробы. Дверь автоперехода разбудила сторожа: выбор есть (--ждёт =
# 0, цель beta), ротация ради аккаунта. Под лимитом ключа смены ход модели не
# начинается, и поручение «перезапиши STATE.md…» уходит в пустоту, а сторож
# ждёт его до ROTATE_FINISH_TIMEOUT_SEC. Беды, которые здесь ловятся: старой
# смене в лимите подано поручение «[сторож сессий, автоматическая ротация»;
# преемник поднят с первым сообщением, которое молчит о том, что передачи нет;
# переход ждёт три минуты молчания смены поверх живого «--в-лимите» = 0; выбор
# владельца кнопкой при свободном ключе потерял поручение модели.
#
# Срез Ф1а: сторож НАСТОЯЩИЙ (копия в дереве стенда), дверь account-switch.py —
# подставная: --ждёт отвечает 0 и «beta», --в-лимите — кодом случая, --итог — 0,
# каждый вызов пишется в журнал. Слепка ещё нет (Ф2): первое сообщение преемнику
# обязано назвать это словами «слепок не снят». Полный стенд Task 1.0 (подставной
# claude alpha/beta, API на 127.0.0.1, цикл limit-watch, С-2) — следующий срез.
#
# Срез Ф1б (§4.2 а, б и Н-2). С-9а: лок сторожа держит «плановый прогон» (bash),
# а дверь будит сторожа (--account-switch) — разбуженный ждёт лок со строкой
# «жду лок» и переходит, а не выходит молча до следующего cron. С-9б: поручение
# подано (ключ был свободен), и ключ упал в лимит — ход не придёт, сторож
# выходит из ожидания хода по живому «--в-лимите» = 0, а не по сроку; С-9в — то же
# на тяжёлом пути rotate_full. С-9г: разбуженный не дождался лока, а журнал говорит
# «ротация идёт» — ни «/exit» в смену, ни вести «агент попросил ротацию». С-10:
# помощник старой смены стоит в лимите — старую не закрывают: «/exit» не введён,
# сессия <имя>-old-* жива, флаг «дорабатывает» стоит; и тогда, когда стоит он
# дольше HELPER_HUNG_MIN (судья называет его «зависшим», а он ждёт сброса окна).
#
# Срез Ф2 (§5.3, §5.4). С-1а/б/в: сторож снимает механический слепок
# (shift-snapshot.py) — файл docs/handover/SNAPSHOT-*.md в проекте стенда с семью
# полями, его путь — в первой строке первого сообщения преемнику, раньше пинка
# «Ты — новая сессия». С-1г: слепок упал — преемник поднят всё равно, первое
# сообщение говорит «слепок не снят: <причина>», в журнале ротаций событие
# snapshot_failed.
#
# Срез Ф5 (§8.2, §10). Ф5а–в: копия старого образца — harness.conf пуст, install.conf
# называет только PROJECT_DIR/LOG_DIR/STATE_DIR, ни LIMIT_*, ни каталога панели в окружении —
# limit-watch проходит обход на умолчаниях кода (90 / 101 / 15). Ф5г–з: копия с 0 или 1
# профилем — владельцу ОДНА весть «Автопереход при лимите выключен: заведено аккаунтов — N»,
# повторов нет, второй профиль её снимает, отказ канала — повтор до доставки.
#
# Стенд свой: временный каталог, свой сервер tmux (-L), свои LOG_DIR,
# panel-state, транскрипты, канал; дерево стенда — копия сторожа и ссылки на
# скрипты харнеса, кроме двери. Боевые ключи, state.json, канал и живой tmux не
# трогаются.
#
# Дверь мутаций: HARNESS_SESSION_WARDEN — путь к испорченной копии сторожа.
# Дверь слепка: SHIFT_SNAPSHOT_UNDER_TEST — сторож зовёт скрипт слепка по ней
# (С-1г подставляет падающий скрипт).
#
#   bash scripts/test_limit_switch_e2e.sh
# Код возврата: 0 — все случаи прошли, 1 — есть упавший, 2 — стенд не встал.
set -uo pipefail
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
source "$HERE/lib/selftest_cases.sh"

WARDEN="${HARNESS_SESSION_WARDEN:-$HERE/../harness/demons/session-warden.sh}"
[ -f "$WARDEN" ] || WARDEN="$HERE/../demons/session-warden.sh"
[ -f "$WARDEN" ] || { echo "ПРОБА СЛОМАНА: сторожа нет по пути раскладки"; exit 2; }
SEED=""
for c in "$HERE/../config/harness.conf" "$HERE/../harness/config/harness.conf"; do
    [ -f "$c" ] && { SEED="$c"; break; }
done
[ -n "$SEED" ] || { echo "ПРОБА СЛОМАНА: образца harness.conf нет"; exit 2; }

STAND=$(mktemp -d "${TMPDIR:-/tmp}/limit-switch-e2e-XXXXXX")
REAL_TMUX="$(command -v tmux)"
SOCK_NAME="limit-switch-e2e-$$"
unset TMUX TMUX_PANE CLAUDE_CODE_OAUTH_TOKEN HARNESS_ACCOUNT_DIR
export TMUX_TMPDIR="$STAND/tmux"
mkdir -p "$STAND/tmux-bin" "$TMUX_TMPDIR"
printf '#!/bin/sh\nexec "%s" -L "%s" "$@"\n' "$REAL_TMUX" "$SOCK_NAME" > "$STAND/tmux-bin/tmux"
chmod +x "$STAND/tmux-bin/tmux"
export PATH="$STAND/tmux-bin:$PATH"
trap '"$REAL_TMUX" -L "$SOCK_NAME" kill-server 2>/dev/null; rm -rf "$STAND"' EXIT
# Панель сама гасит свой сервер, когда прогона или каталога стенда не стало.
# shellcheck disable=SC1091
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/test_helpers.sh"

# ── дерево стенда: копия сторожа, скрипты харнеса ссылками, дверь подставная ──
# Сторож находит скрипты от СВОЕГО пути (WARDEN_HOME/../../scripts), поэтому
# подставная дверь доезжает до него только через копию дерева.
TREE="$STAND/tree"
mkdir -p "$TREE/harness/demons" "$TREE/scripts"
cp "$WARDEN" "$TREE/harness/demons/session-warden.sh"
for f in "$HERE"/*; do
    [ "$(basename "$f")" = account-switch.py ] || ln -s "$f" "$TREE/scripts/$(basename "$f")"
done
cat > "$TREE/scripts/account-switch.py" <<'DOOR'
import os, sys
вызов = " ".join(sys.argv[1:])
with open(os.environ["E2E_DOOR_LOG"], "a", encoding="utf-8") as f:
    f.write(вызов + "\n")
if "--ждёт" in sys.argv:
    print("beta")
    sys.exit(0)
if "--в-лимите" in sys.argv:
    sys.exit(int(open(os.environ["E2E_DOOR_VL"]).read().strip()))
if "--итог" in sys.argv:
    sys.exit(0)
sys.exit(1)
DOOR

# Один случай = свой каталог, своя панель, один прогон сторожа.
# $1 = имя, $2 = ключ смены в лимите (1/0), $3 = сек назад успешный ответ,
# $4 = сек назад отказ 429 («нет» — отказа нет), $5 = передача написана (1/0),
# $6 = ROTATE_SUCCESSOR (1 — преемник рядом, обновить_роль; 0 — тяжёлый путь rotate_full),
# $7 = сек назад последний отказ 429 помощника старой смены, стоящего в лимите («нет» — помощника нет).
# Условия Ф1б — переменными случая (пусто — как раньше):
#   CASE_ARGS — довод сторожу (--account-switch: разбужен дверью, процесс уже отвязан);
#   CASE_LOCK_HOLD — сек держать лок сторожа «плановым прогоном» (bash) до и во время прогона;
#   CASE_FINISH_TIMEOUT — ROTATE_FINISH_TIMEOUT_SEC случая;
#   CASE_LIMIT_AFTER_PROMPT=1 — на поручение ход не кончается, а ключ падает в лимит (--в-лимите → 0);
#   CASE_LOCK_WAIT — ACCOUNT_LOCK_WAIT_SEC случая (сколько разбуженный дверью ждёт лок);
#   CASE_ROTATION_RUNNING=1 — в журнале ротаций свежий rotate_command: смену ведёт другой прогон;
#   CASE_SNAPSHOT — путь скрипта слепка для сторожа (SHIFT_SNAPSHOT_UNDER_TEST; пусто — настоящий).
run_case() {
    local name="$1" limited="$2" answer="$3" refusal="$4" handover="$5" successor="${6:-1}" helper_refusal="${7:-нет}" T pane tr_dir t0
    T="$STAND/$name"; pane="lse-$name-$$"
    tr_dir="$T/projects/${T//\//-}-project"
    mkdir -p "$T/project/scripts/lib" "$tr_dir" "$T/log/inbox/обработано" "$T/state/panel-state" \
             "$T/state/account" "$T/bin"
    for f in work-queue.py limit_mark.py limit-in-log.py stall-in-log.py pause.py; do
        cp "$HERE/$f" "$T/project/scripts/"
    done
    cp "$HERE"/lib/*.py "$HERE/lib/config.sh" "$T/project/scripts/lib/"
    cat > "$T/project/scripts/tg_send.sh" <<KANAL
#!/usr/bin/env bash
for A in "\$@"; do
    case "\$A" in --*) continue ;; esac
    printf '%s\n' "\$A" >> "$T/kanal.txt"
    break
done
KANAL
    # Судья передачи стенда: в лимите смена её написать не может.
    if [ "$handover" = 1 ]; then
        printf '#!/usr/bin/env bash\necho "передача стенда: написана"\nexit 0\n' > "$T/project/scripts/handover-check.sh"
    else
        printf '#!/usr/bin/env bash\necho "передачи нет"\nexit 1\n' > "$T/project/scripts/handover-check.sh"
    fi
    printf '#!/usr/bin/env bash\necho "задача стенда, шаг стенда"\n' > "$T/demon.sh"
    printf '#!/usr/bin/env bash\necho отвязан >> "%s"\n' "$T/detached.txt" > "$T/bin/setsid"
    # Ожидание хода сторож ведёт шагами `sleep 30`: до «/exit» каждый оставляет строку.
    cat > "$T/bin/sleep" <<SLEEP
#!/usr/bin/env bash
[ "\$1" != 30 ] || grep -qx /exit "$T/pane-old.txt" || echo шаг >> "$T/wait-steps.txt"
exec "$(command -v sleep)" "\$@"
SLEEP
    # Код ответа «--в-лимите»: 0 — ключ смены в лимите, 1 — свободен.
    printf '%s\n' "$(( 1 - limited ))" > "$T/door-vl"
    # Смена в лимите на поручение хода не заканчивает (ход не начинается вовсе);
    # смена со свободным ключом — заканчивает: метки хука Stop.
    # Ключ упал в лимит после поручения: хода нет, дверь отвечает «в лимите».
    # Весть «Преемник поднят» дорабатывающей в лимите — новый ход, тут же 429:
    # хук Stop пишет метку, и «ход закончен» у ветки доработки правдив.
    cat > "$T/old-agent.sh" <<OLD
while IFS= read -r line; do
    printf '%s\n' "\$line" >> "$T/pane-old.txt"
    case "\$line" in
        *"Пора менять"*)
            if [ "${CASE_LIMIT_AFTER_PROMPT:-0}" = 1 ]; then echo 0 > "$T/door-vl"
            elif [ "$limited" != 1 ]; then ( sleep 2; date +%s > "$T/log/turn-end.stamp"; date +%s > "$T/log/turn-end.proba.stamp" ) &
            fi ;;
        *"Преемник поднят"*) [ "$helper_refusal" = нет ] || date +%s > "$T/log/turn-end.proba.stamp" ;;
        /exit) exit 0 ;;
    esac
done
OLD
    cat > "$T/successor-agent.sh" <<NEW
while IFS= read -r line; do
    printf '%s\n' "\$line" >> "$T/pane-new.txt"
    case "\$line" in
        *"новая сессия"*)
            printf '{"type":"user","timestamp":"%s","sessionId":"succ-0002","entrypoint":"cli","cwd":"/stand","message":{"role":"user","content":"пинок"}}\n' \
                "\$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$tr_dir/succ-0002.jsonl" ;;
    esac
done
NEW
    printf '#!/usr/bin/env bash\nexec -a claude bash %q\n' "$T/successor-agent.sh" > "$T/successor-start"
    chmod +x "$T/project/scripts/tg_send.sh" "$T/project/scripts/handover-check.sh" "$T/demon.sh" \
        "$T/bin/setsid" "$T/bin/sleep" "$T/successor-start"
    # Переключение записала дверь автоперехода (или кнопка владельца): state стенда.
    if [ "$limited" = 1 ]; then
        printf '{"запуск": "beta", "переключение": {"авто": true, "причина": "alpha в лимите", "откат": false}}\n'
    else
        printf '{"запуск": "beta", "переключение": {"авто": false, "откат": false}}\n'
    fi > "$T/state/account/state.json"

    cp "$SEED" "$T/harness.conf"
    cat >> "$T/harness.conf" <<CONF
AGENT_USER="$(id -un)"
LOG_DIR="$T/log"
PROJECT_DIR="$T/project"
STATE_DIR="$T/state"
HEARTBEAT_DIR="$T/state/heartbeat"
PANEL_STATE_DIR="$T/state/panel-state"
TMUX_SESSION="$pane"
AGENT_START_CMD="$T/successor-start"
AGENT_START_TIMEOUT_SEC=30
SERVICE_LOCKS_SUBDIR="проверка"
ACTIVE_LINE="hr"
CTX_WINDOW_TOKENS=400000  # не-секрет: размер окна модели в токенах, а не ключ
MAX_COMPACTS=5
ROTATE_SUCCESSOR=$successor
ROTATE_NEEDS_OWNER=0
ROTATE_WITHOUT_HANDOVER=0
ROTATE_IDLE_SEC=0
ROTATE_FINISH_TIMEOUT_SEC=${CASE_FINISH_TIMEOUT:-120}
ACCOUNT_LOCK_WAIT_SEC=${CASE_LOCK_WAIT:-120}
ROTATE_EXIT_WAIT_SEC=30
ROTATE_FLAG_STALE_MIN=30
ROTATE_FINISHING_MAX_MIN=360
LIMIT_SAY_MIN=3
HELPER_FRESH_MIN=20
HELPER_HUNG_MIN=120
SILENCE_MAX_MIN=30
PULSE_MAX_MIN=30
PULSE_OWNER_MIN=60
LIMIT_STALL_MIN=20
TG_CHAT_ID=""
TG_TOKEN_FILE="/nonexistent"
AUTO_REBOOT_IN_ROTATION=0
REBOOT_CMD=""
CONF

    python3 - "$tr_dir" "$answer" "$refusal" "$helper_refusal" <<'PY'
import datetime, json, os, sys, time
folder, answer, refusal, helper_refusal = sys.argv[1:5]
now = time.time()
def ts(ago):
    return datetime.datetime.fromtimestamp(now - int(ago), datetime.timezone.utc).isoformat().replace("+00:00", "Z")
def rec(kind, ago, **extra):
    r = {"type": kind, "timestamp": ts(ago), "sessionId": "proba", "entrypoint": "cli", "cwd": "/stand"}
    r.update(extra)
    return r
lines = [rec("user", int(answer) + 5, message={"role": "user", "content": "задача"}),
         rec("assistant", answer, message={"role": "assistant", "content": [{"type": "text", "text": "делаю"}]})]
if refusal != "нет":
    lines.append(rec("assistant", refusal, error="rate_limit", isApiErrorMessage=True, apiErrorStatus=429,
                     resetsAt=int(now) + 7200,
                     message={"model": "<synthetic>", "content": [{"type": "text", "text": "API Error: Rate limit reached"}]}))
helper = "a0123456789abcdef"
if helper_refusal != "нет":
    # Помощник запущен фоном три часа назад, уведомления о конце нет: идёт; его
    # последняя запись — отказ 429 с часом сброса впереди: стоит в лимите.
    lines[1:1] = [
        rec("assistant", 10800, message={"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_stand_" + helper, "name": "Agent",
             "input": {"description": "проба-помощник", "prompt": "задание стенда", "run_in_background": True}}]}),
        rec("user", 10800, message={"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_stand_" + helper, "content": "Async agent launched successfully."}]},
            toolUseResult={"status": "async_launched", "agentId": helper, "description": "проба-помощник"})]
    sub = os.path.join(folder, "proba", "subagents")
    os.makedirs(sub, exist_ok=True)
    hp = os.path.join(sub, "agent-" + helper + ".jsonl")
    with open(hp, "w", encoding="utf-8") as f:
        for r in (rec("assistant", int(helper_refusal) + 60, agentId=helper, isSidechain=True,
                      message={"role": "assistant", "content": [{"type": "text", "text": "Шаг сделан."}]}),
                  rec("assistant", helper_refusal, agentId=helper, isSidechain=True, error="rate_limit",
                      isApiErrorMessage=True, apiErrorStatus=429, resetsAt=int(now) + 7200,
                      message={"model": "<synthetic>", "content": [{"type": "text", "text": "API Error: Rate limit reached"}]})):
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(hp[:-len(".jsonl")] + ".meta.json", "w", encoding="utf-8") as f:
        json.dump({"description": "проба-помощник"}, f, ensure_ascii=False)
with open(os.path.join(folder, "proba.jsonl"), "w", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in lines)
PY
    printf '%s\n' '{"queue": [], "lines": [{"id": "hr", "tasks": [{"id": "hr.a", "status": "wip"}]}]}' > "$T/project/dev-map.yaml"
    : > "$T/wait-steps.txt"; : > "$T/pane-old.txt"; : > "$T/pane-new.txt"; : > "$T/kanal.txt"; : > "$T/door.log"

    tmux new-session -d -s "$pane" -c "$T/project" "$(stand_pane_cmd "exec -a claude bash $T/old-agent.sh")"
    sleep 0.5
    [ "$(tmux display-message -p -t "=$pane:" '#{pane_current_command}')" = claude ] \
        || { echo "ПРОБА СЛОМАНА: $name — подставная смена не встала в панель"; exit 2; }
    tmux display-message -p -t "=$pane:" '#{pane_pid}' > "$T/old.pid"

    # Журнал ротаций — с первой строки: событие «идущей ротации» кладёт случай сам.
    if [ "${CASE_ROTATION_RUNNING:-0}" = 1 ]; then
        jq -cn --arg ts "$(date -Is)" '{ts:$ts, event:"rotate_command", session:"proba", detail:"стенд: смену ведёт плановый прогон"}' \
            > "$T/log/rotation.jsonl"
    fi
    if [ -n "${CASE_LOCK_HOLD:-}" ]; then
        # «Плановый прогон» держит лок сторожа: процесс bash, как настоящий прогон;
        # sleep лок не наследует — держатель у fuser один.
        mkdir -p "$T/log/locks/проверка"
        bash -c 'exec 8>> "$1"; flock 8; : > "$2"; sleep "$3" 8>&-' _ \
            "$T/log/locks/проверка/session-warden.lock" "$T/lock-held" "$CASE_LOCK_HOLD" &
        for _ in $(seq 50); do [ -e "$T/lock-held" ] && break; sleep 0.1; done
        [ -e "$T/lock-held" ] || { echo "ПРОБА СЛОМАНА: $name — стенд не взял лок сторожа"; exit 2; }
    fi
    t0=$(date +%s)
    env -u TMUX -u CLAUDE_CODE_SESSION_ID PATH="$T/bin:$PATH" WARDEN_DETACHED=1 \
        HARNESS_CONF="$T/harness.conf" HARNESS_INSTALL_CONF="$T/harness.conf" \
        HARNESS_ACCOUNT_DIR="$T/state/account" E2E_DOOR_LOG="$T/door.log" E2E_DOOR_VL="$T/door-vl" \
        HARNESS_ACTIVE_LINE=hr PANE_ENTER_DELAY=0.2 AGENT_WAKE_DELAY=0 \
        HARNESS_PANEL_STATE="$T/state/panel-state" CLAUDE_PROJECTS_DIR="$T/projects" CLAUDE_DEMON_SH="$T/demon.sh" \
        SHIFT_SNAPSHOT_UNDER_TEST="${CASE_SNAPSHOT:-${SHIFT_SNAPSHOT_UNDER_TEST:-}}" \
        timeout -k 5 400 bash "$TREE/harness/demons/session-warden.sh" ${CASE_ARGS:-} > "$T/log/run.1" 2>&1 < /dev/null
    echo $? > "$T/rc"
    echo $(( $(date +%s) - t0 )) > "$T/elapsed"
    sleep 1
    # Лок, занятый «плановым прогоном», — условие случая: молчаливый выход сторожа
    # здесь не поломка стенда, а провал, его судят проверки случая.
    [ -n "${CASE_LOCK_HOLD:-}" ] || grep -q 'нужна ротация' "$T/log/run.1" \
        || { echo "ПРОБА СЛОМАНА: $name — сторож не дошёл до ротации (код $(cat "$T/rc"))"; tail -20 "$T/log/run.1"; exit 2; }
    # След решения сторожа — в журнал пробы: красный случай читается без стенда.
    grep -E 'нужна ротация|дверь ротации|ОТМЕНЕНА|поручение|преемник|слепок|лок|дорабатывающая|принудительно' "$T/log/run.1" | head -8 | sed 's/^/    след: /'
}

# Итог случая одной строкой полей — каждая проверка судит своё поле.
successor_up() {  # $1 = имя → да|нет: в панели TMUX_SESSION другой процесс claude
    local T="$STAND/$1" pane="lse-$1-$$" pid
    pid=$(tmux display-message -p -t "=$pane:" '#{pane_pid}' 2>/dev/null || true)
    [ -n "$pid" ] && [ "$pid" != "$(cat "$T/old.pid")" ] \
        && [ "$(tmux display-message -p -t "=$pane:" '#{pane_current_command}' 2>/dev/null)" = claude ] \
        && echo да || echo нет
}
prompt_count() { grep -c '\[сторож сессий, автоматическая ротация' "$STAND/$1/pane-old.txt"; }
first_msg_says() { head -1 "$STAND/$1/pane-new.txt" | grep -q "$2" && echo да || echo нет; }
asked() { grep -c -- "$2" "$STAND/$1/door.log"; }
fast() { [ "$(cat "$STAND/$1/elapsed")" -le "$2" ] && echo да || echo "нет ($(cat "$STAND/$1/elapsed") с)"; }
# Ожидание хода часами самого сторожа, а не стеной: на занятой машине стена растёт, шаги — нет.
wait_steps() { grep -c . "$STAND/$1/wait-steps.txt"; }
waited_steps() { local n; n=$(wait_steps "$1"); [ "$n" -ge 1 ] && [ "$n" -le "$2" ] && echo да || echo "нет ($n шагов по 30 с)"; }
old_alive() { tmux ls -F '#{session_name}' 2>/dev/null | grep -q "^lse-$1-$$-old-" && echo да || echo нет; }
exit_typed() { grep -cx '/exit' "$STAND/$1/pane-old.txt"; }
# Слепок случая: SNAPSHOT-*.md в docs/handover проекта стенда.
snapshot_of() { find "$STAND/$1/project/docs/handover" -maxdepth 1 -name 'SNAPSHOT-*.md' 2>/dev/null | head -1; }
snapshot_count() { find "$STAND/$1/project/docs/handover" -maxdepth 1 -name 'SNAPSHOT-*.md' 2>/dev/null | wc -l; }
snapshot_fields() {  # $1 = имя → имена полей слепка через «|»
    local f; f=$(snapshot_of "$1")
    [ -n "$f" ] && grep -E '^## [0-9]+\. ' "$f" | sed 's/^## //' | paste -sd'|'
}
SNAPSHOT_FIELDS="1. Шапка|2. Git|3. Работа|4. Канал|5. Помощники|6. Хвост смены|7. Ссылки"
# Путь слепка — в первой строке первого сообщения преемнику и раньше пинка «новая сессия».
first_msg_names_snapshot() {  # $1 = имя → да|нет
    local f line; f=$(snapshot_of "$1"); line=$(head -1 "$STAND/$1/pane-new.txt")
    [ -n "$f" ] || { echo "нет (слепка нет)"; return; }
    case "$line" in *"Слепок её состояния: $f"*) ;; *) echo "нет (путь не назван)"; return ;; esac
    case "${line%%"Слепок её состояния: $f"*}" in *"новая сессия"*) echo "нет (путь после пинка)" ;; *) echo да ;; esac
}
snapshot_event() { grep -c '"event":"snapshot_failed"' "$STAND/$1/log/rotation.jsonl" 2>/dev/null || true; }
flag_stage() { jq -r '.["этап"] // "нет"' "$STAND/$1/state/panel-state/rotation-waits-helpers.json" 2>/dev/null || echo нет; }

echo "── С-1а: смена на alpha в лимите, молчит 10 мин; дверь: --в-лимите = 0 ──"
run_case c1a 1 600 300 0
case_check "С-1а: преемник поднят (в панели другой процесс claude)" да "$(successor_up c1a)"
case_check "С-1а: живая дверь спрошена «--в-лимите» (у живого пути)" да "$([ "$(asked c1a --в-лимите)" -ge 1 ] && echo да || echo нет)"
case_check "С-1а: старой смене НЕ подано «[сторож сессий, автоматическая ротация»" 0 "$(prompt_count c1a)"
case_check "С-1а: слепок SNAPSHOT-*.md снят в docs/handover проекта" 1 "$(snapshot_count c1a)"
case_check "С-1а: в слепке все 7 полей §5.2" "$SNAPSHOT_FIELDS" "$(snapshot_fields c1a)"
case_check "С-1а: первая строка первого сообщения преемнику называет путь слепка" да "$(first_msg_names_snapshot c1a)"
case_check "С-1а: первое сообщение начинается с «[сторож сессий] Переход на аккаунт beta»" да "$(head -1 "$STAND/c1a/pane-new.txt" | grep -q '^\[сторож сессий\] Переход на аккаунт beta' && echo да || echo нет)"
case_check "С-1а: события snapshot_failed нет" 0 "$(snapshot_event c1a)"
case_check "С-1а: поручение не ждали — шагов ожидания хода 0" 0 "$(wait_steps c1a)"
case_check "С-1а: итог перехода спрошен у двери после подъёма" да "$([ "$(asked c1a --итог)" -ge 1 ] && echo да || echo нет)"

echo "── С-1б: отказ 20 с назад, смена отвечала 30 с назад (дверь разбудила сразу, §3.1 п. 2) ──"
run_case c1b 1 30 20 0
case_check "С-1б: преемник поднят без трёх минут молчания смены" да "$(successor_up c1b)"
case_check "С-1б: старой смене НЕ подано «[сторож сессий, автоматическая ротация»" 0 "$(prompt_count c1b)"
case_check "С-1б: первая строка первого сообщения преемнику называет путь слепка" да "$(first_msg_names_snapshot c1b)"

echo "── С-1в: то же, что С-1а, на тяжёлом пути (ROTATE_SUCCESSOR=0, rotate_full) ──"
run_case c1v 1 600 300 0 0
case_check "С-1в: сторож пошёл тяжёлым путём (способ смены: full)" да "$(grep -q 'способ смены: full' "$STAND/c1v/log/run.1" && echo да || echo нет)"
case_check "С-1в: старой смене подан прямой «/exit»" да "$(grep -qx '/exit' "$STAND/c1v/pane-old.txt" && echo да || echo нет)"
case_check "С-1в: старой смене НЕ подано «[сторож сессий, автоматическая ротация»" 0 "$(prompt_count c1v)"
case_check "С-1в: преемник поднят (в панели другой процесс claude)" да "$(successor_up c1v)"
case_check "С-1в: слепок SNAPSHOT-*.md снят и на тяжёлом пути" 1 "$(snapshot_count c1v)"
case_check "С-1в: первая строка первого сообщения преемнику называет путь слепка" да "$(first_msg_names_snapshot c1v)"

echo "── С-1г: то же, что С-1а, а скрипт слепка падает (дверь SHIFT_SNAPSHOT_UNDER_TEST) ──"
printf 'import sys\nprint("стенд: слепок упал на диске", file=sys.stderr)\nsys.exit(3)\n' > "$STAND/broken-snapshot.py"
CASE_SNAPSHOT="$STAND/broken-snapshot.py" run_case c1g 1 600 300 0
case_check "С-1г: преемник поднят — работа без слепка лучше простоя" да "$(successor_up c1g)"
case_check "С-1г: первое сообщение преемнику говорит «слепок не снят: <причина скрипта>»" да "$(first_msg_says c1g 'слепок не снят: стенд: слепок упал на диске')"
case_check "С-1г: событие snapshot_failed в журнале ротаций" 1 "$(snapshot_event c1g)"
case_check "С-1г: старой смене НЕ подано «[сторож сессий, автоматическая ротация»" 0 "$(prompt_count c1g)"

echo "── С-6: выбор владельца кнопкой, ключ не в лимите (--в-лимите = 1) — прежний путь ──"
run_case c6 0 30 нет 1
case_check "С-6: старой смене подано поручение «[сторож сессий, автоматическая ротация» ровно раз" 1 "$(prompt_count c6)"
case_check "С-6: преемник поднят" да "$(successor_up c6)"
case_check "С-6: первое сообщение преемнику о слепке молчит" нет "$(first_msg_says c6 'слепок')"
case_check "С-6: слепок не снят — передачу пишет модель" 0 "$(snapshot_count c6)"

echo "── С-9а: лок сторожа 20 с держит плановый прогон, дверь будит (--account-switch) ──"
CASE_ARGS=--account-switch CASE_LOCK_HOLD=20 run_case c9a 1 600 300 0
case_check "С-9а: разбуженный сторож написал «жду лок», а не вышел молча" да "$(grep -q 'жду лок' "$STAND/c9a/log/run.1" && echo да || echo нет)"
case_check "С-9а: лок дождался, а не пересоздал (файлов «.занят-*» нет)" 0 "$(ls "$STAND/c9a/log/locks/проверка/" | grep -c 'занят-')"
case_check "С-9а: прогон длился не меньше удержания лока (20 с)" да "$([ "$(cat "$STAND/c9a/elapsed")" -ge 20 ] && echo да || echo "нет ($(cat "$STAND/c9a/elapsed") с)")"
case_check "С-9а: преемник поднят ≤ 120 с после отпускания лока" да "$([ "$(successor_up c9a)" = да ] && [ "$(cat "$STAND/c9a/elapsed")" -le 140 ] && echo да || echo нет)"
case_check "С-9а: старой смене НЕ подано «[сторож сессий, автоматическая ротация»" 0 "$(prompt_count c9a)"

echo "── С-9б: выбор кнопкой при свободном ключе, после поручения ключ упал в лимит ──"
CASE_LIMIT_AFTER_PROMPT=1 CASE_FINISH_TIMEOUT=240 run_case c9b 0 30 нет 1
case_check "С-9б: поручение подано (ключ был свободен)" 1 "$(prompt_count c9b)"
case_check "С-9б: преемник поднят" да "$(successor_up c9b)"
case_check "С-9б: ожидание хода кончилось по «--в-лимите» = 0, не по сроку 240 с (≤ 4 шагов по 30 с)" да "$(waited_steps c9b 4)"
case_check "С-9б: сторож не говорит «срок вышел» — ждать хода под лимитом нечего" нет "$(grep -q 'вышел, а агент ещё в ходу' "$STAND/c9b/log/run.1" && echo да || echo нет)"
case_check "С-9б: «--в-лимите» не чаще раза на шаг 30 с" да "$([ "$(asked c9b --в-лимите)" -le $(( $(cat "$STAND/c9b/elapsed") / 30 + 3 )) ] && echo да || echo "нет ($(asked c9b --в-лимите) вызовов)")"

echo "── С-9в: то же, что С-9б, на тяжёлом пути (ROTATE_SUCCESSOR=0, rotate_full) ──"
CASE_LIMIT_AFTER_PROMPT=1 CASE_FINISH_TIMEOUT=240 run_case c9v 0 30 нет 1 0
case_check "С-9в: сторож пошёл тяжёлым путём (способ смены: full)" да "$(grep -q 'способ смены: full' "$STAND/c9v/log/run.1" && echo да || echo нет)"
case_check "С-9в: поручение подано (ключ был свободен)" 1 "$(prompt_count c9v)"
case_check "С-9в: старой смене введён «/exit»" да "$([ "$(exit_typed c9v)" -ge 1 ] && echo да || echo нет)"
case_check "С-9в: преемник поднят" да "$(successor_up c9v)"
case_check "С-9в: ожидание хода кончилось по «--в-лимите» = 0, не по сроку 240 с (≤ 4 шагов по 30 с)" да "$(waited_steps c9v 4)"

echo "── С-9г: разбуженный дверью не дождался лока (3 с), а журнал говорит «ротация идёт» ──"
CASE_ARGS=--account-switch CASE_LOCK_HOLD=20 CASE_LOCK_WAIT=3 CASE_ROTATION_RUNNING=1 run_case c9g 1 600 300 0 0
case_check "С-9г: сторож сказал, что переход заберёт плановый прогон" да "$(grep -q 'выбор владельца заберёт плановый прогон' "$STAND/c9g/log/run.1" && echo да || echo нет)"
case_check "С-9г: «/exit» в смену не введён — «ротация идёт» не про разбуженного дверью" 0 "$(exit_typed c9g)"
case_check "С-9г: владельцу не ушло «Агент попросил ротацию» — агент ротацию не просил" 0 "$(grep -c 'Агент попросил ротацию' "$STAND/c9g/kanal.txt")"
case_check "С-9г: прогон ≤ 15 с — ждал свои 3 с, а не лок до конца" да "$(fast c9g 15)"

echo "── С-10а: помощник старой смены стоит в лимите 5 мин (идёт по судье) ──"
run_case c10a 1 600 300 0 1 300
case_check "С-10а: преемник поднят" да "$(successor_up c10a)"
case_check "С-10а: старая сессия <имя>-old-* жива" да "$(old_alive c10a)"
case_check "С-10а: «/exit» в старую не введён" 0 "$(exit_typed c10a)"
case_check "С-10а: флаг «дорабатывает» стоит" дорабатывает "$(flag_stage c10a)"

echo "── С-10б: помощник стоит в лимите 150 мин — дольше HELPER_HUNG_MIN, сброс окна впереди ──"
run_case c10b 1 600 300 0 1 9000
case_check "С-10б: преемник поднят" да "$(successor_up c10b)"
case_check "С-10б: старая сессия <имя>-old-* жива" да "$(old_alive c10b)"
case_check "С-10б: «/exit» в старую не введён" 0 "$(exit_typed c10b)"
case_check "С-10б: флаг «дорабатывает» стоит" дорабатывает "$(flag_stage c10b)"

# Антиповтор (ROTATE_COOLDOWN_MIN) держит повтор поручения той же смене; ключ входа
# он не меняет — смена аккаунта сквозь него проходит.
echo "── С-10в: смене только что подана команда ротации (антиповтор), а аккаунт в лимите ──"
CASE_ROTATION_RUNNING=1 run_case c10v 1 600 300 0
case_check "С-10в: антиповтор не держит смену аккаунта — преемник поднят" да "$(successor_up c10v)"

# ══ Срез Ф3 (§6.2, решение В-4): limit-watch, когда в лимите все аккаунты ══
# Стенд свой: копия дерева с НАСТОЯЩИМИ limit-watch.sh, limit_mark.py,
# limit-in-log.py, stall-in-log.py и lib/; дверь account-switch.py — подставная,
# по контракту настоящей (код 4 — метку «все в лимите» и одну весть ставит сама
# дверь тем же limit_mark; код 2 «час не назван» — молча, state не трогает;
# код 0 — переход начат). Панель подставная: пинок — строка в журнал случая.
# Обходы cron — запусками limit-watch каждые 10 с по НАСТОЯЩИМ часам.
# Дверь мутаций: LIMIT_WATCH_UNDER_TEST — путь к испорченной копии сторожа лимита.
LW_SRC="${LIMIT_WATCH_UNDER_TEST:-$HERE/../harness/demons/limit-watch.sh}"
[ -f "$LW_SRC" ] || LW_SRC="$HERE/../demons/limit-watch.sh"
[ -f "$LW_SRC" ] || { echo "ПРОБА СЛОМАНА: limit-watch.sh нет по пути раскладки"; exit 2; }
LWT="$STAND/lw-tree"
mkdir -p "$LWT/harness/demons" "$LWT/scripts"
cp "$LW_SRC" "$LWT/harness/demons/limit-watch.sh"
cp -r "$HERE/lib" "$LWT/scripts/lib"
rm -rf "$LWT/scripts/lib/__pycache__"
cp "$HERE/limit_mark.py" "$HERE/limit-in-log.py" "$HERE/stall-in-log.py" "$LWT/scripts/"
cat > "$LWT/scripts/lib/pane.sh" <<'PANE'
# shellcheck shell=bash
# Подставная панель стенда: пинок — строка в журнал случая, tmux не трогается.
pane_kick_service() { printf '%s\tпинок\t%s\n' "$(date +%s)" "$1" | tr -d '\r' >> "$E2E_LW/events.log"; PANE_REFUSAL=""; TMUX_KICKED=1; return 0; }
PANE
# Файл kanal-fail случая — канал отказал (код 1, весть не легла).
cat > "$LWT/scripts/tg_send.sh" <<'KANAL'
#!/usr/bin/env bash
[ -f "$E2E_LW/kanal-fail" ] && exit 1
for A in "$@"; do
    case "$A" in --*) continue ;; esac
    printf '%s\n' "$A" | tr '\n' ' ' >> "$E2E_LW/kanal.txt"; printf '\n' >> "$E2E_LW/kanal.txt"
    break
done
exit 0
KANAL
# Подставная дверь. Режим — файл door-mode случая:
#   reset <unix> — beta освободится в <unix>: до него все в лимите (код 4, метка и весть
#                  двери), с него — переход на beta (код 0);
#   nohour       — все в лимите, часа никто не назвал (код 2, молча), пока нет файла
#                  beta-free; с ним — переход на beta (код 0);
#   code <N>     — всегда код N.
# --готовность (Ф4) читает только режим «prep <N>» — отказ кодом N без записи (state.json не
# читается — 2, опередили — 5); иначе по контракту настоящей двери пишет state.json:готовность
# {кандидат: beta, процент, окно, сброс — из доводов, когда — RFC 3339}, печатает beta, код 0.
# Каждый вызов — строка «<unix с долями>\t<код>\t<доводы>» в door.log случая.
cat > "$LWT/scripts/account-switch.py" <<'DOOR'
import json, os, subprocess, sys, time
C = os.environ["E2E_LW"]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
mode = open(os.path.join(C, "door-mode"), encoding="utf-8").read().split()
now = time.time()

def switch():
    path = os.path.join(C, "acc", "state.json")
    s = json.load(open(path, encoding="utf-8"))
    s["запуск"] = "beta"
    json.dump(s, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    print("beta")
    return 0

def all_in_limit(reset):
    import limit_mark
    if limit_mark.поставить_все_в_лимите(reset) == 0:
        # Ключ права говорить при лимите опущен: подставная дверь ключи пропускает,
        # проба судит только текст вести в kanal.txt.
        subprocess.run(["bash", os.path.join(HERE, "tg_send.sh"),
                        limit_mark.весть_все_в_лимите("BETA", reset)], check=False)
    return 4

def prepare():
    a = sys.argv
    val = lambda k: a[a.index(k) + 1] if k in a and a.index(k) + 1 < len(a) else ""
    path = os.path.join(C, "acc", "state.json")
    s = json.load(open(path, encoding="utf-8"))
    s["готовность"] = {"кандидат": "beta", "процент": val("--процент"), "окно": val("--окно"),
                       "сброс": val("--сброс"),
                       "когда": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    json.dump(s, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    print("beta")
    return 0

if "--готовность" in sys.argv and mode[0] == "prep":
    print("ОТКАЗ: state.json нет или не читается", file=sys.stderr)
    code = int(mode[1])
elif "--готовность" in sys.argv:
    code = prepare()
elif mode[0] == "reset":
    code = switch() if now >= int(mode[1]) else all_in_limit(int(mode[1]))
elif mode[0] == "nohour":
    code = switch() if os.path.exists(os.path.join(C, "beta-free")) else 2
else:
    code = int(mode[1])
with open(os.path.join(C, "door.log"), "a", encoding="utf-8") as f:
    f.write(f"{now:.1f}\t{code}\t{' '.join(sys.argv[1:])}\n")
sys.exit(code)
DOOR
chmod +x "$LWT/scripts/tg_send.sh" "$LWT/scripts/account-switch.py"

# Случай Ф3: свой LOG_DIR, каталог аккаунтов, транскрипт смены, журналы.
# $1 = имя, $2 = режим двери, $3 = сек назад отказ 429, $4 = resetsAt отказа (пусто — CLI часа не назвал),
# $5 = записи «лимиты» state.json (JSON-объект; пусто — {}).
lw_case() {
    local C="$STAND/$1" limits="${5:-}"
    [ -n "$limits" ] || limits='{}'
    mkdir -p "$C/log/heartbeat" "$C/acc" "$C/state" "$C/panel" "$C/projects/${LWT//\//-}"
    printf '%s\n' "$2" > "$C/door-mode"
    printf '{"профили": [{"имя": "alpha"}, {"имя": "beta"}]}\n' > "$C/acc/profiles.json"
    printf '{"запуск": "alpha", "идёт": "alpha", "переключения": [], "лимиты": %s}\n' "$limits" > "$C/acc/state.json"
    : > "$C/harness.conf"; : > "$C/door.log"; : > "$C/kanal.txt"; : > "$C/events.log"
    python3 - "$C/projects/${LWT//\//-}/shift.jsonl" "$3" "${4:-}" <<'PY'
import datetime, json, sys, time
path, refusal, reset = sys.argv[1:]
now = time.time()
def ts(ago):
    return datetime.datetime.fromtimestamp(now - int(ago), datetime.timezone.utc).isoformat().replace("+00:00", "Z")
def rec(kind, ago, **extra):
    r = {"type": kind, "timestamp": ts(ago), "sessionId": "shift", "entrypoint": "cli", "cwd": "/stand"}
    r.update(extra)
    return r
refused = rec("assistant", refusal, error="rate_limit", isApiErrorMessage=True, apiErrorStatus=429,
              message={"model": "<synthetic>", "content": [{"type": "text", "text": "API Error: Rate limit reached"}]})
if reset:
    refused["resetsAt"] = int(reset)
lines = [rec("user", 1205, message={"role": "user", "content": "задача"}),
         rec("assistant", 1200, message={"role": "assistant", "content": [{"type": "text", "text": "делаю"}]}),
         refused]
with open(path, "w", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in lines)
PY
}
# Один обход limit-watch случая; окружение случая — LW_ENV (доп. «КЛЮЧ=значение»).
lw_run() {  # $1 = имя
    local C="$STAND/$1"
    timeout -k 5 150 env -u LIMIT_KICK_DELAY_SEC -u LIMIT_POLL_MIN -u LIMIT_SAY_MIN -u LIMIT_FRESH_MIN \
        -u LIMIT_PREPARE_PCT -u LIMIT_SWITCH_AHEAD_PCT HARNESS_PANEL_STATE="$C/panel" \
        HARNESS_HOME="$C" HARNESS_CONF="$C/harness.conf" HARNESS_INSTALL_CONF="$C/harness.conf" \
        LOG_DIR="$C/log" PROJECT_DIR="$LWT" HEARTBEAT_DIR="$C/log/heartbeat" STATE_DIR="$C/state" \
        HARNESS_ACCOUNT_DIR="$C/acc" CLAUDE_PROJECTS_DIR="$C/projects" E2E_LW="$C" \
        LIMIT_SAY_MIN=3 LIMIT_FRESH_MIN=30 ${LW_ENV:-} \
        bash "$LWT/harness/demons/limit-watch.sh" >> "$C/run.out" 2>&1 < /dev/null
}
# Обходы раз в 10 с, $2 штук; $3 — на каком обходе (с 0) освободить beta (пусто — никогда).
lw_cycle() {
    local i
    for i in $(seq 0 $(( $2 - 1 ))); do
        [ "$i" = "${3:-}" ] && date +%s > "$STAND/$1/beta-free"
        lw_run "$1" &
        sleep 10
    done
    wait
}
door_auto_times() { awk -F'\t' '$3 ~ /--авто/ {print $1 "\t" $2}' "$STAND/$1/door.log"; }
# Опросы до первого «0» включительно: «<число опросов> <наименьший промежуток, с>».
polls_until_switch() {
    door_auto_times "$1" | awk -F'\t' '
        { n++; if (n > 1) { g = $1 - prev; if (min == "" || g < min) min = g } prev = $1 }
        $2 == 0 { exit }
        END { printf "%d %d\n", n, (min == "" ? 9999 : min) }'
}
first_switch_at() { door_auto_times "$1" | awk -F'\t' '$2 == 0 {printf "%d\n", $1; exit}'; }
kicks() { grep -c 'пинок' "$STAND/$1/events.log"; }
vests_lw() { grep -c . "$STAND/$1/kanal.txt"; }

echo "── С-3: alpha и beta в лимите, beta освободится через 30 с — весть «до HH:MM» и переход в час сброса ──"
BETA_RESET=$(( $(date +%s) + 30 ))
lw_case c3 "reset $BETA_RESET" 60 "$(( $(date +%s) + 7200 ))"
lw_cycle c3 8
BETA_HHMM=$(HARNESS_CONF="$STAND/c3/harness.conf" python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from config import час_владельца; print(час_владельца(int(sys.argv[2])))' "$LWT/scripts/lib" "$BETA_RESET")
case_check "С-3: владельцу ровно одна весть" 1 "$(vests_lw c3)"
case_check "С-3: весть — «Все аккаунты в лимите», час сброса beta $BETA_HHMM" да "$(grep -q "Все аккаунты в лимите.* $BETA_HHMM" "$STAND/c3/kanal.txt" && echo да || echo "нет ($(head -c 200 "$STAND/c3/kanal.txt"))")"
SW=$(first_switch_at c3)
case_check "С-3: дверь ответила «переход начат» (0) — через 0…70 с после сброса beta (10 с задержки + шаг)" да "$([ -n "$SW" ] && [ "$SW" -ge "$BETA_RESET" ] && [ $(( SW - BETA_RESET )) -le 70 ] && echo да || echo "нет (переход: ${SW:-не было}, сброс: $BETA_RESET)")"
case_check "С-3: пинка в панель нет — переход ведёт дверь" 0 "$(kicks c3)"

echo "── С-4: все в лимите, часа никто не назвал — опрос двери не чаще LIMIT_POLL_MIN, затем переход ──"
POLL_DEFAULT=$(env -u LIMIT_POLL_MIN HARNESS_CONF="$SEED" HARNESS_INSTALL_CONF=/dev/null bash -c 'source "$1/lib/config.sh"; konf_zagruzit; echo "${LIMIT_POLL_MIN:-нет}"' _ "$HERE")
case_check "С-4: harness.conf задаёт LIMIT_POLL_MIN=15 (решение В-4)" 15 "$POLL_DEFAULT"
lw_case c4 nohour 60
# Обход раз в 10 с, 14 обходов (≈ 140 с); beta освобождается на обходе 3 (≈ 30 с).
LW_ENV="LIMIT_POLL_MIN=1" lw_cycle c4 14 3
read -r C4_POLLS C4_GAP <<< "$(polls_until_switch c4)"
FREE_AT=$(cat "$STAND/c4/beta-free" 2>/dev/null || echo 0)
SW=$(first_switch_at c4)
echo "    след: опросы двери (unix, код): $(door_auto_times c4 | head -8 | tr '\t\n' ': ')"
case_check "С-4: между опросами двери не меньше LIMIT_POLL_MIN = 60 с (допуск 5 с)" да "$([ "$C4_GAP" -ge 55 ] && echo да || echo "нет (наименьший промежуток ${C4_GAP} с)")"
case_check "С-4: до перехода не больше 3 опросов за ≈ 140 с" да "$([ "${C4_POLLS:-0}" -ge 1 ] && [ "$C4_POLLS" -le 3 ] && echo да || echo "нет (${C4_POLLS:-0} опросов)")"
case_check "С-4: после освобождения beta — переход (дверь ответила 0) не позже LIMIT_POLL_MIN + 20 с" да "$([ -n "$SW" ] && [ $(( SW - FREE_AT )) -le 80 ] && echo да || echo "нет (переход: ${SW:-не было}, освобождение: $FREE_AT)")"
case_check "С-4: владельцу не больше одной вести за весь опрос" да "$([ "$(vests_lw c4)" -le 1 ] && echo да || echo "нет ($(vests_lw c4))")"

# §6.2: отказ по недельному окну, а метка несёт пятичасовой сброс из транскрипта (resetsAt CLI):
# подъём в этот час — пинок в живой лимит. Окно отказа — запись двери в state.json
# («лимиты» → «окно», её кладёт разбор representative-claim).
echo "── С-4б: окно отказа seven_day, метка — пятичасовой сброс через 55 с — не будить ──"
# Досып судится по часам, а не по длине обхода: сторож, который будит, спит ДО секунды
# FIVE_H + LIMIT_KICK_DELAY_SEC (10) и кончает не раньше неё; не спящий кончает раньше на
# весь запас 65 с, сколько бы ни шёл сам обход под нагрузкой. Сброс через 55 с ещё держит
# ветку подъёма (до него ≤ 70 с), так что отрицание судит именно её.
WEEK=$(( $(date +%s) + 3 * 86400 )); FIVE_H=$(( $(date +%s) + 55 ))
lw_case c4b "code 2" 60 "$FIVE_H" "{\"alpha\": {\"сброс\": $WEEK, \"окно\": \"seven_day\", \"когда\": \"$(date -Is)\"}, \"beta\": {\"сброс\": $WEEK, \"окно\": \"seven_day\", \"когда\": \"$(date -Is)\"}}"
LOG_DIR="$STAND/c4b/log" HARNESS_CONF="$STAND/c4b/harness.conf" python3 "$LWT/scripts/limit_mark.py" --поставить limit --сброс "$FIVE_H" > /dev/null 2>&1
lw_run c4b; C4B_END=$(date +%s)
case_check "С-4б: метка стенда стоит со сбросом через 55 с (условие случая)" "$FIVE_H" "$(LOG_DIR="$STAND/c4b/log" HARNESS_CONF="$STAND/c4b/harness.conf" python3 "$LWT/scripts/limit_mark.py" --сброс-стоящей 2>/dev/null)"
case_check "С-4б: пинка в панель нет — недельное окно в пятичасовой сброс не снимается" 0 "$(kicks c4b)"
case_check "С-4б: обход не досыпал до пятичасового сброса (кончил раньше часа подъёма)" да "$([ "$C4B_END" -lt $(( FIVE_H + 10 )) ] && echo да || echo "нет (кончил через $(( C4B_END - FIVE_H )) с после сброса)")"

# Живость отрицания С-4б: тот же стенд с окном five_hour и дверью «текущий свободен» будит.
echo "── С-4в: то же, окно five_hour, дверь «текущий свободен» (1) — пинок в час сброса есть ──"
FIVE_H=$(( $(date +%s) + 15 ))
lw_case c4v "code 1" 60 "$FIVE_H" "{\"alpha\": {\"сброс\": $FIVE_H, \"окно\": \"five_hour\", \"когда\": \"$(date -Is)\"}}"
LOG_DIR="$STAND/c4v/log" HARNESS_CONF="$STAND/c4v/harness.conf" python3 "$LWT/scripts/limit_mark.py" --поставить limit --сброс "$FIVE_H" > /dev/null 2>&1
lw_run c4v
case_check "С-4в: пинок в панель отдан в час сброса (подъём на этом стенде жив)" 1 "$(kicks c4v)"

# ══ Срез Ф4 (§7, решение В-1): упреждение по проценту окна ══
# Снимок строки состояния (scripts/statusline_limits.py → лимиты-подписки.json в каталоге
# панели, HARNESS_PANEL_STATE случая) несёт процент окна ключа смены. Порог LIMIT_PREPARE_PCT
# (умолч. 90) по любому окну, впервые для его resets_at → дверь «--готовность --процент P
# --окно 5ч|7д --сброс <resets_at>» и ОДИН толчок смене; метка лимит-подписки.упреждение =
# «resets_at sid»: преемник на том же окне о подготовленном переходе не знает. Переход заранее — с LIMIT_SWITCH_AHEAD_PCT (умолчание 101 — выключено): ниже порога «--авто» не зовётся.
# Старт процесса смены — отметка первой записи транскрипта смены (stall-in-log --shift-path):
# снимок старше неё несёт проценты прежнего ключа (Н-5).
# $1 = имя, $2 = процент 5ч, $3 = процент 7д, $4 = сек назад ts снимка («нет» — снимка нет),
# $5 = сек назад первая запись транскрипта смены. Отказа 429 нет, смена отвечала только что.
# $6 = сессия снимка (умолч. «shift» — sid смены; «-» — снимок без сессий, прежний формат файла).
lw_prep_case() {
    local C="$STAND/$1"
    lw_case "$1" "code 1" 60
    python3 - "$C" "$2" "$3" "$4" "$5" "$C/projects/${LWT//\//-}/shift.jsonl" "${6:-shift}" <<'PY'
import datetime, json, os, sys, time
case, p5, p7, snap_ago, start_ago, path, snap_sid = sys.argv[1:]
now = time.time()
def ts(ago):
    return datetime.datetime.fromtimestamp(now - ago, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
def rec(kind, ago, **extra):
    r = {"type": kind, "timestamp": ts(ago), "sessionId": "shift", "entrypoint": "cli", "cwd": "/stand"}
    r.update(extra)
    return r
start = int(start_ago)
lines = [rec("user", start, message={"role": "user", "content": "задача"}),
         rec("assistant", start - 5, message={"role": "assistant", "content": [{"type": "text", "text": "делаю"}]}),
         rec("assistant", 5, message={"role": "assistant", "content": [{"type": "text", "text": "ещё делаю"}]})]
with open(path, "w", encoding="utf-8") as f:
    f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in lines)
r5, r7 = int(now) + 7800, int(now) + 3 * 86400
open(os.path.join(case, "reset5"), "w").write(str(r5))
open(os.path.join(case, "reset7"), "w").write(str(r7))
if snap_ago != "нет":
    snap = {"ts": now - int(snap_ago),
            "rate_limits": {"five_hour": {"used_percentage": float(p5), "resets_at": r5},
                            "seven_day": {"used_percentage": float(p7), "resets_at": r7}}}
    if snap_sid != "-":
        snap = {"sessions": {snap_sid: snap}}
    json.dump(snap, open(os.path.join(case, "panel", "лимиты-подписки.json"), "w", encoding="utf-8"))
PY
}
prep_calls() { awk -F'\t' '$3 ~ /--готовность/' "$STAND/$1/door.log" | grep -c .; }
auto_calls() { awk -F'\t' '$3 ~ /--авто/' "$STAND/$1/door.log" | grep -c .; }
readiness() {  # $1 = имя, $2 = поле готовности → значение; готовности нет → «нет»
    python3 -c 'import json,sys
g=json.load(open(sys.argv[1],encoding="utf-8")).get("готовность")
print("нет" if g is None else g.get(sys.argv[2]))' "$STAND/$1/acc/state.json" "$2" 2>/dev/null || echo битый
}
launch_of() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1],encoding="utf-8")).get("запуск"))' "$STAND/$1/acc/state.json"; }
kick_text() { awk -F'\t' '$2 == "пинок" {print $3; exit}' "$STAND/$1/events.log"; }
reason_lw() { cat "$STAND/$1/log/limit-watch.причина" 2>/dev/null || echo нет; }
NO_429="отказа 429 в журнале смены нет"

PREP_CONF=$(env -u LIMIT_PREPARE_PCT -u LIMIT_SWITCH_AHEAD_PCT HARNESS_CONF="$SEED" HARNESS_INSTALL_CONF=/dev/null bash -c 'source "$1/lib/config.sh"; konf_zagruzit; echo "${LIMIT_PREPARE_PCT:-нет}/${LIMIT_SWITCH_AHEAD_PCT:-нет}"' _ "$HERE")
case_check "С-5: harness.conf задаёт LIMIT_PREPARE_PCT=90 и LIMIT_SWITCH_AHEAD_PCT=101 (слово владельца 04.12: выкачать до конца)" 90/101 "$PREP_CONF"

echo "── С-5: 5ч = 91 %, снимок свежий, лимита нет — один толчок, готовность на beta, перехода нет ──"
lw_prep_case c5 91 40 30 600
lw_run c5; lw_run c5
R5=$(cat "$STAND/c5/reset5")
case_check "С-5: ровно 1 толчок смене за два обхода на один resets_at" 1 "$(kicks c5)"
case_check "С-5: второй обход на тот же resets_at — толчка нет (всего 1)" "1|1" "$(kicks c5)|$(prep_calls c5)"
case_check "С-5: дверь спрошена «--готовность --процент 91 --окно 5ч --сброс $R5»" да \
    "$(awk -F'\t' '$3 ~ /--готовность/' "$STAND/c5/door.log" | grep -qE -- "--процент 91(\.0)? --окно 5ч --сброс $R5( |\$)" && echo да || echo "нет ($(awk -F'\t' '$3 ~ /--готовность/ {print $3; exit}' "$STAND/c5/door.log"))")"
case_check "С-5: state.json:готовность.кандидат = beta" beta "$(readiness c5 кандидат)"
case_check "С-5: готовность.сброс = resets_at пятичасового окна" "$R5" "$(readiness c5 сброс)"
case_check "С-5: переход не начат — «--авто» не зван, запуск alpha" "0|alpha" "$(auto_calls c5)|$(launch_of c5)"
case_check "С-5: метка лимит-подписки.упреждение = «resets_at sid смены»" "$R5 shift" "$(cat "$STAND/c5/log/лимит-подписки.упреждение" 2>/dev/null || echo нет)"
case_check "С-5: текст толчка — «[сторож лимита]», «91 %», «beta», «STATE.md»" да \
    "$(kick_text c5 | grep -q '^\[сторож лимита\]' && kick_text c5 | grep -q '91 %' && kick_text c5 | grep -q beta && kick_text c5 | grep -q STATE.md && echo да || echo "нет ($(kick_text c5 | head -c 200))")"
case_check "С-5: толчок говорит «при отказе 429 харнес переведёт сам, владельца не спрашивать»" да \
    "$(grep -q 'при отказе 429 харнес переведёт сам, владельца не спрашивать' <<< "$(kick_text c5)" && echo да || echo "нет ($(kick_text c5 | head -c 300))")"
case_check "С-5: владельцу вестей нет — толчок смене, не владельцу" 0 "$(vests_lw c5)"
case_check "С-5: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw c5)"
python3 - "$STAND/c5/panel/лимиты-подписки.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1], encoding="utf-8"))
s["sessions"]["shift"]["rate_limits"]["five_hour"]["resets_at"] += 18000
json.dump(s, open(sys.argv[1], "w", encoding="utf-8"))
PY
lw_run c5
case_check "С-5: новый resets_at (новое окно) — толчок снова (всего 2)" 2 "$(kicks c5)"

# Без sid в метке толчок получала только первая смена окна, а следующая спрашивала владельца, менять ли аккаунт.
echo "── С-5е: то же окно, другая смена — ей свой толчок; первая снова свежее — молчим ──"
lw_prep_case c5e 91 40 30 600
lw_run c5e
C5E_FIRST="$STAND/c5e/projects/${LWT//\//-}/shift.jsonl"; C5E_NEXT="${C5E_FIRST%/*}/next.jsonl"
sed 's/"sessionId": "shift"/"sessionId": "next"/' "$C5E_FIRST" > "$C5E_NEXT"
touch -d '-1 minute' "$C5E_FIRST"
python3 - "$STAND/c5e/panel/лимиты-подписки.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1], encoding="utf-8"))
s["sessions"]["next"] = s["sessions"]["shift"]
json.dump(s, open(sys.argv[1], "w", encoding="utf-8"))
PY
lw_run c5e
case_check "С-5е: тот же resets_at, другой sid — толчок есть (всего 2)" 2 "$(kicks c5e)"
lw_run c5e
case_check "С-5е: тот же resets_at, тот же sid — толчка нет (всего 2)" 2 "$(kicks c5e)"
touch -d '-1 minute' "$C5E_NEXT"; touch "$C5E_FIRST"
lw_run c5e
case_check "С-5е: дорабатывающая прежняя смена стала свежее — второй раз её не толкают (всего 2)" 2 "$(kicks c5e)"

echo "── С-5б: 5ч = 89 %, 7д = 40 % — ниже порога: ни толчка, ни двери ──"
lw_prep_case c5b 89 40 30 600
lw_run c5b
case_check "С-5б: толчков 0, «--готовность» не звана, готовности нет" "0|0|нет" "$(kicks c5b)|$(prep_calls c5b)|$(readiness c5b кандидат)"
case_check "С-5б: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw c5b)"

echo "── С-5в: 5ч = 40 %, 7д = 95 % — порог по недельному окну ──"
lw_prep_case c5v 40 95 30 600
lw_run c5v
case_check "С-5в: один толчок; готовность.окно = 7д, сброс = resets_at недельного" "1|7д|$(cat "$STAND/c5v/reset7")" \
    "$(kicks c5v)|$(readiness c5v окно)|$(readiness c5v сброс)"

# Толчок «обнови STATE.md» — единственный ход модели в задаче (§7.2б) и нужен КАЖДОЙ копии:
# у копии с одним аккаунтом (profiles.json нет) перехода нет, а передачу до лимита писать
# всё равно надо. Дверь там не зовётся — готовить некого.
echo "── С-5г: 91 %, аккаунт один (profiles.json нет) — толчок есть, двери нет ──"
lw_prep_case c5g 91 40 30 600
rm -f "$STAND/c5g/acc/profiles.json"
lw_run c5g; lw_run c5g
case_check "С-5г: одна копия без профилей — ровно 1 толчок «обнови STATE.md» за два обхода" "1|да" \
    "$(kicks c5g)|$(kick_text c5g | grep -q STATE.md && echo да || echo "нет ($(kick_text c5g | head -c 200))")"
case_check "С-5г: «--готовность» и «--авто» не званы, метка упреждения = «resets_at sid смены»" "0|0|$(cat "$STAND/c5g/reset5") shift" \
    "$(prep_calls c5g)|$(auto_calls c5g)|$(cat "$STAND/c5g/log/лимит-подписки.упреждение" 2>/dev/null || echo нет)"

# Дверь готовности отказала (state.json не читается — 2): кандидата нет, но смене всё равно
# пора писать передачу. Без толчка метка съела бы его на всё окно.
echo "── С-5д: 91 %, дверь «--готовность» ответила кодом 2 — толчок есть, без «переход подготовлен» ──"
lw_prep_case c5d 91 40 30 600
printf 'prep 2\n' > "$STAND/c5d/door-mode"
lw_run c5d; lw_run c5d
case_check "С-5д: отказ двери — ровно 1 толчок «обнови STATE.md» за два обхода" "1|да" \
    "$(kicks c5d)|$(kick_text c5d | grep -q STATE.md && echo да || echo "нет ($(kick_text c5d | head -c 200))")"
case_check "С-5д: в толчке нет «переход подготовлен» — кандидата не выбрали" да \
    "$(kick_text c5d | grep -q 'переход подготовлен' && echo "нет ($(kick_text c5d | head -c 200))" || echo да)"

echo "── С-11: 95 %, снимок 5 мин назад, а смена стартовала 2 мин назад — проценты прежнего ключа ──"
lw_prep_case c11 95 40 300 120
lw_run c11; lw_run c11
case_check "С-11: снимок 95 % старше старта смены — толчка нет" "0|0|нет" "$(kicks c11)|$(prep_calls c11)|$(readiness c11 кандидат)"
case_check "С-11: строка «снимка лимитов нет или он старый» в журнале не чаще раза за два обхода" да \
    "$([ "$(grep -c 'снимка лимитов нет или он старый' "$STAND/c11/log/limit-watch.log" 2>/dev/null)" -le 1 ] && echo да || echo "нет ($(grep -c 'снимка лимитов нет или он старый' "$STAND/c11/log/limit-watch.log"))")"
case_check "С-11: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw c11)"

echo "── С-11б: 95 %, снимок 15 мин назад (смена стартовала час назад) — старше 10 мин ──"
lw_prep_case c11b 95 40 900 3600
lw_run c11b
case_check "С-11б: снимок старше 10 мин — толчка нет, «--готовность» не звана" "0|0" "$(kicks c11b)|$(prep_calls c11b)"

echo "── С-11в: снимка нет вовсе (строки состояния нет) — тихо, обход идёт дальше ──"
lw_prep_case c11v 95 40 нет 600
lw_run c11v; lw_run c11v
case_check "С-11в: толчков 0, «--готовность» не звана" "0|0" "$(kicks c11v)|$(prep_calls c11v)"
case_check "С-11в: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw c11v)"

# Снимок пишет любая живая сессия, и дорабатывающая на прежнем аккаунте тоже: её 99 % —
# не проценты ключа смены. Переход заранее включён (95), чтобы его отсутствие что-то значило.
echo "── С-12: 99 %, снимок свежий, но session_id чужой (дорабатывающая) — ни толчка, ни перехода ──"
lw_prep_case c12 99 40 30 600 old-shift
LW_ENV="LIMIT_SWITCH_AHEAD_PCT=95" lw_run c12
case_check "С-12: чужой снимок — толчков 0, «--готовность» 0, «--авто» 0" "0|0|0" "$(kicks c12)|$(prep_calls c12)|$(auto_calls c12)"
case_check "С-12: причина в журнале — «снимок не этой смены»" да \
    "$(grep -q 'снимок не этой смены' "$STAND/c12/log/limit-watch.log" 2>/dev/null && echo да || echo нет)"

echo "── С-12б: 99 %, снимок свежий, session_id своей смены — толчок и переход заранее есть ──"
lw_prep_case c12b 99 40 30 600
LW_ENV="LIMIT_SWITCH_AHEAD_PCT=95" lw_run c12b
case_check "С-12б: свой снимок — толчок 1, «--авто» звана" "1|да" "$(kicks c12b)|$([ "$(auto_calls c12b)" -ge 1 ] && echo да || echo нет)"

echo "── С-12в: 99 %, снимок свежий без session_id (прежний формат файла) — не этой смены ──"
lw_prep_case c12v 99 40 30 600 -
LW_ENV="LIMIT_SWITCH_AHEAD_PCT=95" lw_run c12v
case_check "С-12в: снимок без session_id — толчков 0, «--авто» 0" "0|0" "$(kicks c12v)|$(auto_calls c12v)"

# ══ Срез Ф5 (§8.2, §10): доставка в каждую копию ══
# Копия старого образца: раскладка не перезаписывает её harness.conf, и новых ключей LIMIT_*
# там нет. Стенд: harness.conf пуст, install.conf называет только PROJECT_DIR, LOG_DIR и
# STATE_DIR; ни LIMIT_*, ни каталога панели, ни каталога аккаунтов в окружении — места
# выводит config.sh от STATE_DIR (panel-state, account), пороги — умолчания кода.
lw_old_setup() {  # $1 = имя: случай lw_case/lw_prep_case → копия старого образца
    local C="$STAND/$1"
    printf 'PROJECT_DIR=%s\nLOG_DIR=%s\nSTATE_DIR=%s\n' "$LWT" "$C/log" "$C/state" > "$C/install.conf"
    ln -s "$C/acc" "$C/state/account"
    ln -s "$C/panel" "$C/state/panel-state"
    : > "$C/rc"
}
lw_old_run() {  # $1 = имя; код обхода — строкой в rc случая
    local C="$STAND/$1" rc=0
    timeout -k 5 150 env -u LIMIT_KICK_DELAY_SEC -u LIMIT_POLL_MIN -u LIMIT_SAY_MIN -u LIMIT_FRESH_MIN \
        -u LIMIT_PREPARE_PCT -u LIMIT_SWITCH_AHEAD_PCT -u HARNESS_PANEL_STATE -u PANEL_STATE_DIR \
        -u HARNESS_ACCOUNT_DIR -u LOG_DIR -u STATE_DIR -u HEARTBEAT_DIR -u PROJECT_DIR \
        HARNESS_HOME="$C" HARNESS_CONF="$C/harness.conf" HARNESS_INSTALL_CONF="$C/install.conf" \
        CLAUDE_PROJECTS_DIR="$C/projects" E2E_LW="$C" \
        bash "$LWT/harness/demons/limit-watch.sh" >> "$C/run.out" 2>&1 < /dev/null || rc=$?
    echo "$rc" >> "$C/rc"
}
rcs() { tr '\n' ' ' < "$STAND/$1/rc" | sed 's/ $//'; }
unbound() { grep -c 'unbound variable' "$STAND/$1/run.out" 2>/dev/null || true; }

echo "── Ф5а: копия старого образца, 5ч = 91 % — порог 90 по умолчанию: один толчок, «--авто» не зван ──"
lw_prep_case f5a 91 40 30 600
lw_old_setup f5a
lw_old_run f5a; lw_old_run f5a
case_check "Ф5а: оба обхода кончились кодом 0, «unbound variable» нет" "0 0|0" "$(rcs f5a)|$(unbound f5a)"
case_check "Ф5а: умолчания 90/101, окно 91 % — 1 толчок, «--готовность» 1 раз, «--авто» 0" "1|1|0" "$(kicks f5a)|$(prep_calls f5a)|$(auto_calls f5a)"
case_check "Ф5а: снимок найден в STATE_DIR/panel-state, дверь спрошена «--процент 91»" да \
    "$(awk -F'\t' '$3 ~ /--готовность/' "$STAND/f5a/door.log" | grep -qE -- '--процент 91(\.0)? ' && echo да || echo "нет ($(head -c 200 "$STAND/f5a/door.log"))")"
case_check "Ф5а: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw f5a)"

echo "── Ф5б: копия старого образца, 5ч = 89 % — ниже умолчания 90: ни толчка, ни двери ──"
lw_prep_case f5b 89 40 30 600
lw_old_setup f5b
lw_old_run f5b
case_check "Ф5б: код 0, толчков 0, «--готовность» не звана" "0|0|0" "$(rcs f5b)|$(kicks f5b)|$(prep_calls f5b)"
case_check "Ф5б: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw f5b)"

echo "── Ф5у: копия старого образца без ключа, 5ч = 97 % — умолчание перехода заранее 101 (выключено): «--авто» не зван ──"
lw_prep_case f5u 97 40 30 600
lw_old_setup f5u
lw_old_run f5u
case_check "Ф5у: код 0, «--авто» 0 (слово владельца 04.12: переход только по факту лимита)" "0|0" "$(rcs f5u)|$(auto_calls f5u)"

echo "── Ф5в: копия старого образца, все в лимите, час не назван — опрос раз в 15 мин по умолчанию ──"
lw_case f5v nohour 60
lw_old_setup f5v
lw_old_run f5v; lw_old_run f5v
case_check "Ф5в: оба обхода кончились кодом 0, «unbound variable» нет" "0 0|0" "$(rcs f5v)|$(unbound f5v)"
case_check "Ф5в: два обхода подряд — дверь «--авто» спрошена 1 раз (умолчание LIMIT_POLL_MIN 15 держит вердикт)" 1 "$(auto_calls f5v)"

# Копия с 0 или 1 профилем автоперехода не получит при любой версии (§8.2): владельцу один раз
# сказать, сколько аккаунтов заведено. Судья — limit-watch: он раз в минуту идёт в каждой копии
# и уже решает по profiles.json, звать ли дверь. Метка — число, о котором сказано: повтора нет,
# второй профиль её снимает, падение снова до одного — новая весть.
ONE_ACC="Автопереход при лимите выключен: заведено аккаунтов — "
one_vests() { grep -cF "$ONE_ACC" "$STAND/$1/kanal.txt" 2>/dev/null || true; }
profiles_n() {  # $1 = имя, дальше — имена профилей
    local C="$STAND/$1" names
    shift
    names=$(printf '{"имя": "%s"}, ' "$@"); names="${names%, }"
    printf '{"профили": [%s]}\n' "$names" > "$C/acc/profiles.json"
}

echo "── Ф5г: один профиль — одна весть «заведено аккаунтов — 1» за три обхода; второй профиль её снимает ──"
lw_prep_case f5g 10 10 30 600
profiles_n f5g alpha
lw_run f5g; lw_run f5g; lw_run f5g
case_check "Ф5г: один профиль, три обхода — ровно 1 весть, и она «…— 1»" "1|1" \
    "$(one_vests f5g)|$(grep -cF "${ONE_ACC}1" "$STAND/f5g/kanal.txt")"
case_check "Ф5г: весть не обрывает обход (причина «$NO_429»)" "$NO_429" "$(reason_lw f5g)"
profiles_n f5g alpha beta
lw_run f5g; lw_run f5g
case_check "Ф5г: заведён второй профиль — новых вестей нет (всего 1)" 1 "$(one_vests f5g)"
profiles_n f5g alpha
lw_run f5g
case_check "Ф5г: второй профиль убран — весть снова (всего 2)" 2 "$(one_vests f5g)"

echo "── Ф5д: profiles.json нет — одна весть «заведено аккаунтов — 0» за два обхода ──"
lw_prep_case f5d 10 10 30 600
rm -f "$STAND/f5d/acc/profiles.json"
lw_run f5d; lw_run f5d
case_check "Ф5д: профилей нет, два обхода — ровно 1 весть, и она «…— 0»" "1|1" \
    "$(one_vests f5d)|$(grep -cF "${ONE_ACC}0" "$STAND/f5d/kanal.txt")"

echo "── Ф5е: два профиля с начала — вести «автопереход выключен» нет ──"
lw_prep_case f5e 10 10 30 600
lw_run f5e; lw_run f5e
case_check "Ф5е: два профиля, два обхода — вестей «автопереход выключен» 0" 0 "$(one_vests f5e)"

echo "── Ф5ж: один профиль, каталога транскриптов нет (смены ещё не было) — весть всё равно ──"
lw_case f5z "code 1" 60
profiles_n f5z alpha
rm -rf "$STAND/f5z/projects"
lw_run f5z; lw_run f5z
case_check "Ф5ж: смены нет, два обхода — ровно 1 весть «…— 1»" "1|1" \
    "$(one_vests f5z)|$(grep -cF "${ONE_ACC}1" "$STAND/f5z/kanal.txt")"
case_check "Ф5ж: обход вышел по «каталога транскриптов проекта нет»" "каталога транскриптов проекта нет" "$(reason_lw f5z)"

echo "── Ф5з: один профиль, канал отказал — весть повторяется до доставки, затем молчит ──"
lw_prep_case f5t 10 10 30 600
profiles_n f5t alpha
: > "$STAND/f5t/kanal-fail"
lw_run f5t
case_check "Ф5з: канал отказал — вести в канале нет (условие случая)" 0 "$(one_vests f5t)"
rm -f "$STAND/f5t/kanal-fail"
lw_run f5t; lw_run f5t
case_check "Ф5з: канал ожил — весть доставлена ровно 1 раз за два обхода" 1 "$(one_vests f5t)"

# Копия, поставленная до 11.11 (шаг 1 установщика ещё не заводил $STATE_DIR/account) и
# обновлённая раскладкой: update.py шаг 1 не повторяет (--resume его пропускает), а
# профиль без каталога не завести (accounts.замок — FileNotFoundError). Это ровно копия
# «аккаунтов не подключено», ради которой весть: каталога нет — заведено 0.
echo "── Ф5и: копия старого образца без каталога account — одна весть «заведено аккаунтов — 0» ──"
lw_prep_case f5i 10 10 30 600
lw_old_setup f5i
rm "$STAND/f5i/state/account"
lw_old_run f5i; lw_old_run f5i
case_check "Ф5и: каталога account нет, два обхода — коды 0, ровно 1 весть, и она «…— 0»" "0 0|1|1" \
    "$(rcs f5i)|$(one_vests f5i)|$(grep -cF "${ONE_ACC}0" "$STAND/f5i/kanal.txt")"
case_check "Ф5и: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw f5i)"

echo "── Ф5к: profiles.json битый — профилей для перехода нет: одна весть «…— 0», обход не падает ──"
lw_prep_case f5k 10 10 30 600
printf '{"профили": [' > "$STAND/f5k/acc/profiles.json"
lw_run f5k; lw_run f5k
case_check "Ф5к: битый profiles.json, два обхода — ровно 1 весть «…— 0»" "1|1" \
    "$(one_vests f5k)|$(grep -cF "${ONE_ACC}0" "$STAND/f5k/kanal.txt")"
case_check "Ф5к: обход дошёл до конца (причина «$NO_429»)" "$NO_429" "$(reason_lw f5k)"

echo "── Ф5л: профилей 0, затем заведён один — новая весть «…— 1» (метка — число, а не «сказано») ──"
lw_prep_case f5l 10 10 30 600
rm -f "$STAND/f5l/acc/profiles.json"
lw_run f5l
profiles_n f5l alpha
lw_run f5l; lw_run f5l
case_check "Ф5л: 0 → 1 профиль — вестей 2: «…— 0», затем «…— 1»" "2|1|1" \
    "$(one_vests f5l)|$(grep -cF "${ONE_ACC}0" "$STAND/f5l/kanal.txt")|$(grep -cF "${ONE_ACC}1" "$STAND/f5l/kanal.txt")"

if [ "$CASES_FAILED" -eq 0 ]; then
    echo "ПРОБА ЗЕЛЁНАЯ: переход при лимите без хода модели — путей $CASES_PATHS"
    exit 0
fi
echo "ПРОБА КРАСНАЯ: переход при лимите без хода модели — неудач $CASES_FAILED из $CASES_PATHS"
exit 1
