#!/usr/bin/env bash
#
# test_dispatcher_stall_watch.sh — проба сторожа harness/demons/dispatcher-stall-watch.sh.
#
# Настоящий сторож; подставлены и названы: Bot API (свой HTTP-сервер с
# pending_update_count), emergency-send и systemctl (файлы стенда через ключи
# DISPATCH_STALL_EMERGENCY / DISPATCH_STALL_SYSTEMCTL), паспорт и пороги (свои
# файлы HARNESS_INSTALL_CONF / HARNESS_CONF с LOG_DIR стенда). Боевой юнит и
# боевой канал не задеваются.
#
# Третья работа — страж ответа владельцу (случаи О1–О18, спека
# .tasks/hr.alert-self-sensors-attention/spec.md §8.2): заглушка tmux и обёртка
# python3 в своём PATH, свой HARNESS_PANEL_STATE, подставной tg_send.sh в
# PROJECT_DIR стенда, «сейчас» — дверь OWNER_REPLY_NOW. Сторож, прибор и pane.sh
# берутся рядом с пробой: мутации идут «из-копии».
#
#   bash scripts/test_dispatcher_stall_watch.sh [--сторож <путь>]
set -uo pipefail
export LC_ALL=C.UTF-8
# Проект и пакет стенда — из его конфига: у механизмов окружение старше конфига, и
# PROJECT_DIR/HARNESS_STARTER зовущего (стенд поезда выпуска) увели бы их в чужое дерево.
unset PROJECT_DIR HARNESS_STARTER
# Журнал стенда задаёт паспорт стенда, а загрузчик конфига ставит окружение
# выше файла: унаследованный LOG_DIR уводил сторожа в чужой каталог, и проба
# краснела на чистом коде (прибор мутаций с LOG_DIR=… — 17 случаев из 17).
unset LOG_DIR HARNESS_LOG_DIR
KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
WATCH="$KOREN/harness/demons/dispatcher-stall-watch.sh"
[ "${1:-}" = "--сторож" ] && WATCH="$2"
[ -r "$WATCH" ] || { echo "ПРОБА: нет сторожа $WATCH"; exit 1; }
source "$KOREN/scripts/lib/selftest_cases.sh"

T=$(mktemp -d /tmp/proba-stall-XXXXXX)
API_PID=""
trap '[ -n "$API_PID" ] && kill "$API_PID" 2>/dev/null; rm -rf "$T"' EXIT

mkdir -p "$T/log" "$T/project"
printf '000:СТЕНДОВЫЙ' > "$T/token"
cat > "$T/api.py" <<'PYEOF'
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
port, pending_file, ready = int(sys.argv[1]), sys.argv[2], sys.argv[3]
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        n = int(open(pending_file).read().strip() or 0)
        raw = json.dumps({"ok": True, "result": {"url": "", "pending_update_count": n}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(raw))); self.end_headers()
        self.wfile.write(raw)
    do_POST = do_GET
    def log_message(self, *_): pass
s = HTTPServer(("127.0.0.1", port), H); open(ready, "w").close(); s.serve_forever()
PYEOF
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
echo 0 > "$T/pending"
python3 "$T/api.py" "$PORT" "$T/pending" "$T/ready" > "$T/api.out" 2>&1 &
API_PID=$!
for _ in $(seq 40); do [ -e "$T/ready" ] && break; sleep 0.25; done
[ -e "$T/ready" ] || { echo "ПРОБА: Bot API стенда не поднялся"; cat "$T/api.out"; exit 1; }

printf '#!/bin/sh\necho "$1 | $2" >> "%s/alarms"\n' "$T" > "$T/emergency"
printf '#!/bin/sh\ncase "$1" in\n is-active) exit 0 ;;\n show) echo 0 ;;\n restart) echo "$2" >> "%s/restarts" ;;\nesac\n' "$T" > "$T/systemctl"
chmod +x "$T/emergency" "$T/systemctl"
cat > "$T/install.conf" <<CONF
PROJECT_DIR="$T/project"
PROJECT_NAME="стенд"
LOG_DIR="$T/log"
TG_CHAT_ID="777000"
TG_TOKEN_FILE="$T/token"
AGENT_USER="$(id -un)"
CONF

run_watch() {  # $1=ENABLED $2=HEAL [$3=ACK_CHECK_ENABLED] («-»/пусто — ключа в конфиге нет)
    cat > "$T/harness.conf" <<CONF
SERVICE_LOCKS_SUBDIR="services"
$([ "$1" = - ] || echo "DISPATCH_STALL_ENABLED=\"$1\"")
$([ "$2" = - ] || echo "DISPATCH_STALL_HEAL=\"$2\"")
$([ -z "${3:-}" ] || echo "DISPATCH_ACK_CHECK_ENABLED=\"$3\"")
DISPATCH_STALL_HEAL_WAIT="0"
DISPATCH_STALL_EMERGENCY="$T/emergency"
DISPATCH_STALL_SYSTEMCTL="$T/systemctl"
CONF
    HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
    TG_API_BASE="http://127.0.0.1:$PORT" bash "$WATCH" >/dev/null 2>&1
}
stand() {  # $1=возраст признака, с; $2=ждущих сообщений
    rm -f "$T/alarms" "$T/restarts" "$T/log/dispatcher-stall.told"
    echo $(( $(date +%s) - $1 )) > "$T/log/tg-dispatcher.alive"
    echo "$2" > "$T/pending"
}
count() { [ -e "$1" ] && wc -l < "$1" || echo 0; }

