#!/usr/bin/env bash
# Проба пульса 6в целым прогоном: повторный пинок — только при новости для владельца
# (отпечаток pulse.digest), а не по свежему транскрипту и не по движению работы.
#
# Слово владельца 22.12: «работа идёт, а новостей нет — молчать; писать только итог,
# проблему или вопрос». Итог виден в карте: карточка сдана или пункт её списка закрыт.
#
# Больной случай копий 17–19.12.2026 (sample-28): ответ смены на пинок освежает
# транскрипт, метка конца хода не обновилась — пульс видит «работа идёт» и пинает
# снова и снова, хотя нечего сообщить. Здесь судится ОБВЯЗКА: сколько пинков
# дошло до журнала при неизменном и при изменившемся состоянии, и тревога метки.
#
# Свой стенд: своя tmux-панель с подставным «агентом» (копия sleep под именем
# claude), свой LOG_DIR, свой канал (файл), своя карта. В боевую панель и в
# боевой канал проба не пишет ни байта.
#
# Дверь для мутаций: WARDEN_PULSE_IDLE_UNDER_TEST — путь к копии сторожа.
# Имена переменных латиницей (память: cyrillic-in-bash-names).
#
# Проба долгая, поэтому делится: bash scripts/test_warden_pulse_idle.sh [--случай повтор|новость|метка|ждёт]
set -uo pipefail
export LC_ALL=C.UTF-8
ONLY=""
if [ "$#" -gt 0 ]; then
    [ "$1" = --случай ] && ONLY="${2:-}"
    case "$ONLY" in повтор|новость|метка|ждёт) ;; *) echo "ПРОБА: вызов — [--случай повтор|новость|метка|ждёт]"; exit 1 ;; esac
fi
want() { [ -z "$ONLY" ] || [ "$ONLY" = "$1" ]; }

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DAEMON="${WARDEN_PULSE_IDLE_UNDER_TEST:-$HERE/../harness/demons/session-warden.sh}"
[ -f "$DAEMON" ] || { echo "ПЛОХО: сторожа нет по пути раскладки проекта: $DAEMON"; exit 1; }

# shellcheck disable=SC1091
. "$HERE/lib/test_helpers.sh"
T=$(mktemp -d)
PANE="warden-pidle-$$"
# Свой сервер tmux на прогон: панель стенда на боевом сервере ворота выката
# читали как работу агента (11.11.2026). Обёртка первой в PATH ведёт туда и
# голый tmux сторожа; TMUX снят, иначе клиент пошёл бы по сокету из неё.
# Сокет — в каталоге стенда (TMUX_TMPDIR) и уходит вместе с ним.
REAL_TMUX="$(command -v tmux)"
SOCK_NAME="$PANE"
unset TMUX TMUX_PANE
export TMUX_TMPDIR="$T/tmux"
mkdir -p "$T/tmux-bin" "$TMUX_TMPDIR"
printf '#!/bin/sh\nexec "%s" -L "%s" "$@"\n' "$REAL_TMUX" "$SOCK_NAME" > "$T/tmux-bin/tmux"
chmod +x "$T/tmux-bin/tmux"
export PATH="$T/tmux-bin:$PATH"
# Проба личности сторожа (self-prompt-live.sh) со стенда ушла бы фоном к модели
# через claude-run.sh стенда, а её тревога легла бы в канал стенда посреди
# чужого случая. Стенду — пустая проба.
printf '#!/bin/sh\nexit 0\n' > "$T/self-prompt-live.sh"
export SELF_PROMPT_LIVE_SH="$T/self-prompt-live.sh"
# Прогон, убитый KILL-ом, ловушку не зовёт: панель сама гасит свой сервер,
# когда прогона или каталога стенда не стало. Сервер — по pid из $TMUX панели:
# сокет к тому мигу может уйти вместе с каталогом. Сторож отвязан двойным
# fork: потомок claude в панели сторож сессий читал бы как работу агента.
pane_cmd() {  # $1 = команда панели → она же со сторожем жизни стенда
    printf '( { while kill -0 %s && [ -d %q ]; do sleep 2; done; s=${TMUX#*,}; kill "${s%%%%,*}"; } >/dev/null 2>&1 & ); %s' \
        "$$" "$T" "$1"
}
cleanup() { "$REAL_TMUX" -L "$SOCK_NAME" kill-server 2>/dev/null || true; rm -rf "$T"; }
trap cleanup EXIT

