#!/usr/bin/env bash
# shellcheck shell=bash
# Часть сторожа сессий (harness/demons/session-warden.sh) — толчки на обходе: пауза, меню бота, пульс, входящие, скорость.
# Каждый шаг зовёт точка входа в своём порядке: один толчок в панель за проход (TMUX_KICKED).

# Пауза владельца: «если пауза то пауза» (владелец, 20.10) — решение сторожа
# о ротации на паузе не доходит до двери: её отказ ложился в журнал и в канал.
# Метка в каталоге паузы называет «отложена» один раз; конец паузы снимает её
# вместе с паузой (pause.py --снять, шаблон `пауза-сказано-*`).
# Код: 0 — пауза стоит, 1 — работа идёт, 2 — неизвестно (сбой pause.py). «--идёт-ли»
# при падении Python даёт тот же 1, что и «паузы нет», поэтому спрашиваем «--почему»:
# он отвечает словами, а молчание или код ≠ 0 — это сбой, не «паузы нет».
работа_на_паузе() {
    local said
    said=$(python3 "$HARNESS_SCRIPTS/pause.py" --почему 2>/dev/null) || return 2
    case "$said" in
        "работа идёт") return 1 ;;
        "на паузе"*) return 0 ;;
        *) return 2 ;;
    esac
}
# Меню бота — раз в сутки (сверять_меню_сегодня). Сверка идёт фоном: Telegram отвечает до 2×20 с, а обход сторожа их не ждёт.
# Отметка ставится ДО сверки: отказ Telegram не должен повторяться каждую минуту.
# Владельцу — одна весть в сутки, только если и `--поставить` отказал.
меню_бота_сверить() {
    local mark="$LOG_DIR/меню-бота.день" today bot="$HARNESS_SCRIPTS/bot-commands.py"
    today=$(date +%F)
    сверять_меню_сегодня "$(cat "$mark" 2>/dev/null)" "$today" || return 0
    printf '%s\n' "$today" > "$mark"
    (
        exec 8>&-
        if timeout 60 python3 "$bot" --проверить >/dev/null 2>&1; then
            say "меню бота сверено"
        elif timeout 60 python3 "$bot" --поставить >/dev/null 2>&1; then
            say "меню бота поставлено заново"
        else
            say "меню бота не поставлено — Telegram отказал"
            tg_send "Меню бота в Telegram не совпадает с данными, и поставить его не вышло (Telegram не ответил). Проверю завтра." --не-досылать --вид служебное || true
        fi
    ) >> "$LOG_DIR/session-warden.log" 2>&1 < /dev/null &
}
# Карточки в работе (wip) активной линии: id через запятую. Пусто — карты нет или
# прибор не ответил; текст статуса тогда называет очередь числом.
wip_cards() {  # [$1=статусы через запятую, по умолчанию wip]
    python3 - "$PROJECT_DIR/dev-map.yaml" "$PROJECT_DIR/scripts/work-queue.py" "${1:-wip}" 2>/dev/null <<'PY' || true
import importlib.util, sys, yaml
spec = importlib.util.spec_from_file_location("work_queue", sys.argv[2])
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
data = yaml.load(open(sys.argv[1], encoding="utf-8"), getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}
line = queue.активное_направление()
print(", ".join(t["id"] for ln in data.get("lines") or [] if not line or ln.get("id") == line
                for t in ln.get("tasks") or [] if t.get("status") in sys.argv[3].split(",")))
PY
}

# О чём смене есть что сказать владельцу: сданные карточки активной линии, закрытые пункты их
# списков и его последнее слово. Коммиты, правки и ответы помощников сюда не входят: это работа, а
# не итог (слово владельца 22.12: «работа идёт, а новостей нет — молчать»). О проблеме говорят
# тревоги, у них свои ветки.
pulse_digest() {
    printf '%s|%s\n' "$(line_results)" "$(owner_last_word_epoch)"
}