stand 600 3; run_watch 1 0
case_check "признак старый + в канале есть новое — одна тревога" 1 "$(count "$T/alarms")"
grep -q "приём канала встал" "$T/alarms" 2>/dev/null; case_check "тревога называет обрыв" 0 $?
run_watch 1 0
case_check "повтор в окне — тишина" 1 "$(count "$T/alarms")"
stand 600 0; run_watch 1 0
case_check "признак старый, в канале пусто — тишина" 0 "$(count "$T/alarms")"
stand 10 3; run_watch 1 0
case_check "признак свежий, в канале есть новое — тишина" 0 "$(count "$T/alarms")"
stand 600 3; run_watch 0 0
case_check "сторож выключен ключом — тишина" 0 "$(count "$T/alarms")"
stand 600 3; run_watch 1 0
case_check "DISPATCH_STALL_HEAL=0 — юнит не перезапускается" 0 "$(count "$T/restarts")"
# Умолчания ключей судятся БЕЗ ключа: случай, задающий ключ сам, слеп к
# умолчанию в коде. Сторож и самолечение включает смена, не раскладчик.
stand 600 3; run_watch - 0
case_check "ключа DISPATCH_STALL_ENABLED нет — сторож выключен" 0 "$(count "$T/alarms")"
stand 600 3; run_watch 1 -
case_check "ключа DISPATCH_STALL_HEAL нет — юнит не перезапускается" 0 "$(count "$T/restarts")"
stand 600 3; run_watch 1 1
case_check "DISPATCH_STALL_HEAL=1 и признак не ожил — рестарт юнита (условие пробы)" 1 "$(count "$T/restarts")"

# Сверка квитанций «принял»: настоящий check-ack-receipts.py рядом со сторожем.
# Круг свежий и ключа круга нет — тревога может прийти только от сверки.
ack_stand() {  # $1=ok|- — есть ли удачная квитанция на сообщение 90-секундной давности
    local now msg_id
    now=$(date +%s); msg_id="$(( now - 90 )).000000001"
    rm -rf "$T/alarms" "$T/log/dispatcher-ack.told" "$T/log/inbox" "$T/log/доставка.jsonl"
    stand 10 0
    mkdir -p "$T/log/inbox/обработано"
    echo "стенд" > "$T/log/inbox/обработано/$msg_id.txt"
    jq -cn --arg s "$(( now - 7200 ))" \
        '{event:"delivery.ack_journal_on", outcome:"ok", data:{started_at:$s}}' >> "$T/log/доставка.jsonl"
    # Квитанцию ждёт только сообщение канала: строку delivery.queued пишет диспетчер.
    jq -cn --arg ts "$msg_id" '{event:"delivery.queued", outcome:"ok", data:{ts:$ts}}' >> "$T/log/доставка.jsonl"
    [ "$1" = ok ] && jq -cn --arg ts "$msg_id" --arg s "$(( now - 89 ))" \
        '{event:"delivery.ack", outcome:"ok", data:{ts:$ts, sent_at:$s}}' >> "$T/log/доставка.jsonl"
    return 0
}
ack_stand -; run_watch - 0
case_check "сообщение 90 с без квитанции, ключа круга нет — одна тревога" 1 "$(count "$T/alarms")"
grep -q "принял" "$T/alarms" 2>/dev/null; case_check "тревога называет «принял»" 0 $?
run_watch - 0
case_check "квитанции нет, тот же набор — тишина" 1 "$(count "$T/alarms")"
ack_stand ok; run_watch - 0
case_check "квитанция есть — тишина" 0 "$(count "$T/alarms")"
ack_stand -; run_watch - 0 0
case_check "DISPATCH_ACK_CHECK_ENABLED=0 — тишина" 0 "$(count "$T/alarms")"

# Тревога о квитанциях — по НОВЫМ сообщениям, не по часам (опыт копии CF, ffb4db1).
# Больной случай CF 09.11: одна и та же весть о двух старых сообщениях уходила каждый
# час, а весть о новом ждала конца часа. Прибор — заглушка через дверь DISPATCH_ACK_CHECK
# со строками вида настоящего («<ts>: принято N с назад, …»); N растёт от прогона к
# прогону, как у настоящего, — поэтому «то же сообщение» судится по ts, а не по строке.
# Свой LOG_DIR; emergency — заглушка, отказ задаётся файлом.
AD="$T/ack-new"
mkdir -p "$AD/log"
sed "s#^LOG_DIR=.*#LOG_DIR=\"$AD/log\"#" "$T/install.conf" > "$AD/install.conf"
cat > "$AD/check.py" <<PYEOF
import sys
from pathlib import Path
tick = Path("$AD/tick")
n = int(tick.read_text() or 0) + 1 if tick.exists() else 1
tick.write_text(str(n))
lines = [l for l in Path("$AD/found").read_text(encoding="utf-8").splitlines() if l]
for ts in lines:
    print(f"{ts}: принято {60 + n * 37} с назад, квитанции «принял» нет")
