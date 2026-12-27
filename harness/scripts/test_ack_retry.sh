#!/usr/bin/env bash
# Проба квитанции «принял»: реакция-отметка на сообщение владельца, запасной
# текст при отказе API реакции; повтор — только при отказе сети, ответ API с
# ошибкой не повторяется (двойная квитанция); смена стоит на лимите — следом одна весть
# со сроком на эпизод.
# Условие своё: подставной curl в своём PATH, функции берутся из боевого файла
# разбором, а не копией. Другой диспетчер: HARNESS_DISPATCHER=<путь>, его части — рядом, в lib/.
set -uo pipefail
export LC_ALL=C.UTF-8
DISPATCHER="${HARNESS_DISPATCHER:-$(dirname "$(readlink -f "$0")")/tg-dispatcher.sh}"
. "$(dirname "$(readlink -f "$0")")/lib/test_helpers.sh"
T=$(mktemp -d /tmp/proba-ack-retry-XXXXXX); trap 'rm -rf "$T"' EXIT
SRC="$T/dispatcher.sh"   # диспетчер вместе с частями
demon_text "$DISPATCHER" > "$SRC"
mkdir -p "$T/bin"

# Тело функции по имени; однострочная кончается на своей строке.
fn_body() {
    awk -v head="$1() {" '
        index($0, head) == 1 { on = 1; print; if ($0 ~ /}[[:space:]]*$/) exit; next }
        on { print; if ($0 ~ /^}/) exit }' "$SRC"
}
# Подставное — только событие доставки (в каталог пробы). say — боевая: она пишет и в
# stdout, и подставная без этого спрятала бы склейку её строки с ответом Bot API.
harness_event() { shift 3; printf '%s\n' "$@" > "$T/ev"; }
otdelit_sekret() { :; }
agent_kick() { :; }
# kvitanciya и всё, что она зовёт из того же файла (замыкание по именам): помощник
# вроде post_reaction или bot_call берётся сам, под любым именем. Подставные из
# файла не брать.
{ echo ". '$(dirname "$(readlink -f "$DISPATCHER")")/lib/say.sh'"; sed -n '/^SAY_TEE=/p' "$SRC"; } > "$T/fn.sh"
for root in kvitanciya owner_receipt_async sobesednik_v_ochered; do
    fn_body "$root" > "$T/root.sh"
    [ -s "$T/root.sh" ] || { echo "ПРОБА КРАСНАЯ: функция $root не найдена"; exit 1; }
    cat "$T/root.sh" >> "$T/fn.sh"
done
grep -oE '^[^ #(]+\(\) *\{' "$SRC" | sed 's/() *{$//' \
    | grep -vxE 'kvitanciya|owner_receipt_async|sobesednik_v_ochered|harness_event|otdelit_sekret|agent_kick' > "$T/names"
[ -s "$T/names" ] || { echo "ПРОБА КРАСНАЯ: разбор функций файла пуст"; exit 1; }
taken=" kvitanciya "
grew=1
while [ "$grew" = 1 ]; do
    grew=0
    while IFS= read -r name; do
        case "$taken" in *" $name "*) continue ;; esac
        grep -qw -- "$name" "$T/fn.sh" || continue
        fn_body "$name" >> "$T/fn.sh"; taken="$taken$name "; grew=1
    done < "$T/names"
done

# curl: метод — из строки url конфига на stdin (curl -K -), доводы — в args.<метод>;
# первые FAIL_N вызовов метода FAIL_METHOD — rc=28, потом ответ по методу.
cat > "$T/bin/curl" <<'C'
#!/usr/bin/env bash
method=$(sed -n 's@^url = ".*/\([A-Za-z]*\)"$@\1@p' | head -1)
echo "${method:-?}" >> "$STATE/methods"
printf '%s\0' "$@" > "$STATE/args.${method:-?}"
if [ "$method" = "$FAIL_METHOD" ] || [ "$FAIL_METHOD" = any ]; then
    n=$(cat "$STATE/n" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "$STATE/n"
    [ "$n" -le "$FAIL_N" ] && exit 28
fi
case "$method" in
    setMessageReaction) printf '%s' "$REPLY_REACTION" ;;
    sendMessage) printf '%s' "$REPLY_TEXT" ;;
    *) printf '%s' '{"ok":false,"description":"проба: неизвестный метод"}' ;;