line_results() {  # → «сданные карточки;закрытых пунктов»; «?» — карту не прочесть
    python3 - "$PROJECT_DIR/dev-map.yaml" "$PROJECT_DIR/scripts/work-queue.py" 2>/dev/null <<'PY' || printf '?'
import importlib.util, sys, yaml
spec = importlib.util.spec_from_file_location("work_queue", sys.argv[2])
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
data = yaml.load(open(sys.argv[1], encoding="utf-8"), getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}
line = queue.активное_направление()
tasks = [t for ln in data.get("lines") or [] if not line or ln.get("id") == line for t in ln.get("tasks") or []]
print(",".join(t["id"] for t in tasks if t.get("status") == "test"),
      sum(bool(item.get("done")) for t in tasks for item in t.get("checklist") or [] if isinstance(item, dict)), sep=";")
PY
}

# Отчёт смены рассказал всё, что было к нему сделано: новости считаются от него. Отпечаток снимает
# первый обход после отчёта; сделанное между отчётом и этим обходом уйдёт со следующей новостью.
pulse_rebase() {  # $1 = метка отпечатка
    [ -f "$1" ] && [ "$PULSE_MARK" -nt "$1" ] || return 0
    pulse_digest > "$1"
}

# Статус владельцу от самого сторожа, когда пинок пульса не уходит (смена
# простаивает, а работа в очереди): пинок будит ту, что молчит, но владелец от
# этого ничего не слышит. Одна запись журнала на обход: либо статус, либо причина молчания.
owner_status_pass() {  # $1=мин с работы главной $2=мин без отчёта
    local idle="$1" report="$2" mark="$LOG_DIR/pulse.auto" age="" why="" cards step="" first
    local period="${WARDEN_PERIOD_MIN:-15}" limit="${PULSE_MAX_MIN:-30}"
    [ -f "$mark" ] && age=$(( ( $(date +%s) - $(stat -c '%Y' "$mark") ) / 60 ))
    if [ "${WORK:-0}" -le 0 ]; then why="работы нет"
    elif [ $(( report + period )) -le "$limit" ]; then why="отчёт свежий ${report} мин"
    elif subscription_holds; then why="$(limit_until_text)"
    elif [ "${BLOCKED_IDLE:-0}" = 1 ]; then why="смена ждёт владельца"
    elif [ "$idle" -lt "${SILENCE_MAX_MIN:-30}" ] || helpers_present; then why="смена работает"
    elif подавлен_кулдауном "$age" "$limit"; then why="статус сторожа был ${age} мин назад"
    fi
    if [ -n "$why" ]; then say "пульс: молчу — $why"; return 0; fi
    cards=$(wip_cards)
    for first in ${cards//,/ }; do
        step=$(grep -v '^[[:space:]]*$' "$PROJECT_DIR/.tasks/$first/журнал.md" 2>/dev/null | tail -1 | first_chars 300) || true  # нет журнала — не повод ронять обход
        [ -z "$step" ] || break
    done
    date +%s > "$mark"
    # Статус — служебное, под капот: застой смены владельцу скажет ветка немоты.
    say "пульс: статус владельцу — работа ${WORK}, отчёта нет ${report} мин, смена простаивает ${idle} мин"
    jlog "pulse_auto" "${SESSION_ID:-}" "Статус от сторожа: смена молчит — простаивает ${idle} мин. В работе: ${cards:-очередь, задач $WORK}. Помощников: ${JUDGE_HELPERS:-0}. Последний шаг: ${step:-журнала нет}. Отчёта нет ${report} мин."
}

# Состояние работы для пинка «Работы не видно»: очередь, карточки, итоги и слово владельца.
idle_state() {
    printf '%s|%s|%s|%s\n' "${WORK:-}" "${WAITING:-}" "$(wip_cards wip,plan)" "$(pulse_digest)"
}

# Пинок «Работы не видно»: состояние запоминается ДО отправки (ответ обязан быть новее метки),
# недошедший пинок метки не оставляет.
idle_kick() {  # $1 = текст
    local mark="$LOG_DIR/idle.kick"
    idle_state > "$mark"
    agent_prompt "$1" || { rm -f "$mark"; return 1; }
}

# Держать ли повтор: смена ответила на пинок «жду», и с того пинка ничего не изменилось. Предел
# IDLE_REPLY_HOLD_MIN — чтобы забытое ожидание не усыпило сторожа. О простое владельцу говорит
# ветка немоты, она этого не спрашивает.
idle_reply_holds() {
    local mark="$LOG_DIR/idle.kick" at
    at=$(stat -c '%Y' "$mark" 2>/dev/null) || return 1
    [ $(( $(date +%s) - at )) -lt $(( ${IDLE_REPLY_HOLD_MIN:-120} * 60 )) ] || return 1
    python3 "$HARNESS_SCRIPTS/stall-in-log.py" --ждёт-ли "$TRANSCRIPT" "$at" 2>/dev/null || return 1
    # Помощник писал позже последнего слова смены и пропал: ждать ей некого. О законченном среда
    # сообщает смене сама, и транскрипт смены новее.
    helpers_present || [ -z "$(find "${TRANSCRIPT%.jsonl}/subagents" -type f -newer "$TRANSCRIPT" 2>/dev/null)" ] || return 1
    [ "$(cat "$mark")" = "$(idle_state)" ]
}

# Уборка 6а: на КАЖДОМ круге и при любом числе входящих, до толчка.
# Живёт отдельно от толчка потому, что файл обычно берут, когда толчку уже нечего
# делать (входящие пусты): внутри толчка задача модели
# «сессия не берёт сообщение» висела бы открытой до следующего толчка.
inbox_cleanup_step() {
    local state="$LOG_DIR/kick-state" counter counter_name
    mkdir -p "$state"
    for counter in "$state"/repeat-*; do
        [ -e "$counter" ] || continue
        counter_name="${counter##*/repeat-}"; counter_name="${counter_name%.told}"
        [ -e "$INBOX_DIR/$counter_name" ] && continue
        # Сигнал о потолке уходил (есть .told) — задача модели закрывается зелёным.
        case "$counter" in *.told) ! declare -F alert_task >/dev/null || alert_task --resolve session-warden:inbox-stuck ;; esac
        rm -f "$counter"
    done
    # Метка «отдано» живёт, пока лежит её файл: взятый сессией файл уходит в
    # обработано/, и метка ему больше не нужна.
    for counter in "$state"/sent-*; do
        [ -e "$counter" ] || continue
        [ -e "$INBOX_DIR/${counter##*/sent-}.txt" ] || rm -f "$counter"
    done
    # Пустые входящие: причина прошлого отказа снимается, иначе второй эпизод
    # паузы промолчит о «смену не бужу».
    if [ -z "$(find "$INBOX_DIR" -maxdepth 1 -type f -print -quit 2>/dev/null)" ]; then
        rm -f "$state/inbox-refusal"
    fi
}