sys.exit(1 if lines else 0)
PYEOF
printf '#!/bin/sh\n[ "$(cat "%s/emergency-rc")" = 0 ] || exit 1\necho "$1 | $2" >> "%s/alarms"\n' "$AD" "$AD" > "$AD/emergency"
chmod +x "$AD/emergency"
A=1762700000.000000001; B=1762700100.000000002
ack_new_stand() {  # $1 — значение DISPATCH_ACK_TELL_MIN в конфиге («-» — ключа нет)
    rm -f "$AD/alarms" "$AD/tick" "$AD/log/dispatcher-ack.told"
    echo 0 > "$AD/emergency-rc"
    cat > "$AD/harness.conf" <<CONF
SERVICE_LOCKS_SUBDIR="services"
DISPATCH_STALL_EMERGENCY="$AD/emergency"
DISPATCH_STALL_SYSTEMCTL="$T/systemctl"
DISPATCH_ACK_CHECK="$AD/check.py"
$([ "$1" = - ] || echo "DISPATCH_ACK_TELL_MIN=\"$1\"")
CONF
}
run_ack() {  # доводы — ts, которые прибор найдёт без квитанции
    printf '%s\n' "$@" > "$AD/found"
    HARNESS_INSTALL_CONF="$AD/install.conf" HARNESS_CONF="$AD/harness.conf" bash "$WATCH" >/dev/null 2>&1
    echo "$?" > "$AD/rc"
}
told() { [ -e "$AD/log/dispatcher-ack.told" ] && paste -sd, "$AD/log/dispatcher-ack.told" || echo нет-файла; }

# К1: ключ 0 снимает часовую паузу у старого сторожа, а повтора всё равно быть не
# должно: молчание о названном держит набор названных ts, а не часы.
ack_new_stand 0; run_ack "$A"; run_ack "$A"
case_check "К1: тот же {A} два прогона, DISPATCH_ACK_TELL_MIN=0 — одна тревога" 1 "$(count "$AD/alarms")"
# К2: новое сообщение — весть сразу, без ключа (умолчание старого сторожа — час паузы).
ack_new_stand -; run_ack "$A"; run_ack "$A" "$B"
case_check "К2: {A}, затем {A,B}, ключа нет — две тревоги" 2 "$(count "$AD/alarms")"
case_check "К2: вторая тревога называет B и молчит об A" да \
    "$(tail -1 "$AD/alarms" 2>/dev/null | grep -F "$B" | grep -qvF "$A" && echo да || echo нет)"
# К3: в файле — ровно найденный набор ts: ответили на A — A уходит, файл не растёт.
ack_new_stand -; run_ack "$A" "$B"; run_ack "$B"
case_check "К3: {A,B}, затем {B} — в файле только B" "$B" "$(told)"
run_ack "$B"
case_check "К3: ещё раз {B} — новой тревоги нет" 1 "$(count "$AD/alarms")"
# К4: файл прежнего формата (эпоха прошлой вести) — не ts: тревогу не гасит и уходит.
ack_new_stand -; echo 1700000000 > "$AD/log/dispatcher-ack.told"; run_ack "$A"
case_check "К4: в файле старая эпоха, найдено {A} — код 0" 0 "$(cat "$AD/rc")"
case_check "К4: старая эпоха — одна тревога" 1 "$(count "$AD/alarms")"
case_check "К4: старая эпоха — в файле только A" "$A" "$(told)"
# К5: emergency отказал — A не считается названным: следующий прогон говорит о нём,
# третий молчит (ключ 0 — чтобы молчание держал набор, а не пауза).
ack_new_stand 0; echo 1 > "$AD/emergency-rc"; run_ack "$A"
case_check "К5: emergency отказал — файл не записан" нет-файла "$(told)"
echo 0 > "$AD/emergency-rc"; run_ack "$A"; run_ack "$A"
case_check "К5: после отказа — одна тревога об A, повтора нет" 1 "$(count "$AD/alarms")"
case_check "К5: после отказа — в файле A" "$A" "$(told)"
# К6: часового ключа нет ни у сторожа, ни в мутациях проб: живой ключ обещал бы
# повтор, которого уже нет.
case_check "К6: DISPATCH_ACK_TELL_MIN нет в стороже" 0 "$(grep -c 'DISPATCH_ACK_TELL_MIN' "$WATCH")"
case_check "К6: DISPATCH_ACK_TELL_MIN нет в probe-mutations.yaml" 0 \
    "$(grep -c 'DISPATCH_ACK_TELL_MIN' "$KOREN/harness/config/probe-mutations.yaml")"

# ═══ Страж ответа владельцу (третья работа, спека hr.alert-self-sensors-attention §5, §8.2) ═══
# Свой LOG_DIR, свой HARNESS_PANEL_STATE, заглушка tmux и обёртка python3 первыми в
# своём PATH, подставной tg_send.sh в PROJECT_DIR стенда. «Сейчас» — дверь
# OWNER_REPLY_NOW (эпоха); все моменты стенда отсчитаны от неё, а она — от
# настоящих часов: судья ротации меряет по ним.
OR="$T/or"
REAL_PY=$(command -v python3)
mkdir -p "$T/bin" "$T/projects"
cat > "$T/bin/tmux" <<'TMUXEOF'
#!/usr/bin/env bash
# Подделка tmux стенда: пишет каждый вызов, отвечает из файлов стенда.
st="${PROBA_OR_DIR:?подделка tmux позвана вне стенда}"
printf '%s\n' "$*" >> "$st/tmux-calls"
case "$1" in
    has-session)
        [ ! -e "$st/tmux-hangs" ] || exec sleep 600
        [ "$(cat "$st/tmux-session")" = есть ] ;;
    display-message)
        [ "$(cat "$st/tmux-answers")" = да ] || exit 1
        case "$*" in
            *pane_dead*) cat "$st/pane-dead" ;;
            *pane_current_command*) cat "$st/pane-cmd" ;;
            *) exit 1 ;;
        esac ;;
    capture-pane) cat "$st/pane-screen" 2>/dev/null; exit 0 ;;
    *) exit 0 ;;