cp /bin/sleep "$T/claude"
mkdir -p "$T/project/scripts/lib" "$T/projects"
for f in work-queue.py limit_mark.py limit-in-log.py stall-in-log.py; do
    cp "$HERE/$f" "$T/project/scripts/"
done
cp "$HERE"/lib/*.py "$HERE/lib/config.sh" "$T/project/scripts/lib/"
# Подставной канал повторяет разбор доводов БОЕВОЙ двери: ключи исхода при
# лимите («--несмотря-на-лимит», «--не-досылать») идут ПЕРЕД текстом, и
# редакция, писавшая «$1», стала записывать в канал сам ключ.
cat > "$T/project/scripts/tg_send.sh" <<KANAL
#!/usr/bin/env bash
for A in "\$@"; do
    case "\$A" in --*) continue ;; esac
    printf '%s\n' "\$A" >> "$T/kanal.txt"
    break
done
KANAL
chmod +x "$T/project/scripts/tg_send.sh"
# Писатель тревог стенда: пишет доводы вызова в файл, карту не трогает.
cat > "$T/project/scripts/alert-task.py" <<'TREVOGA'
#!/usr/bin/env python3
import os, sys
open(os.environ["ALERTS_FILE"], "a").write(" ".join(sys.argv[1:]) + "\n")
TREVOGA
export ALERTS_FILE="$T/alerts.txt"
# HEAD проекта — часть отпечатка: стенду нужен свой репозиторий.
( cd "$T/project" && git init -q && git -c user.name=t -c user.email=t@t commit -q --allow-empty -m start ) >/dev/null 2>&1
TR_DIR="$T/projects/${T//\//-}-project"
mkdir -p "$TR_DIR"
TRANSCRIPT="$TR_DIR/proba.jsonl"

# Пороги и умолчания — из конфига пакета, сверху — свои места и пороги стенда.
# Образец: в пакете он лежит рядом (harness/config), в проекте — только
# установленный (/etc/harness). Без полного набора ключей сторож падает на
# первом же незаданном (set -u), и проба судила бы падение, а не поведение.
SEED=""
for c in "$HERE/../config/harness.conf" "${HARNESS_CONF:-/etc/harness/harness.conf}"; do
    [ -f "$c" ] && { SEED="$c"; break; }
done
[ -n "$SEED" ] || { echo "ПЛОХО: образца harness.conf нет ни в пакете, ни в /etc/harness — проверять нечем"; exit 1; }
cp "$SEED" "$T/harness.conf"
cat >> "$T/harness.conf" <<CONF
AGENT_USER="$(id -un)"
LOG_DIR="$T/log"
PROJECT_DIR="$T/project"
STATE_DIR="$T/state"
TMUX_SESSION="$PANE"
AGENT_START_CMD="$T/claude 600"
SERVICE_LOCKS_SUBDIR="проверка"
# Направление карты стенд задаёт САМ: прибор очереди фильтрует задачи по
# ACTIVE_LINE, а образец конфига берётся боевой. Без этой строки проба судила
# не поведение сторожа, а настройку машины: на линии, отличной от «hr», все
# задачи стенда отбрасывались, «ждут» приходило пустым, и сторож законно будил
# смену — три случая краснели на ЛЮБОМ исправном коде (замер 15.10.2026, линия
# машины переставлена на harness).
ACTIVE_LINE="hr"
CTX_WINDOW_TOKENS=400000  # не-секрет: размер окна модели в токенах, а не ключ
SILENCE_MAX_MIN=30
PULSE_MAX_MIN=30
PULSE_OWNER_MIN=60
LIMIT_STALL_MIN=20
TG_CHAT_ID=""
TG_TOKEN_FILE="/nonexistent"
CONF

tmux new-session -d -s "$PANE" -c "$T/project" "$(pane_cmd "exec $T/claude 3600")"
wait_for 60 stand_agent_up "$PANE" \
    || { echo "ПЛОХО: подставной агент не встал в панель — проверять нечего"; exit 1; }

ok=1
# «Назад» считается от часов в миг вызова, не от старта прогона: под нагрузкой
# прогон идёт минутами, и метки от застывшего NOW отставали от свежего ответа
# смены — П5в краснела на исправном коде.
ago() { echo $(( $(date +%s) - $1 * 60 )); }
iso() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }

# Стенд с нуля. $1 = карта: blocked | work
stand() {
    rm -rf "$T/log" "$T/state" "$T/kanal.txt" "$T/alerts.txt"
    mkdir -p "$T/log/inbox/обработано" "$T/state/panel-state"
    : > "$TRANSCRIPT"
    if [ "$1" = work ]; then
        printf '%s\n' '{"queue": [], "lines": [{"id": "hr", "tasks": [{"id": "hr.a", "status": "plan", "blocked": "ждёт владельца"}, {"id": "hr.b", "status": "wip", "checklist": [{"label": "часть", "done": false}]}, {"id": "hr.c", "status": "wip"}]}]}' \
            > "$T/project/dev-map.yaml"
    else
        printf '%s\n' '{"queue": ["hr.a"], "lines": [{"id": "hr", "tasks": [{"id": "hr.a", "status": "plan", "blocked": "ждёт владельца: решение"}]}]}' \
            > "$T/project/dev-map.yaml"
    fi
}
answer() { printf '{"type":"assistant","timestamp":"%s"}\n' "$(iso "$(ago "$1")")" >> "$TRANSCRIPT"; }
refusal() {
    printf '{"type":"assistant","error":"rate_limit","apiErrorStatus":429,"isApiErrorMessage":true,"timestamp":"%s"}\n' \
        "$(iso "$(ago "$1")")" >> "$TRANSCRIPT"
}
touched() { touch -d "@$(ago "$1")" "$TRANSCRIPT"; }        # mtime транскрипта, мин назад
report() { ago "$1" > "$T/log/last_report"; touch -d "@$(ago "$1")" "$T/log/last_report"; }
turn_end() { echo $(( $(ago "$1") + ${2:-0} )) > "$T/log/turn-end.stamp"; }
owner_said() { echo "слово" > "$T/log/inbox/обработано/$1.txt"; touch -d "@$(ago "$1")" "$T/log/inbox/обработано/$1.txt"; }
# Второй обход немоты: пинок стоит дольше KICK_ANSWER_WAIT_MIN, ответа не было.
# Объявление «Работа встала» идёт только после него — в том же обходе, что и
# первый пинок, смена не успевает ответить.
stall_kick() { local at; at=$(ago "$1"); echo "$at" > "$T/log/stall.kick"; touch -d "@$at" "$T/log/stall.kick"; }
mark() { printf '%s %s\n' "$(ago "$2")" "$1" > "$T/log/лимит-подписки.состояние"; }

run() {
    # HARNESS_ACTIVE_LINE задаётся И ЗДЕСЬ: судья направления (config.py)
    # ставит окружение ВЫШЕ файла, и строка в конфиге стенда одна настройку
    # машины не перебивает — проба оставалась красной на исправном коде при
    # HARNESS_ACTIVE_LINE=product (находка ревью 15.10.2026).
    env -u TMUX HARNESS_CONF="$T/harness.conf" HARNESS_INSTALL_CONF="$T/harness.conf" \
        HARNESS_ACTIVE_LINE=hr \
        HARNESS_PANEL_STATE="$T/state/panel-state" CLAUDE_PROJECTS_DIR="$T/projects" \
        bash "$DAEMON" >> "$T/log/warden.out" 2>&1 < /dev/null
}
said() { local n; n=$(grep -c -- "$1" "$T/kanal.txt" 2>/dev/null); echo "${n:-0}"; }
event() { local n; n=$(grep -c "\"event\":\"$1\"" "$T/log/rotation.jsonl" 2>/dev/null); echo "${n:-0}"; }
check() {  # $1=ждём $2=вышло $3=зачем
    if [ "$1" = "$2" ]; then printf '  ок    %s\n' "$3"
    else printf '  ПЛОХО %s: вышло «%s», ждали «%s»\n' "$3" "$2" "$1"; ok=0
        sed 's/^/        /' "$T/log/warden.out" | tail -15; fi
}

kicks() { event pulse_kick; }
# Время идёт: к следующему обходу пинок и отчёт состарились, смена ответила на пинок.
# $1 = минут назад пинок
age_marks() {
    touch -d "@$(ago "$1")" "$T/log/pulse.kick" 2>/dev/null
    report 64
    answer 5; touched 5
}
# Коммит с файлом $2 (каталоги создаются): пустой коммит путей не трогает.
commit() {
    ( cd "$T/project" && mkdir -p "$(dirname "$2")" && echo "$RANDOM" > "$2" && git add -- "$2" \
        && git -c user.name=t -c user.email=t@t commit -q -m "$1" ) >/dev/null 2>&1
}
SUBDIR="${TRANSCRIPT%.jsonl}/subagents"
map_change() { sed -i "s/$1/$2/" "$T/project/dev-map.yaml"; }

if want повтор; then
# П1: все карточки ждут, помощников нет, метка конца хода сутки старая; три обхода
# подряд, между ними только ответ смены на пинок — пинок ровно один.
stand blocked; answer 5; turn_end 1440; touched 5; report 64; owner_said 300; run
age_marks 31; run
age_marks 31; run
check 1 "$(kicks)" "П1: три обхода без изменений при пустой очереди — пинок один"
check 1 "$(said 'не отчитывается')" "П1: владельцу о «не отчитывается» сказано один раз, не три"

# П2: wip-карточка без блокера; пинок был 31 мин назад, после него только ответ
# смены и новый отчёт, HEAD и карта те же — второго пинка нет, причина названа.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300; run
age_marks 31; run
check 1 "$(kicks)" "П2: ответ смены на пинок не считается движением — второго пинка нет"
check 1 "$(grep -c 'с прошлого статуса ничего не изменилось' "$T/log/warden.out")" "П2: причина молчания названа в журнале"

# П2б: между пинками только коммит передачи в пути-данных — не движение.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300; run
commit "передача" docs/handover/h.md; age_marks 31; run
check 1 "$(kicks)" "П2б: коммит передачи между пинками не считается движением"

# П2в: правка файла кода без коммита между пинками — работа, а не новость.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300; run
mkdir -p "$T/project/code"; echo "правка" > "$T/project/code/wip.py"; age_marks 31; run
check 1 "$(kicks)" "П2в: незакоммиченная правка кода между пинками — новостей нет, пинка нет"
rm -rf "$T/project/code"

# П6: помощник писал между пинками — работа идёт, новостей нет.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300
mkdir -p "$SUBDIR"; echo '{}' > "$SUBDIR/h.jsonl"; touch -d "@$(ago 100)" "$SUBDIR/h.jsonl"; run
touch "$SUBDIR/h.jsonl"; age_marks 31; run
check 1 "$(kicks)" "П6: БОЛЬНОЙ СЛУЧАЙ 22.12: помощники работают, новостей нет — пинка нет"
rm -rf "$SUBDIR"

fi

if want новость; then
# П3: между пинками только коммит кода — работа, а не итог.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300; run
commit "работа" code/work.py; age_marks 31; run
check 1 "$(kicks)" "П3: коммит кода без закрытого пункта — пинка нет"

# П7 (живость): карточка сдана — итог, о нём просят сказать.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300; run
map_change '"hr.b", "status": "wip"' '"hr.b", "status": "test"'; age_marks 31; run
check 2 "$(kicks)" "П7: карточка сдана между пинками — пульс просит итог"

# П7б (живость): закрыт пункт списка карточки — итог части.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300; run
map_change '"done": false' '"done": true'; age_marks 31; run
check 2 "$(kicks)" "П7б: закрыт пункт списка — пульс просит итог"

# П8: об итоге смена сказала сама — второй раз не просят.
stand work; answer 5; turn_end 5 3; touched 5; report 64; owner_said 300; run
map_change '"done": false' '"done": true'; touch -d "@$(ago 31)" "$T/log/pulse.digest"; report 5; run
age_marks 31; run
check 1 "$(kicks)" "П8: отчёт смены после итога — новостей больше нет, пинка нет"

# П4: слово владельца между пинками — пинок есть.
stand blocked; answer 5; turn_end 1440; touched 5; report 64; owner_said 300; run
owner_said 50; age_marks 31; run
check 2 "$(kicks)" "П4: владелец сказал слово между пинками — пульс пинает"

fi

if want метка; then
# П5: метка конца хода на 5 ч старше ответа, смена не в ходу — тревога; свежая метка — снята.
stand blocked; answer 40; turn_end 300; touched 40; report 64; owner_said 300; run
check 1 "$(grep -c -- '--key session-warden:turn-stamp-stale' "$T/alerts.txt" 2>/dev/null)" "П5: метка отстала — тревога turn-stamp-stale заведена"
# П5б: долгий ход — ответы свежие, метка старая: тревоги нет.
stand blocked; answer 5; turn_end 300; touched 5; report 64; owner_said 300; run
check 0 "$(grep -c -- '--key session-warden:turn-stamp-stale' "$T/alerts.txt" 2>/dev/null)" "П5б: долгий ход, ответы свежие — тревоги нет"
# П5в: ответ старый, но транскрипт пишется (долгий инструмент) — смена в ходу.
stand blocked; answer 40; turn_end 300; touched 5; report 64; owner_said 300; run
check 0 "$(grep -c -- '--key session-warden:turn-stamp-stale' "$T/alerts.txt" 2>/dev/null)" "П5в: транскрипт пишется, ответа давно нет — тревоги нет"
stand blocked; answer 40; turn_end 40 0; touched 40; report 64; owner_said 300; run
check 0 "$(grep -c -- '--key session-warden:turn-stamp-stale' "$T/alerts.txt" 2>/dev/null)" "П5: свежая метка — тревоги нет"
check 1 "$(grep -c -- '--resolve session-warden:turn-stamp-stale' "$T/alerts.txt" 2>/dev/null)" "П5: свежая метка — тревога снята"

fi

if want ждёт; then
# ── П9: пинок «Работы не видно» и ответ «жду» ───────────────────────────────
# Больной случай sample-28 25.12: в очереди числится работа, смена отвечает «жду», а пинок
# приходит каждые полчаса. Считаются обе ветки: пинок тишины и пинок немоты.
idle_kicks() { echo $(( $(event silence_kick) + $(grep -c 'пробую разбудить смену' "$T/log/warden.out") )); }
reply() {  # $1 = минут назад, $2 = последние слова хода
    printf '{"type":"assistant","timestamp":"%s","message":{"content":[{"type":"text","text":"%s"}]}}\n' \
        "$(iso "$(ago "$1")")" "$2" >> "$TRANSCRIPT"
}
tool() {  # $1 = минут назад, $2 = команда
    printf '{"type":"assistant","timestamp":"%s","message":{"content":[{"type":"tool_use","name":"Bash","input":{"command":"%s"}}]}}\n' \
        "$(iso "$(ago "$1")")" "$2" >> "$TRANSCRIPT"
}
# Первый обход у всех случаев общий: смена стоит 50 мин, пинок ушёл. Дальше — его снимок.
stand work; answer 50; touched 50; report 64; owner_said 300; run
IDLE_BASE=$(idle_kicks)
check да "$([ "$IDLE_BASE" -ge 1 ] && echo да || echo нет)" "П9: простой без ответа — пинок ушёл"
cp -a "$T/log" "$T/idle-log"; cp "$T/project/dev-map.yaml" "$T/idle-map"; cp "$TRANSCRIPT" "$T/idle-transcript"
idle_again() {  # $1 = минут назад первый пинок
    rm -rf "$T/log" "$T/kanal.txt"; cp -a "$T/idle-log" "$T/log"
    cp "$T/idle-map" "$T/project/dev-map.yaml"; cp "$T/idle-transcript" "$TRANSCRIPT"
    local mark
    for mark in idle.kick stall.kick лимит-подписки.пинок; do
        [ ! -f "$T/log/$mark" ] || touch -d "@$(ago "$1")" "$T/log/$mark"
    done
}
more_kicks() { run; [ "$(idle_kicks)" -gt "$IDLE_BASE" ] && echo да || echo нет; }

idle_again 46; reply 45 "Стою: жду решения владельца."; touched 45
check нет "$(more_kicks)" "П9: БОЛЬНОЙ СЛУЧАЙ sample-28: смена ответила «жду», ничего не изменилось — пинка нет"
check да "$([ "$(said 'Работа встала')" -ge 1 ] && echo да || echo нет)" "П9: простой не немой — владельцу о нём сказано"
check "0 1" "$(said 'Бужу сам каждые') $(said 'смена ответила, что ждёт')" "П9: владельцу названо удержание, а не «бужу каждые N минут»"
idle_again 46; reply 45 "Стою: жду решения владельца."; refusal 44; touched 44
run
check "1 0" "$(grep -c 'лимит (срок не назван) — пинка не трачу' "$T/log/warden.out") $(grep -c '^.*немота .* смена ответила, что ждёт' "$T/log/warden.out")" \
    "П9з: после «жду» упёрлась в лимит — будит лимитная ветка, «жду» её не держит"
idle_again 46; reply 45 "Беру следующую карточку."; touched 45
tmux respawn-pane -k -t "$PANE" "$(pane_cmd "printf %s \"\$(cat '$HERE/fixtures/pane-question/dialog-ask-80x24.txt')\"; exec $T/claude 3600")"
question_up() { stand_agent_up "$PANE" && python3 "$HERE/lib/pane_question.py" own "$PANE" | grep -c . >/dev/null; }
wait_for 60 question_up || { echo "ПЛОХО: вопрос в панели стенда не узнан — проверять нечего"; exit 1; }
check нет "$(more_kicks)" "П9и: смена стоит на вопросе в своём окне — пинка нет"
check "1 0 0" "$(said 'Смена стоит на вопросе') $(said 'в tmux-панели не claude') $(said 'Работа встала')" \
    "П9и: владельцу сказано о вопросе, а не «выпал в оболочку» и не «причина не названа»"
check "1 1" "$(grep -c 'своём окне — не пинаю' "$T/log/warden.out") $(grep -c 'своём окне — не бужу' "$T/log/warden.out")" "П9и: причина молчания названа обеими ветками"
tmux respawn-pane -k -t "$PANE" "$(pane_cmd "exec $T/claude 3600")"
wait_for 60 stand_agent_up "$PANE" || { echo "ПЛОХО: подставной агент не вернулся в панель"; exit 1; }
idle_again 46; reply 45 "Беру следующую карточку."; touched 45
check да "$(more_kicks)" "П9б: настоящий простой: ответила «беру» и встала — пинок повторяется"
# Остальные границы — прямым вопросом к судье повтора: целый обход идёт десятки секунд.
idle_judge() {  # $1 = функция сторожа
    LOG_DIR="$T/log" PROJECT_DIR="$T/project" HARNESS_SCRIPTS="$HERE" TRANSCRIPT="$TRANSCRIPT" HARNESS_ACTIVE_LINE=hr \
        WORK=2 WAITING="" bash -c 'source "$HARNESS_SCRIPTS/lib/warden_signs.sh"; source "$HARNESS_SCRIPTS/lib/warden_agent.sh"; source "$HARNESS_SCRIPTS/lib/warden_nudges.sh"; "$1"' _ "$1"
}
idle_waits() {  # $1 = минут назад пинок; смена у приглашения, состояние запомнено
    stand work; owner_said 300
    idle_judge idle_state > "$T/log/idle.kick"; touch -d "@$(ago "$1")" "$T/log/idle.kick"
}
holds() { if idle_judge idle_reply_holds; then echo да; else echo нет; fi; }
idle_waits 46; reply 45 "Жду владельца."
check да "$(holds)" "П9: ответила «жду» — повтор держится (условие для случаев ниже)"
idle_waits 46; tool 45 "bash scripts/tg_send.sh --статус 'Дальше: ждём прогон'"; reply 45 "Статус отправлен."
check да "$(holds)" "П9а: «ждём» сказано в статусе владельцу — повтор держится"
idle_waits 46; reply 45 "Жду прогон."; tool 44 "ls"
check нет "$(holds)" "П9в: после «жду» ход оборвался на инструменте — повтор законен"
idle_waits 46; reply 50 "Жду владельца."
check нет "$(holds)" "П9г: «жду» сказано до пинка, на пинок ответа нет — повтор законен"
idle_waits 46; reply 45 "Жду владельца."
map_change '{"id": "hr.c", "status": "wip"}' '{"id": "hr.c", "status": "wip"}, {"id": "hr.d", "status": "plan"}'
check нет "$(holds)" "П9д: в очереди появилась работа — повтор законен"
idle_waits 46; reply 45 "Жду владельца."; owner_said 40
check нет "$(holds)" "П9е: пришло слово владельца — повтор законен"
idle_waits 46; reply 45 "Карточка hr.a ждёт живой проверки, беру следующую."
check нет "$(holds)" "П9к: ждёт карточка, а не смена — повтор законен"
idle_waits 46; reply 45 "Владелец ждёт ответа, продолжаю работу."
check нет "$(holds)" "П9л: ждёт владелец, а не смена — повтор законен"
idle_waits 46; tool 45 "bash scripts/tg_send.sh --статус 'A ждёт проверки. Делается: B'"; reply 44 "Беру следующую карточку."
check нет "$(holds)" "П9м: «ждёт проверки» в статусе — повтор законен"
idle_waits 100; tool 99 "bash scripts/tg_send.sh --статус 'Дальше: ждём прогон'"; tool 60 "ls"; reply 59 "Прогон зелёный, беру следующую."
check нет "$(holds)" "П9н: после статуса «ждём» смена работала — повтор законен"
idle_waits 46; reply 45 "Жду помощника."; touched 45
mkdir -p "$SUBDIR"; echo '{}' > "$SUBDIR/h.jsonl"; touch -d "@$(ago 40)" "$SUBDIR/h.jsonl"
check нет "$(holds)" "П9о: помощник писал после «жду» и пропал — повтор законен"
touch -d "@$(ago 46)" "$SUBDIR/h.jsonl"
check да "$(holds)" "П9о: помощник кончил до «жду» — повтор держится"
rm -rf "$SUBDIR"
idle_waits 125; reply 124 "Жду владельца."
check нет "$(holds)" "П9ж: предел ожидания истёк — повтор законен"

fi

(( ok )) && { echo "SELFTEST: зелёный (проба пульса: отпечаток состояния и тревога метки конца хода)"; exit 0; }
echo "SELFTEST: КРАСНЫЙ"; exit 1