# Законный отказ двери (пауза, ротация, лимит) — одна строка на СМЕНЕ причины,
# без сигнала владельцу.
inbox_say_refusal() {  # причина
    local mark="$LOG_DIR/kick-state/inbox-refusal"
    [ "$(cat "$mark" 2>/dev/null)" = "$1" ] && return 0
    say "$1: $INBOX_N сообщений ждут в inbox, смену не бужу"
    printf '%s' "$1" > "$mark"
}

# Один раз на файл: сторож толкнул сессию потолок раз, она файл не берёт — дальше
# нужен человек. Метка «сказано» только при настоящей отправке: весть, придержанная
# дверью канала, не ушла.
inbox_signal_stuck() {  # имя файла, его время (эпоха)
    local told="$LOG_DIR/kick-state/repeat-$1.told" hhmm
    [ -e "$told" ] && return 0
    hhmm=$(date -d "@$2" +%H:%M)
    say "файл $hhmm на потолке повторов, не толкаю"
    tg_send "Сообщение от $hhmm: толкнул сессию $INBOX_KICK_CEILING раза, она его не берёт — оно лежит во входящих." --task session-warden:inbox-stuck --вид авария \
        && [ "$TG_SEND_HELD" = 0 ] && : > "$told"
    return 0
}

# Шаг толчка ветки 6а. Дверь спрашивается ПЕРВОЙ: на паузе, в ротации и в лимите
# ни потолок, ни сигнал не судятся — пауза СТОП, а придержанный сигнал пропал бы.
# Потолок — на файл, не на очередь: застрявшие сигналят и в выборку толчка не идут.
inbox_kick_step() {
    local state="$LOG_DIR/kick-state" reason line name epoch count target="" target_count=0
    reason=$(pane_gate_owner)
    if [ -n "$reason" ]; then
        inbox_say_refusal "$reason"
        return 0
    fi
    rm -f "$state/inbox-refusal"
    while IFS= read -r line; do
        name="${line#* }"; epoch="${line%%.*}"
        count=$(cat "$state/repeat-$name" 2>/dev/null || echo 0)
        [[ "$count" =~ ^[0-9]+$ ]] || count=0
        if [ "$count" -ge "$INBOX_KICK_CEILING" ]; then
            inbox_signal_stuck "$name" "$epoch"
        elif [ -z "$target" ]; then
            target="$name"; target_count="$count"
        fi
    done < <(find "$INBOX_DIR" -maxdepth 1 -type f -mmin +2 -printf '%T@ %f\n' 2>/dev/null | sort -n)
    [ -n "$target" ] || return 0
    if pane_kick_owner "В $INBOX_DIR лежат $INBOX_N сообщений владельца — свод одной командой: python3 scripts/inbox-digest.py; прочитанное перенеси в $INBOX_DIR/обработано/."; then
        echo $((target_count + 1)) > "$state/repeat-$target"
        say "в inbox $INBOX_N необработанных сообщений владельца — пинок в tmux (толчок $((target_count + 1)) из $INBOX_KICK_CEILING)"
        jlog "inbox_kick" "$SESSION_ID" "необработанных: $INBOX_N"
        return 0
    fi
    reason="${PANE_REFUSAL%%:*}"
    case "$reason" in
        пауза|ротация|лимит|"вопрос на экране") inbox_say_refusal "$reason" ;;
        *)
            if tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
                tg_send "У меня $INBOX_N ваших сообщений в inbox, но в tmux-панели не claude — агент выпал в оболочку. Поднимаю смену сейчас же, ответ будет от неё." --вид авария --task session-warden:no-agent || say "и сигнал не ушёл"
            else
                say "tmux-сессии нет — входящие некому отдать, сигнал владельцу"
                tg_send "У меня $INBOX_N ваших сообщений в очереди, но сессия агента не запущена." --вид авария --task session-warden:no-agent || say "и сигнал не ушёл"
            fi
            WARDEN_RC=1 ;;
    esac
}