esac
TMUXEOF
cat > "$T/bin/python3" <<PYWRAP
#!/usr/bin/env bash
# Обёртка стенда: считает вызовы прибора --просрочено, по файлу стенда вешает его,
# остальное отдаёт настоящему python3.
case "\$*" in *delivery-latency.py*--просрочено*)
    echo "\$*" >> "\${PROBA_OR_DIR:?}/cli-calls"
    [ ! -e "\$PROBA_OR_DIR/instrument-hangs" ] || exec sleep 600 ;;
esac
exec "$REAL_PY" "\$@"
PYWRAP
chmod +x "$T/bin/tmux" "$T/bin/python3"

or_stand() {  # свежий стенд стража; OR_NOW — «сейчас» случая
    rm -rf "$OR"
    mkdir -p "$OR/log/inbox/обработано" "$OR/panel" "$OR/project/scripts"
    OR_NOW=$(date +%s)
    : > "$OR/log/tg_out.jsonl"
    : > "$OR/harness.conf"
    echo есть > "$OR/tmux-session"; echo да > "$OR/tmux-answers"
    echo 0 > "$OR/pane-dead"; echo claude > "$OR/pane-cmd"
    echo 0 > "$OR/send-rc"
    cat > "$OR/project/scripts/tg_send.sh" <<SENDEOF
#!/usr/bin/env bash
# Подставная дверь канала: доводы одной строкой на вызов, код — из файла стенда.
printf '%s ' "\$@" >> "$OR/sent"; printf '\n' >> "$OR/sent"
exit "\$(cat "$OR/send-rc")"
SENDEOF
    chmod +x "$OR/project/scripts/tg_send.sh"
    cat > "$OR/install.conf" <<CONF
PROJECT_DIR="$OR/project"
PROJECT_NAME="стенд"
LOG_DIR="$OR/log"
TG_CHAT_ID="777000"
TG_TOKEN_FILE="$T/token"
AGENT_USER="$(id -un)"
PANEL_STATE_DIR="$OR/panel"
CONF
}
# Внешний предел — чтобы случай про висящий вызов краснел, а не вешал пробу: сторож
# обязан уложиться сам, его собственные пределы короче. 45 с под нагрузкой обрывали и здорового сторожа
# (откат обновления копии), поэтому предел с запасом, а висящая подделка спит дольше него.
run_or() {  # [ENABLED] — прогон стража; «сейчас» = OR_AT (иначе OR_NOW), круг — OR_STALL, tmux — OR_TMUX_LIMIT
    cat > "$OR/harness.conf" <<CONF
SERVICE_LOCKS_SUBDIR="services"
TMUX_SESSION="proba-or-$$"
DISPATCH_STALL_ENABLED="${OR_STALL:-0}"
DISPATCH_ACK_CHECK_ENABLED="0"
DISPATCH_STALL_EMERGENCY="$T/emergency"
DISPATCH_STALL_SYSTEMCTL="$T/systemctl"
PANE_TMUX_TIMEOUT="${OR_TMUX_LIMIT:-60}"
OWNER_REPLY_WATCH_ENABLED="${1:-1}"
OWNER_REPLY_MAX_MIN="5"
CHANNEL_REPLY_MAX_AGE_MIN="120"
CONF
    env -u TMUX -u HARNESS_LOG_DIR -u LOG_DIR PATH="$T/bin:$PATH" PROBA_OR_DIR="$OR" \
        HARNESS_INSTALL_CONF="$OR/install.conf" HARNESS_CONF="$OR/harness.conf" \
        HARNESS_PANEL_STATE="$OR/panel" CLAUDE_PROJECTS_DIR="$T/projects" \
        OWNER_REPLY_NOW="${OR_AT:-$OR_NOW}" TG_API_BASE="http://127.0.0.1:$PORT" \
        timeout -k 2 300 bash "$WATCH" >> "$OR/watch.out" 2>&1 < /dev/null
}
msg() {  # $1 = inbox|done, $2 = возраст, с (от OR_NOW; минус — позже), $3 = текст → имя файла
    local dir="$OR/log/inbox" at=$(( OR_NOW - $2 ))
    [ "$1" = done ] && dir="$dir/обработано"
    printf '%s\n' "${3:-вопрос стенда}" > "$dir/$at.000000000.txt"
    touch -d "@$at" "$dir/$at.000000000.txt"
    echo "$at.000000000.txt"
}
reply() {  # $1 = from_session (true|false), $2 = сдвиг от OR_NOW, с
    jq -cn --arg ts "$(date -d "@$(( OR_NOW + $2 ))" --iso-8601=seconds)" --argjson s "$1" \
        '{ts:$ts, from_session:$s, text:"ответ по сути: стенд проверил и вот итог"}' >> "$OR/log/tg_out.jsonl"
}
door() {  # $1 = сдвиг момента метки «ответ не нужен» от OR_NOW, с
    echo "стенд: владелец написал «ок»" > "$OR/log/reply-not-needed"
    touch -d "@$(( OR_NOW + $1 ))" "$OR/log/reply-not-needed"
}
or_env() {  # судьи паузы и лимита ставят метки и читают транскрипт смены только в каталогах стенда
    env HARNESS_INSTALL_CONF="$OR/install.conf" HARNESS_CONF="$OR/harness.conf" \
        HARNESS_PANEL_STATE="$OR/panel" LOG_DIR="$OR/log" CLAUDE_PROJECTS_DIR="$T/projects" "$@"
}
sent() { count "$OR/sent"; }
sent_has() { grep -qF -- "$1" "$OR/sent" 2>/dev/null && echo да || echo нет; }
worked() {  # $1 = сколько минут назад смена дала последний ответ модели
    local folder="$T/projects/${OR//\//-}-project"
    rm -rf "$folder"; mkdir -p "$folder"
    jq -cn --arg ts "$(date -u -d "$1 minutes ago" +%Y-%m-%dT%H:%M:%S.000Z)" \
        '{type:"assistant", entrypoint:"cli", timestamp:$ts, message:{role:"assistant", content:[{type:"text", text:"работаю"}]}}' \
        > "$folder/shift.jsonl"
}
decision() { [ -e "$OR/log/owner-reply.episode" ] && cut -f2 "$OR/log/owner-reply.episode" | head -1 || echo нет-метки; }
tmux_calls() { local n; n=$(grep -cE -- "$1" "$OR/tmux-calls" 2>/dev/null); echo "${n:-0}"; }
said_why() {  # при красном — что сказал страж, а не догадка
    tail -3 "$OR/watch.out" "$OR/log/dispatcher-stall-watch.log" 2>/dev/null | sed 's/^/      страж: /'
}