esac
C
chmod +x "$T/bin/curl"

# Поля запроса из доводов curl: пары имя=значение (--data-urlencode, -d, -F…)
# или тело JSON (-d '{…}', --json) — способ сборки запроса не судится.
cat > "$T/fields.py" <<'P'
import json, sys
args = open(sys.argv[1], "rb").read().decode().split("\0")[:-1]
data_flags = {"--data-urlencode", "-d", "--data", "--data-raw", "--data-binary",
              "--json", "-F", "--form", "--form-string"}
out = {}
for flag, value in zip(args, args[1:]):
    if flag not in data_flags:
        continue
    if value.lstrip().startswith("{"):
        out.update(json.loads(value))
    elif "=" in value:
        key, val = value.split("=", 1)
        out[key] = val
print(json.dumps(out, ensure_ascii=False))
P
EMOJI="👀"   # не значение по умолчанию: вшитое в код эмодзи проба увидит
field() {  # $1 = метод, $2 = выражение jq над полями запроса
    [ -e "$T/args.$1" ] || { echo "нет запроса $1"; return; }
    python3 "$T/fields.py" "$T/args.$1" | jq -c --arg e "$EMOJI" "$2"
}
reaction_ok() {  # запрос реакции: чат, сообщение владельца, одна отметка из конфига
    field setMessageReaction '[(.chat_id|tostring) == "1", (.message_id|tostring) == "2",
        ((.reaction // "null") | if type == "string" then fromjson else . end)
            == [{type: "emoji", emoji: $e}]] | all'
}

# run MSG_ID FAIL_METHOD FAIL_N REPLY_REACTION REPLY_TEXT →
# «<вызовов реакции> <вызовов текста> <исход> <method>»
run() {
    rm -f "$T/n" "$T/ev" "$T/methods" "$T/say" "$T"/args.*
    ( export PATH="$T/bin:$PATH" STATE="$T" FAIL_METHOD="$2" FAIL_N="$3" \
        REPLY_REACTION="$4" REPLY_TEXT="$5" KVITANCIYA_PAUZA_S=0 ACK_REACTION_EMOJI="$EMOJI"
      API=x LOG_DIR="$T" DISPATCH_LOG="$T/say" SAY_LOG="$T/say"
      . "$T/fn.sh"; kvitanciya 1 ts "$1" "принял: текст" ) > "$T/out" 2> "$T/err"
    printf '%s %s %s %s\n' "$(grep -cx setMessageReaction "$T/methods" 2>/dev/null)" \
        "$(grep -cx sendMessage "$T/methods" 2>/dev/null)" \
        "$(head -1 "$T/ev" 2>/dev/null)" "$(sed -n 's/^method=//p' "$T/ev" 2>/dev/null)"
}
# Прежние пути (текст, без способа в событии): «<вызовов curl> <исход>,».
run_text() {  # FAIL_N REPLY
    local out; out=$(run "" any "$1" "" "$2")
    echo "$(cat "$T/n" 2>/dev/null || echo 0) $(head -1 "$T/ev" 2>/dev/null)," \
        "$([ "$(echo "$out" | cut -d' ' -f1)" = 0 ] && echo без-реакции || echo с-реакцией)"
}
error_of() { sed -n 's/^error=//p' "$T/ev" 2>/dev/null; }

bad=0 paths=0
check() { paths=$((paths+1)); [ "$2" = "$3" ] || { echo "КРАСНО: $1: ждали «$2», вышло «$3»"; bad=$((bad+1)); }; }
R_OK='{"ok":true,"result":true}'
R_BAD='{"ok":false,"error_code":400,"description":"Bad Request: REACTION_INVALID"}'
OK='{"ok":true,"result":{"message_id":5}}'
T_BAD='{"ok":false,"error_code":403,"description":"Forbidden: bot was blocked"}'

# 1. БОЛЬНОЙ: реакция принята — отметка на сообщении, текста «принял» нет.
check "реакция принята — одна реакция, без текста" "1 0 ok reaction" "$(run 2 none 0 "$R_OK" "$OK")"
check "реакция: чат, сообщение и эмодзи из конфига" true "$(reaction_ok)"
# 2. API отверг реакцию — сразу запасной текст, реакция не повторяется.
check "реакция отвергнута — запасной текст" "1 1 ok text" "$(run 2 none 0 "$R_BAD" "$OK")"
check "запасной текст — прежний «принял: …»" '"принял: текст"' "$(field sendMessage .text)"
# 3. Сеть упала на реакции дважды — повтор реакции, текста нет.
check "сеть упала на реакции дважды — третья ушла" "3 0 ok reaction" \
    "$(run 2 setMessageReaction 2 "$R_OK" "$OK")"
check "сеть упала на реакции раз — вторая ушла" "2 0 ok reaction" \
    "$(run 2 setMessageReaction 1 "$R_OK" "$OK")"
# 4. Нет id входящего — ставить реакцию не на что.
check "нет message_id — сразу текст" "0 1 ok text" "$(run "" none 0 "$R_OK" "$OK")"
# 5. Оба пути отвергнуты — error с причиной от API.
check "оба пути отвергнуты — error" "1 1 error" "$(run 2 none 0 "$R_BAD" "$T_BAD" | cut -d' ' -f1-3)"
e=$(error_of)
check "причина отказа — description ответа API" да \
    "$(case "$e" in "Bad Request: REACTION_INVALID"|"Forbidden: bot was blocked") echo да ;; *) echo "нет: $e" ;; esac)"
# 6. Сеть мертва на реакции — три попытки реакции, текст ОДНОЙ попыткой и error:
# ещё три текстом растянули бы квитанцию до 72 с (curl --max-time 10 ×6 + паузы).
check "сеть мертва на реакции — три реакции, один текст, error" "3 1 error" \
    "$(run 2 any 99 "$R_OK" "$OK" | cut -d' ' -f1-3)"
check "сеть мертва на реакции, текст ушёл с первой — ok text" "3 1 ok text" \
    "$(run 2 setMessageReaction 99 "$R_OK" "$OK")"
# 6. Прежние пути текста (нет message_id): повтор при сети, нет повтора при ответе API.
check "сеть упала раз, потом ушло" "2 ok, без-реакции" "$(run_text 1 "$OK")"
check "сеть упала дважды, третья ушла" "3 ok, без-реакции" "$(run_text 2 "$OK")"
check "сеть мертва — три попытки и error" "3 error, без-реакции" "$(run_text 9 "")"
check "ответ API с ошибкой не повторяется" "1 error, без-реакции" "$(run_text 0 '{"ok":false,"description":"x"}')"
check "здоровая отправка — один вызов" "1 ok, без-реакции" "$(run_text 0 "$OK")"
# 7. Лимит: «принял» от стоящей смены читается как «сейчас отвечу» (находка копии сети). Метку
# ставит и читает настоящий limit_mark.py на каталоге стенда.
MARK_PY="$(dirname "$(readlink -f "$0")")/limit_mark.py"
L="$T/limit"; mkdir -p "$L/projects"; echo 'OWNER_TZ="UTC"' > "$L/harness.conf"
limit_env() { env LOG_DIR="$L" HARNESS_CONF="$L/harness.conf" HARNESS_INSTALL_CONF="$L/harness.conf" \
    CLAUDE_PROJECTS_DIR="$L/projects" "$@"; }
mark() { rm -f "$L/лимит-подписки.состояние"; [ "$1" = нет ] || limit_env python3 "$MARK_PY" --поставить "$@" >/dev/null; }
CHANNEL=1   # TG_CHAT_ID стенда; у группы начинается с «-»
receipt() { # слово владельца в канале CHANNEL → «<реакций> <текстов> <исход квитанции>»
    after_receipt owner_receipt_async "$CHANNEL" ts 2 "принял: текст"; receipt_counts
}
speaker_receipt() { # слово собеседника 777 в группе — настоящей дверью собеседника
    after_receipt sobesednik_v_ochered "$CHANNEL" 777 Партнёр; receipt_counts
}
receipt_counts() {
    echo "$(grep -cx setMessageReaction "$T/methods") $(grep -cx sendMessage "$T/methods") $(head -1 "$T/ev")"
}
after_receipt() { # $@ = вызов; ответ API на текст — REPLY
    rm -f "$T/n" "$T/ev" "$T/methods" "$T"/args.*
    ( export PATH="$T/bin:$PATH" STATE="$T" FAIL_METHOD=none FAIL_N=0 REPLY_REACTION="$R_OK" REPLY_TEXT="$REPLY" \
        KVITANCIYA_PAUZA_S=0 HARNESS_CONF="$L/harness.conf" HARNESS_INSTALL_CONF="$L/harness.conf" \
        CLAUDE_PROJECTS_DIR="$L/projects" LOG_DIR="$L"
      API=x DISPATCH_LOG="$T/say" SAY_LOG="$T/say" TG_CHAT_ID="$CHANNEL" TG_OWNER_ID="${OWNER:-}" HERE="$(dirname "$MARK_PY")"
      INBOX="$T" MSG_ID=2 MSG='{"text":"слово"}' TEXT=слово WORDS=слово
      . "$T/fn.sh"; "$@"; wait ) > "$T/out" 2> "$T/err"
}
REPLY="$OK"
RESET=$(( $(date +%s) + 7200 ))
HOUR=$(TZ=UTC date -d "@$RESET" +%H:%M)
mark нет
check "лимита нет — только отметка, текста нет" "1 0 ok" "$(receipt)"
mark nemota
check "смена молчит без признака лимита — про лимит ни слова" "1 0 ok" "$(receipt)"
mark limit --сброс "$RESET"
CHANNEL=-100
check "БОЛЬНОЙ: лимит, слово собеседника в группе — про подписку ни слова" "1 0 ok" "$(OWNER=1 speaker_receipt)"
check "лимит, группа без TG_OWNER_ID — весть слать некому" "1 0 ok" "$(receipt)"
check "лимит, слово владельца в группе — весть уходит" "1 1 ok" "$(OWNER=42 receipt)"
check "БОЛЬНОЙ: лимит, слово владельца в группе — весть в личный чат, не в группу" '"42"' "$(field sendMessage .chat_id)"
rm -f "$L/limit-reply.told"
CHANNEL=1
check "лимит, Telegram весть не принял — квитанция цела" "1 1 ok" "$(REPLY="$T_BAD" receipt)"
check "БОЛЬНОЙ: лимит — следом за отметкой весть" "1 1 ok" "$(receipt)"
check "БОЛЬНОЙ: в вести час обновления и что сообщение дошло" true \
    "$(field sendMessage "(.text | contains(\"$HOUR\") and contains(\"дошло\")) and (.chat_id|tostring) == \"1\"")"
check "второе сообщение того же эпизода — без новой вести" "1 0 ok" "$(receipt)"
mark limit --сброс $((RESET + 3600))
check "срок сменился — весть снова" "1 1 ok" "$(receipt)"
touch -d '7 hours ago' "$L/limit-reply.told"
check "эпизод длиннее 6 часов — напоминание" "1 1 ok" "$(receipt)"
PAST=$(( $(date +%s) - 7200 ))
mark limit --сброс "$PAST"
check "сброс уже прошёл, смена не ответила — весть уходит" "1 1 ok" "$(receipt)"
check "БОЛЬНОЙ: прошедший сброс не обещан, назван прошедшим" true \
    "$(field sendMessage "(.text | contains(\"обновился в $(TZ=UTC date -d "@$PAST" +%H:%M)\") and (contains(\"обновится\") | not))")"
[ "$bad" = 0 ] && { echo "ПРОБА ЗЕЛЁНАЯ: $paths путей"; exit 0; }
echo "ПРОБА КРАСНАЯ: $bad из $paths"; exit 1