# ── 6д. Скорость: недобор задач в работе — пинок, переизбыток — совет ───────
# Режим считает судья speed_mode.py; сторож только доносит его слово основной
# сессии. Ветка последняя из толкающих: пульс, лимит и входящие важнее недобора,
# а второй толчок в тот же проход мешал бы им дойти.
speed_judge_cfg() {  # число из блока «сторож» данных судьи
    python3 - "$PROJECT_DIR/harness/demons" "$1" 2>/dev/null <<'PY' || true
import sys
sys.path.insert(0, sys.argv[1])
import speed_mode
print(speed_mode.load_data()["сторож"][sys.argv[2]])
PY
}

# Пинок не отвечен, если идущих помощников не прибавилось к следующему пинку и судья
# с прошлого пинка не записал взятия по метке: взятая и сданная за окно задача
# из «в работе» уже ушла в очередь слияния, и одного счёта мало. Пометка blocked у
# предложенной карточки — тоже ответ: смена её разобрала, брать нечего. После
# нескольких неотвеченных подряд смена не берёт задачи сама — тогда слово владельцу.
speed_escalate() {  # в_работе, режим, эпоха прошлого пинка
    local work="$1" mode="$2" since="${3:-0}" state="$LOG_DIR/speed.unanswered" prev_work="$LOG_DIR/speed.kick.work"
    local count=0 after gap owner="$LOG_DIR/speed.owner" age="" taken blocked
    taken=$(tail -n 3000 "$LOG_DIR/режим-скорости.jsonl" 2>/dev/null | grep -a '"task.taken"' | python3 -c '
import datetime, json, sys
since = float(sys.argv[1])
rows = []
for line in sys.stdin:
    try:
        rows.append(json.loads(line))
    except ValueError:
        continue
print(sum(1 for r in rows if (r.get("data") or {}).get("откуда") == "метка"
          and datetime.datetime.fromisoformat(r["ts"]).timestamp() > since))' "$since" 2>/dev/null) || true
    blocked=$(python3 "$PROJECT_DIR/harness/demons/speed_mode.py" --заблокированы "$(cat "$LOG_DIR/speed.offered" 2>/dev/null)" 2>/dev/null) || true
    [ -f "$prev_work" ] && [ "${taken:-0}" = 0 ] && [ -z "$blocked" ] && [ "$work" -le "$(cat "$prev_work" 2>/dev/null || echo 999999)" ] \
        && count=$(( $(cat "$state" 2>/dev/null || echo 0) + 1 ))
    echo "$count" > "$state"
    echo "$work" > "$prev_work"
    # Отвеченный пинок снимает карточку: при вечном недоборе «ровно» не наступает.
    if [ "$count" = 0 ]; then
        rm -f "$LOG_DIR/speed.offered"
        alert_task --resolve session-warden:speed-unanswered
    fi
    after=$(speed_judge_cfg эскалация_после_пинков)
    gap=$(speed_judge_cfg эскалация_не_чаще_мин)
    [[ "$after" =~ ^[0-9]+$ && "$gap" =~ ^[0-9]+$ ]] || return 0
    [ "$count" -ge "$after" ] || return 0
    [ -f "$owner" ] && age=$(( ( $(date +%s) - $(stat -c '%Y' "$owner") ) / 60 ))
    if подавлен_кулдауном "$age" "$gap"; then return 0; fi
    # Служебное — под капот: разбирать «почему не берёт» модели по карточке, не владельцу.
    local text="Сторож $after раза просил взять задачи — в работе $work при режиме $mode. Смена не берёт, смотрю почему."
    jlog "speed_unanswered" "${SESSION_ID:-}" "$text"
    alert_task_rc --key session-warden:speed-unanswered --title="$text" --text="$text" && date +%s > "$owner" \
        || say "скорость: карточка о непринятых пинках не заведена"
}

speed_kick_step() {
    local judge="$PROJECT_DIR/harness/demons/speed_mode.py" kick="$LOG_DIR/speed.kick" over="$LOG_DIR/speed.over"
    local offered="$LOG_DIR/speed.offered"
    local last_kick=0 last_over=0 verdict rc=0 kind count take shown line1 work helpers mode text
    if [ "${TMUX_KICKED:-0}" = 1 ]; then say "скорость: молчу — в этом проходе уже был пинок"; return 0; fi
    if [ "${OWNER_WAITING:-0}" = 1 ]; then say "скорость: молчу — во входящих слово владельца"; return 0; fi
    # Пул тяжёлых прогонов при выпуске мест не даёт: «возьми ещё» плодило бы ждущих.
    if release_mark_owner >/dev/null; then say "скорость: молчу — идёт выпуск"; return 0; fi
    [ -f "$kick" ] && last_kick=$(stat -c '%Y' "$kick")
    [ -f "$over" ] && last_over=$(stat -c '%Y' "$over")
    verdict=$(python3 "$judge" --сторожу --последний-пинок "$last_kick" --предложено "$(cat "$offered" 2>/dev/null)" --последнее-лишнее "$last_over" 2>&1) || rc=$?
    if [ "$rc" != 0 ]; then say "скорость: судья не ответил (код $rc): $verdict"; return 0; fi
    IFS=$'\t' read -r kind count take <<<"$verdict"
    case "$kind" in
        недобор|лишнее|доведи) ;;
        # Отказ с причиной — ответ на пинок: прежние неотвеченные карточкой не станут.
        отказ) rm -f "$LOG_DIR/speed.unanswered" "$offered"; say "скорость: молчу — $count"; alert_task --resolve session-warden:speed-unanswered; return 0 ;;
        ровно) rm -f "$LOG_DIR/speed.unanswered" "$offered"; say "скорость: ровно"; alert_task --resolve session-warden:speed-unanswered; return 0 ;;
        *) say "скорость: $verdict"; return 0 ;;
    esac
    shown=$(python3 "$judge" --показать --коротко 2>/dev/null) || { say "скорость: слов судьи нет, пинок не шлю"; return 0; }
    line1=$(sed -n 1p <<<"$shown")
    if [ "$kind" = лишнее ]; then
        rm -f "$LOG_DIR/speed.unanswered" "$offered"
        alert_task --resolve session-warden:speed-unanswered
        text="[сторож скорости] $line1 Лишних задач в работе: $count. Новых задач не бери, начатые доводи."
        if agent_prompt "$text"; then
            date +%s > "$over"
            say "скорость: в работе больше режима на $count — совет в tmux"
            jlog "speed_over" "$SESSION_ID" "лишних задач: $count"
            HARNESS_LOG_DIR="$LOG_DIR" harness_event режим-скорости harness/demons/session-warden.sh speed.over ok "лишних=$count"
        else
            say "скорость: совет про лишнее не ушёл (${PANE_REFUSAL:-в панели: $(pane_cmd)})"
        fi
        return 0
    fi
    if [ "$kind" = доведи ]; then
        text="[сторож скорости] $line1 Начатых задач $count — новых задач не бери, помощников ставь на доведение начатых: ${take// /, }."
        if agent_prompt "$text"; then
            date +%s > "$kick"
            say "скорость: начатых $count, прошу довести: $take"
            jlog "speed_kick" "$SESSION_ID" "доведи $count: $take"
            HARNESS_LOG_DIR="$LOG_DIR" harness_event режим-скорости harness/demons/session-warden.sh speed.kick ok "доведи=$count" "задачи=$take"
            tr ' ' '\n' <<<"$take" >> "$offered"
        else
            say "скорость: пинок про доведение не ушёл (${PANE_REFUSAL:-в панели: $(pane_cmd)})"
        fi
        return 0
    fi
    work=$(sed -n 's/^В работе \([0-9][0-9]*\).*/\1/p' <<<"$shown")
    # Помощники частями одной карточки: судья называет их число, когда оно больше числа карточек.
    helpers=$(sed -n 's/^В работе [0-9][0-9]*, помощников \([0-9][0-9]*\).*/\1/p' <<<"$shown")
    work="${helpers:-$work}"
    mode=$(sed -n 's/^Режим «[^»]*»: \([0-9][0-9]*\) .*/\1/p' <<<"$shown")
    text="[сторож скорости] $line1 $(sed -n 2p <<<"$shown") Возьми ещё $count: ${take// /, } — на каждую оркестратора или одного помощника. В промпте метка «Часть: <id карточки>#1» (именно id из карты, не имя каталога), без неё задача не засчитается. Заблокирована — бери следующую по python3 scripts/work-queue.py dev-map.yaml --порядок. Брать нельзя — ответь: python3 harness/demons/speed_mode.py --не-беру \"причина\" --до ЧЧ:ММ (не дольше суток), до срока не спрошу."
    if agent_prompt "$text"; then
        date +%s > "$kick"
        say "скорость: недобор, прошу взять $count: $take"
        jlog "speed_kick" "$SESSION_ID" "добор $count: $take"
        HARNESS_LOG_DIR="$LOG_DIR" harness_event режим-скорости harness/demons/session-warden.sh speed.kick ok "добор=$count" "задачи=$take" "в_работе=${work:-?}"
        [[ "$work" =~ ^[0-9]+$ ]] && speed_escalate "$work" "${mode:-?}" "$last_kick"
        tr ' ' '\n' <<<"$take" >> "$offered"
    else
        say "скорость: пинок про недобор не ушёл (${PANE_REFUSAL:-в панели: $(pane_cmd)})"
    fi
    return 0
}