echo "── страж ответа владельцу ──"
or_stand; NAME=$(msg done 360); run_or
case_check "О1: обработано/ 6 мин, ответа нет, панель claude — одна весть" 1 "$(sent)"
case_check "О1: весть говорит «взяла его»" "да" "$( [ "$(sent_has 'взяла его')" = да ] && [ "$(sent_has 'ещё не взяла')" = нет ] && echo да || echo нет)"
case_check "О1: весть идёт через дверь с --не-досылать" "да" "$(sent_has '--не-досылать')"
case_check "О1: метка эпизода называет сообщение и решение told" "$NAME	told" "$(cut -f1,2 "$OR/log/owner-reply.episode" 2>/dev/null)"
case_check "О1: в панель ни одного send-keys" 0 "$(tmux_calls '^send-keys')"
[ "$(sent)" = 1 ] || said_why
run_or
case_check "О1: второй прогон того же эпизода — ни вести, ни вызова двери" 1 "$(sent)"

or_stand; msg done 360 >/dev/null; reply true -60; run_or
case_check "О2: ответ смены позже сообщения — тишина" 0 "$(sent)"
case_check "О2: ответ есть — метки эпизода нет" нет-метки "$(decision)"
or_stand; msg done 360 >/dev/null; reply true 60; run_or
case_check "О2: ответ позже «сейчас» не виден — весть" 1 "$(sent)"

or_stand; msg done 360 >/dev/null; reply false -60; run_or
case_check "О3: весть демона (from_session=false) не ответ — весть" 1 "$(sent)"

or_stand; msg done 360 >/dev/null; door -60; run_or
case_check "О4: дверь «ответ не нужен» новее сообщения — тишина" 0 "$(sent)"
or_stand; msg done 360 >/dev/null; door 60; run_or
case_check "О4: дверь с моментом позже «сейчас» не закрывает — весть" 1 "$(sent)"
or_stand; msg done 2400 >/dev/null; door -1860; run_or
case_check "О4: дверь старше «сейчас» на 31 мин закрывает навсегда — тишина" 0 "$(sent)"
case_check "О4: дверь старше 31 мин — метки эпизода нет" нет-метки "$(decision)"

or_stand; msg done 360 >/dev/null
or_env python3 "$KOREN/scripts/pause.py" --поставить "проба: владелец остановил" --кто владелец >/dev/null 2>&1
or_env python3 "$KOREN/scripts/pause.py" --идёт-ли >/dev/null 2>&1 \
    || { echo "ПРОБА: pause.py не поставил паузу на стенде — проверять нечего"; exit 1; }
run_or
case_check "О5: пауза владельца — ни вести" 0 "$(sent)"
case_check "О5: пауза — решение silent:пауза" "silent:пауза" "$(decision)"
or_stand; msg done 360 >/dev/null
or_env python3 "$KOREN/scripts/limit_mark.py" --поставить limit >/dev/null 2>&1
or_env python3 "$KOREN/scripts/limit_mark.py" --лимит-держится >/dev/null 2>&1 \
    || { echo "ПРОБА: limit_mark.py не поставил метку лимита — проверять нечего"; exit 1; }
run_or
case_check "О5: лимит — подставная дверь не звана" 0 "$(sent)"
case_check "О5: лимит — решение silent:лимит" "silent:лимит" "$(decision)"
or_stand; msg done 360 >/dev/null
jq -cn --arg ts "$(date -d "@$(( $(date +%s) - 120 ))" --iso-8601=seconds)" '{event:"rotate_command", ts:$ts}' > "$OR/log/rotation.jsonl"
run_or
case_check "О5: rotate_command 2 мин назад — ни вести" 0 "$(sent)"
case_check "О5: ротация — решение silent:ротация" "silent:ротация" "$(decision)"

for kind in сессии-нет bash мертва; do
    or_stand; msg done 360 >/dev/null
    case "$kind" in
        сессии-нет) echo нет > "$OR/tmux-session" ;;
        bash) echo bash > "$OR/pane-cmd" ;;
        мертва) echo 1 > "$OR/pane-dead" ;;
    esac
    run_or
    case_check "О6 ($kind): агента нет — ни вести" 0 "$(sent)"
    case_check "О6 ($kind): решение отложено — метки эпизода нет" нет-метки "$(decision)"
    case_check "О6 ($kind): строка в журнале стража" "да" "$([ "$(count "$OR/log/dispatcher-stall-watch.log")" -ge 1 ] && echo да || echo нет)"
    case_check "О6 ($kind): страж не поднимал сессию и не писал в панель" 0 "$(tmux_calls '^(new-session|send-keys)')"
done

or_stand; msg inbox 360 >/dev/null; run_or
case_check "О7: файл во входящих — одна весть" 1 "$(sent)"
case_check "О7: весть говорит «ещё не взяла его»" "да" "$(sent_has 'ещё не взяла его')"
# Файл лежит во входящих и после доставки: смена уносит его, ответив (25.12.2026, 16:31 и 19:28).
or_stand; NAME=$(msg inbox 360)
jq -cn --arg ts "${NAME%.txt}" '{event:"delivery.kick_sent", outcome:"ok", data:{"ts_список":$ts}}' > "$OR/log/доставка.jsonl"
run_or
case_check "О7: толчок принят, файл во входящих — «уже получила его»" "да" \
    "$( [ "$(sent_has 'уже получила его')" = да ] && [ "$(sent_has 'ещё не взяла')" = нет ] && echo да || echo нет)"
or_stand; msg inbox 360 >/dev/null
jq -cn '{event:"delivery.kick_sent", outcome:"ok", data:{"ts_список":"1.000000000"}}' > "$OR/log/доставка.jsonl"
run_or
case_check "О7: принят толчок ЧУЖОГО сообщения — «ещё не взяла его»" "да" "$(sent_has 'ещё не взяла его')"

or_stand; msg done 299 >/dev/null; run_or
case_check "О8: возраст 299 с — тишина" 0 "$(sent)"
or_stand; msg done 300 >/dev/null; run_or
case_check "О8: возраст ровно 300 с — весть" 1 "$(sent)"

or_stand; msg done 360 >/dev/null
for i in $(seq 0 29); do
    if [ $(( i / 5 % 2 )) = 1 ]; then
        [ -e "$OR/log/лимит-подписки.состояние" ] \
            || or_env python3 "$KOREN/scripts/limit_mark.py" --поставить limit >/dev/null 2>&1
    else
        rm -f "$OR/log/лимит-подписки.состояние"
    fi
    run_or
done
# Первый прогон — без лимита, поэтому весть ровно одна (спека: «≤ 1» внутри эпизода).
case_check "О9: лимит мигает 6 раз за 30 прогонов внутри эпизода — одна весть" 1 "$(sent)"

or_stand; msg done 360 >/dev/null; echo 3 > "$OR/send-rc"; run_or
case_check "О10: дверь придержала (код 3) — решение silent:лимит" "silent:лимит" "$(decision)"
run_or
case_check "О10: после кода 3 следующий прогон дверь не зовёт" 1 "$(sent)"
or_stand; msg done 360 >/dev/null; echo 1 > "$OR/send-rc"; run_or
case_check "О10: дверь отказала (код 1) — метки эпизода нет" нет-метки "$(decision)"
run_or
case_check "О10: после кода 1 следующий прогон — ровно один новый вызов" 2 "$(sent)"
# Код 4 — правила канала отвергли текст: тот же текст через минуту отвергнут снова.
or_stand; msg done 360 >/dev/null; echo 4 > "$OR/send-rc"; run_or
case_check "О10а: отказ правил (код 4) — решение silent:отказ-правил" "silent:отказ-правил" "$(decision)"
run_or; run_or
case_check "О10а: после кода 4 следующие прогоны дверь не зовут" 1 "$(sent)"
case_check "О10а: отказ записан одним событием channel.rules_refused" 1 \
    "$(grep -c '"channel.rules_refused"' "$OR/log/канал-отказы-правил.jsonl" 2>/dev/null || echo 0)"

or_stand; msg done 1000 >/dev/null; run_or
case_check "О11: первый эпизод — весть" 1 "$(sent)"
reply true 10
OR_AT=$(( OR_NOW + 60 )) run_or
case_check "О11: ответ появился — метка эпизода снята" нет-метки "$(decision)"
case_check "О11: конец эпизода записан owner_reply.closed" "да" \
    "$(grep -q '"owner_reply.closed"' "$OR/log/ответы-в-канал.jsonl" 2>/dev/null && echo да || echo нет)"
msg done -100 >/dev/null
OR_AT=$(( OR_NOW + 500 )) run_or
case_check "О11: новое просроченное сообщение — новый эпизод, одна весть" 2 "$(sent)"

or_stand; msg done 360 >/dev/null; rm -f "$OR/log/tg_out.jsonl"; run_or
case_check "О12: нет tg_out.jsonl — тишина" 0 "$(sent)"
case_check "О12: нет журнала — одна строка журнала стража" 1 "$(count "$OR/log/dispatcher-stall-watch.log")"

or_stand; msg done 360 >/dev/null; run_or 0
case_check "О13: OWNER_REPLY_WATCH_ENABLED=0 — прибор не зван" 0 "$(count "$OR/cli-calls")"
case_check "О13: OWNER_REPLY_WATCH_ENABLED=0 — ни вести" 0 "$(sent)"

or_stand; msg done 360 >/dev/null; echo node > "$OR/pane-cmd"; run_or
case_check "О14: панель node — агент на месте, весть" 1 "$(sent)"
or_stand; msg done 360 >/dev/null; echo нет > "$OR/tmux-answers"; run_or
case_check "О14: tmux не ответил («?») — об агенте не судим, весть" 1 "$(sent)"
PANE_LIB="$KOREN/scripts/lib/pane.sh"
for cmd_kind in claude:0 node:0 bash:1; do
    case_check "О14: pane_is_agent ${cmd_kind%%:*} — код ${cmd_kind##*:}" "${cmd_kind##*:}" \
        "$(bash -c 'source "$1" >/dev/null 2>&1; pane_is_agent "$2"; echo $?' _ "$PANE_LIB" "${cmd_kind%%:*}" 2>/dev/null | tail -1)"
done

for told in новее старше нет; do
    or_stand; msg done 900 >/dev/null; echo нет > "$OR/tmux-session"; run_or
    case_check "О15 ($told): прогон 1, сессии нет — отложено" нет-метки "$(decision)"
    echo есть > "$OR/tmux-session"
    case "$told" in
        новее) touch -d "@$(( OR_NOW - 300 ))" "$OR/log/agent-pane.told" ;;
        старше) touch -d "@$(( OR_NOW - 1200 ))" "$OR/log/agent-pane.told" ;;
    esac
    run_or
    if [ "$told" = новее ]; then
        case_check "О15: сторож сказал после сообщения — silent:агента-нет" "silent:агента-нет" "$(decision)"
        case_check "О15: сторож сказал после сообщения — вести нет" 0 "$(sent)"
    else
        case_check "О15 (метка $told): сторож промолчал — одна весть told" "1 told" "$(sent) $(decision)"
    fi
done

# Все случаи выше держат круг выключенным, поэтому порча на пути стража, обрывающая
# запуск, им не видна. Здесь в одном запуске обе беды: признак круга устарел И есть
# просрочка; предел проверяется настоящим висящим вызовом.
stale_loop() {
    echo $(( $(date +%s) - 600 )) > "$OR/log/tg-dispatcher.alive"
    echo 3 > "$T/pending"
    rm -f "$T/alarms"
}
or_stand; msg done 360 >/dev/null; stale_loop
OR_STALL=1 run_or
case_check "О16: круг + просрочка за один запуск — весть стража" 1 "$(sent)"
case_check "О16: круг + просрочка за один запуск — тревога круга" 1 "$(count "$T/alarms")"

or_stand; msg done 360 >/dev/null; stale_loop; touch "$OR/instrument-hangs"
OR_STALL=1 run_or
case_check "О16: прибор висит — сторож уложился сам" 0 "$?"
case_check "О16: прибор висит — вести нет" 0 "$(sent)"
case_check "О16: прибор висит — тревога круга дошла" 1 "$(count "$T/alarms")"

or_stand; msg done 360 >/dev/null; stale_loop; touch "$OR/tmux-hangs"
OR_STALL=1 OR_TMUX_LIMIT=1 run_or
case_check "О16: has-session висит — сторож уложился сам" 0 "$?"
case_check "О16: has-session висит — об агенте не судим, весть" 1 "$(sent)"
case_check "О16: has-session висит — тревога круга дошла" 1 "$(count "$T/alarms")"

# Смена отвечает модели: о сообщении напоминают ей, а владельцу — если и это не помогло.
or_stand; NAME=$(msg done 360); worked 1; run_or
case_check "О17: смена работает — владельцу ни вести" 0 "$(sent)"
case_check "О17: смена работает — решение nudged" nudged "$(decision)"
case_check "О17: напоминание ушло смене одно, от имени сторожа и с файлом сообщения" 1 \
    "$(tmux_calls "^send-keys .*$NAME.*сторож ответа")"
[ "$(decision)" = nudged ] || said_why
OR_AT=$(( OR_NOW + 239 )) run_or
case_check "О17: 599 с, смена работает — владельцу ни вести" 0 "$(sent)"
case_check "О17: повторный прогон — напоминание по-прежнему одно" 1 "$(tmux_calls '^send-keys .*сторож ответа')"
OR_AT=$(( OR_NOW + 240 )) run_or
case_check "О17: 600 с без ответа — весть владельцу, хотя смена работает" "1 told" "$(sent) $(decision)"
OR_AT=$(( OR_NOW + 300 )) run_or
case_check "О17: после вести эпизод решён — второй нет" 1 "$(sent)"

or_stand; msg done 360 >/dev/null; worked 1; run_or
reply true 30
OR_AT=$(( OR_NOW + 60 )) run_or
case_check "О17: ответила после напоминания — ни вести, эпизод закрыт" "0 нет-метки" "$(sent) $(decision)"

or_stand; msg done 360 >/dev/null; worked 1; run_or
worked 7
OR_AT=$(( OR_NOW + 60 )) run_or
case_check "О17: после напоминания смена встала — весть сразу, не дожидаясь 10 мин" "1 told" "$(sent) $(decision)"

or_stand; msg done 360 >/dev/null; worked 5; run_or
case_check "О17: модель молчит 5 мин — весть сразу, без напоминания" "1 told 0" "$(sent) $(decision) $(tmux_calls '^send-keys')"

or_stand; msg done 360 >/dev/null; worked 1; printf ' 1. Yes\n Esc to cancel\n' > "$OR/pane-screen"; run_or
case_check "О17: в окне открыт вопрос, напоминание не вошло — весть сразу" "1 told 0" "$(sent) $(decision) $(tmux_calls '^send-keys')"
# Напомнив, страж не вправе замолчать: на пятой минуте владелец весть не получил, и ротация или
# смерть смены после напоминания оставили бы его без неё навсегда.
rotation_started() {  # $1 = сколько секунд назад началась ротация
    jq -cn --arg ts "$(date -d "@$(( $(date +%s) - $1 ))" --iso-8601=seconds)" '{event:"rotate_command", ts:$ts}' > "$OR/log/rotation.jsonl"
}
or_stand; msg done 360 >/dev/null; worked 1; run_or
rotation_started 30
OR_AT=$(( OR_NOW + 60 )) run_or
case_check "О18: ротация после напоминания — молчит, но эпизод не решён" "0 nudged" "$(sent) $(decision)"
rm -f "$OR/log/rotation.jsonl"
OR_AT=$(( OR_NOW + 240 )) run_or
case_check "О18: ротация прошла, ответа нет — на 10-й минуте весть" "1 told" "$(sent) $(decision)"

or_stand; msg done 360 >/dev/null; worked 1; run_or
rotation_started 200
OR_AT=$(( OR_NOW + 240 )) run_or
case_check "О18: ротация ещё идёт на 10-й минуте — весть" "1 told" "$(sent) $(decision)"

or_stand; msg done 360 >/dev/null; worked 1; run_or
echo нет > "$OR/tmux-session"
OR_AT=$(( OR_NOW + 60 )) run_or
case_check "О18: агент пропал после напоминания — 7-я минута без вести" "0 nudged" "$(sent) $(decision)"
OR_AT=$(( OR_NOW + 240 )) run_or
case_check "О18: агента нет и на 10-й минуте — весть, хотя сторож сессий молчит" "1 told" "$(sent) $(decision)"

or_stand; msg done 360 >/dev/null; worked 1; run_or
echo нет > "$OR/tmux-session"; touch -d "@$(( OR_NOW + 100 ))" "$OR/log/agent-pane.told"
OR_AT=$(( OR_NOW + 240 )) run_or
case_check "О18: о пропаже агента уже сказал сторож сессий — второй вести нет" "0 silent:агента-нет" "$(sent) $(decision)"

or_stand; msg done 360 >/dev/null; worked 1; run_or
or_env python3 "$KOREN/scripts/pause.py" --поставить "проба: владелец остановил" --кто владелец >/dev/null 2>&1
OR_AT=$(( OR_NOW + 240 )) run_or
case_check "О18: владелец поставил паузу после напоминания — ни вести" "0 silent:пауза" "$(sent) $(decision)"

or_stand; NAME=$(msg done 360); worked 1
printf '❯ напоминание %s\n' "$NAME" > "$OR/pane-screen"; run_or
case_check "О18: напоминание осталось в строке ввода — весть сразу" "1 told" "$(sent) $(decision)"

# Текст сообщения — чужие слова: в окно идёт только путь к файлу.
or_stand; msg inbox 360 '/clear; rm -rf данные' >/dev/null; worked 1; run_or
case_check "О18: слов владельца в напоминании нет" "nudged 0" "$(decision) $(tmux_calls 'send-keys.*(clear|данные)')"
# Stop-хук не требует ответа в ходе, начатом служебным текстом: таким напоминание сняло бы требование.
sed -n 's/^send-keys .* -l -- //p' "$OR/tmux-calls" | jq -Rc '{type:"user", message:{role:"user", content:.}}' > "$OR/nudge.jsonl"
case_check "О18: ход от напоминания для Stop-хука не служебный" "1 False" \
    "$(count "$OR/nudge.jsonl") $(PYTHONPATH="$KOREN/scripts/lib" "$REAL_PY" -c 'import sys, channel_reply; print(channel_reply.turn_started_by_service(sys.argv[1]))' "$OR/nudge.jsonl")"
rm -rf "$T/projects/${OR//\//-}-project"

[ "$CASES_FAILED" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: $CASES_PATHS путей"; exit 0; }
echo "ПРОБА КРАСНАЯ: $CASES_FAILED из $CASES_PATHS"; exit 1
