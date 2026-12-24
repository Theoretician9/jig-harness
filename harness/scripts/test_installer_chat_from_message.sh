#!/usr/bin/env bash
# Проба П1: установщик берёт чат и владельца из ОДНОГО сообщения боту.
#
# Откуда взята. Установка sample-27 22.11: `узнать_chat_id` брал chat.id последнего
# сообщения любого вида — личное «привет» во время ожидания перебивало группу, а
# from.id не брался вовсе, и диспетчер отвечал группе «Не знаю твой id»
# (спека «Установка одной ссылкой без рук», срез С1).
#
# Контракт, который судится:
#   • `узнать_chat_id <токен>` печатает в stdout ОДНУ строку из трёх полей через
#     пробел или таб: chat.id, chat.type, from.id — все три из одного сообщения;
#   • берётся новейшее сообщение из group/supergroup, нет таких — новейшее личное;
#     учитываются message и edited_message;
#   • ожидание — INSTALL_CHAT_WAIT_SEC; на время ожидания статус
#     «ЖДУ СООБЩЕНИЯ БОТУ»; не дождались без tty — код 3 и статус
#     «НУЖЕН ОТВЕТ …». Статус пишет функция `статус` (спека С2): проба подменяет
#     её записью в журнал стенда, `скажи` — молчанием в stderr.
#
# Стенд свой: копия установщика во временном каталоге, свой Bot API на 127.0.0.1
# (TG_API_BASE), свободный порт. Функция достаётся РАЗБОРОМ копии; пустое
# извлечение — провал.
#
# Двери. USTANOVIT_UNDER_TEST — установщик, который судит проба (умолчание —
# пакетный). ONELINK_PATCH_DIR — каталог патчей среза (умолчание — каталог задачи);
# к копии прикладывается патч 01, если признака «уже в пакете» (`паспорт_установки()`)
# в копии нет. Пустое значение — судить копию без патча (до кода проба красная).
#
# Зелёной останется на `my_chat_member` и `channel_post`: такие виды осознанно не
# берутся (спека §5).
set -u
export LC_ALL=C.UTF-8
root=$(cd "$(dirname "$0")/.." && pwd)
here=$root
# Проба лежит и в пакете (harness/scripts), и в проекте (scripts/): в проекте рядом
# установщика нет, путь к пакету берётся у конфига.
[ -f "$here/../USTANOVIT.sh" ] || here="$(python3 -c "import sys; sys.path.insert(0, '$root/scripts/lib'); import config; print(config.katalog_paketa() / 'harness')" 2>/dev/null || true)"
src=${USTANOVIT_UNDER_TEST:-$here/../USTANOVIT.sh}
[ -f "$src" ] || { echo "SKIP: установщик $src не найден"; exit 77; }
# Умолчание — каталог задачи, где лежит патч 01: имя карточки в коде не держится,
# патч ищется по имени файла.
if [ "${ONELINK_PATCH_DIR+set}" = set ]; then patch_dir=$ONELINK_PATCH_DIR
else patch_dir=$(dirname "$(ls "$root"/.tasks/*/USTANOVIT-onelink-01-*.patch 2>/dev/null | head -1)" 2>/dev/null)
     [ "$patch_dir" = . ] && patch_dir="$root/.tasks"; fi

fail=0
ok() { echo "ok:   $1"; }
bad() { echo "FAIL: $1"; fail=1; }

tmp=$(mktemp -d "${TMPDIR:-/tmp}/harness-run-XXXXXX")
api_pid=""
trap '[ -n "$api_pid" ] && kill "$api_pid" 2>/dev/null; rm -rf "$tmp"' EXIT
inst=$tmp/USTANOVIT.sh
cp "$src" "$inst"

# Патч 01 среза С1: признак «уже в пакете» — функция паспорт_установки.
if grep -q '^паспорт_установки() {' "$inst"; then
  ok "патч 01 уже в установщике — не прикладывается"
elif [ -z "$patch_dir" ]; then
  echo "info: патчи не прикладываются (ONELINK_PATCH_DIR пуст)"
else
  p01=$(ls "$patch_dir"/USTANOVIT-onelink-01-*.patch 2>/dev/null | head -1)
  if [ -z "$p01" ]; then
    echo "info: патча 01 в $patch_dir нет — судится копия без патча"
  elif patch -s -p1 -d "$tmp" -i "$p01" >"$tmp/patch.out" 2>&1; then
    ok "патч $(basename "$p01") приложен к копии"
  else
    bad "патч $p01 не лёг на копию: $(head -c 300 "$tmp/patch.out")"
  fi
fi

extract() { awk -v f="$1" 'index($0, f "() {")==1 {on=1} on {print} on && /^}$/ {exit}' "$inst"; }
body=$(extract узнать_chat_id)
[ -n "$body" ] || { echo "FAIL: функция узнать_chat_id в копии не найдена"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }
printf '%s\n' "$body" > "$tmp/fn.sh"

# Bot API стенда: getUpdates отдаёт содержимое updates.json текущего случая
# (с учётом offset, если функция его шлёт).
cat > "$tmp/api.py" <<'PYEOF'
import json, os, sys, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

port, updates, ready = int(sys.argv[1]), sys.argv[2], sys.argv[3]


def flag(name):  # случай включает поведение непустым файлом
    path = f"{updates}.{name}"
    return os.path.exists(path) and os.path.getsize(path) > 0


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        query = urllib.parse.urlparse(self.path).query
        length = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(query)
        form.update(urllib.parse.parse_qs(self.rfile.read(length).decode()))
        if "/getMyCommands" in self.path:
            self.reply({"ok": True, "result": [{"command": "x"}] if flag("menu") else []})
            return
        if "/getUpdates" in self.path:
            if flag("409"):
                self.reply({"ok": False, "error_code": 409, "description": "Conflict"})
                return
            with open(updates, encoding="utf-8") as fh:
                rows = json.load(fh)
            offset = int((form.get("offset") or ["0"])[0])
            # Правило Bot API: offset забывает всё, что раньше него; отрицательный — всё, кроме |offset| последних.
            rows = [u for u in rows if u["update_id"] >= offset] if offset >= 0 else rows[offset:]
            with open(updates, "w", encoding="utf-8") as fh:
                json.dump(rows, fh)
            self.reply({"ok": True, "result": rows})
            return
        self.reply({"ok": True, "result": True})

    do_GET = do_POST

    def log_message(self, *_):
        pass


server = HTTPServer(("127.0.0.1", port), Handler)
open(ready, "w").close()
server.serve_forever()
PYEOF
echo '[]' > "$tmp/updates.json"
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
python3 "$tmp/api.py" "$port" "$tmp/updates.json" "$tmp/api.ready" > "$tmp/api.out" 2>&1 &
api_pid=$!
for _ in $(seq 40); do [ -e "$tmp/api.ready" ] && break; sleep 0.25; done
[ -e "$tmp/api.ready" ] || { echo "FAIL: Bot API стенда не поднялся на порту $port: $(cat "$tmp/api.out")"; echo "ЕСТЬ КРАСНЫЕ"; exit 1; }

# Сообщение для getUpdates: $1 update_id, $2 вид (message|edited_message),
# $3 chat.id, $4 chat.type, $5 from.id.
upd() {
  printf '{"update_id":%s,"%s":{"message_id":%s,"date":0,"chat":{"id":%s,"type":"%s"},"from":{"id":%s,"is_bot":false},"text":"привет"}}' \
    "$1" "$2" "$1" "$3" "$4" "$5"
}
set_updates() { local IFS=,; printf '[%s]\n' "$*" > "$tmp/updates.json"; }

# Вызов функции из копии: stdin не tty, свой статус-журнал, предел времени.
# Пишет rc в $tmp/rc, stdout функции — в вывод.
run() { # $1 = INSTALL_CHAT_WAIT_SEC, $2 = предел в секундах
  : > "$tmp/status.log"
  ROOT_LOG_DIR="$tmp" TG_API_BASE="http://127.0.0.1:$port" INSTALL_CHAT_WAIT_SEC="$1" STATUS_LOG="$tmp/status.log" \
    timeout "$2" bash -c '
      скажи()  { printf "%s\n" "$*"; }
      статус() { printf "%s\n" "$*" >> "$STATUS_LOG"; }
      source "$1"
      узнать_chat_id "000:СТЕНДОВЫЙ"' _ "$tmp/fn.sh" < /dev/null 2>"$tmp/err"
  echo $? > "$tmp/rc"
}

# Случай: $1 имя, $2 ожидаемые три поля; сообщения — заранее в updates.json.
expect() {
  local name=$1 want=$2 out rc got
  out=$(run 30 40); rc=$(cat "$tmp/rc")
  got=$(printf '%s\n' "$out" | sed '/^[[:space:]]*$/d' | awk '{$1=$1; print}')
  if [ "$rc" = 0 ] && [ "$got" = "$want" ]; then ok "$name → «$got»"
  else bad "$name: ждали «$want» и код 0, получили «$(printf '%s' "$got" | tr '\n' '|')» код $rc"; fi
}

set_updates "$(upd 1 message 111 private 111)"
expect "только личка" "111 private 111"

set_updates "$(upd 1 message -222 group 333)"
expect "только группа" "-222 group 333"

set_updates "$(upd 1 message -100222 supergroup 333)" "$(upd 2 message 444 private 444)"
expect "личка после группы → группа" "-100222 supergroup 333"

# Две группы вокруг лички: берётся НОВЕЙШАЯ группа, from.id — из неё же.
set_updates "$(upd 1 message -100111 supergroup 555)" "$(upd 2 message 444 private 444)" "$(upd 3 message -100222 supergroup 333)"
expect "группа после лички → группа (новейшая)" "-100222 supergroup 333"
[ "$(cat "$tmp/сообщение-chat-id" 2>/dev/null)" = 3 ] && ok "номер сообщения, давшего чат, записан" \
  || bad "номер сообщения, давшего чат: ждали 3, вышло «$(cat "$tmp/сообщение-chat-id" 2>/dev/null)»"

set_updates "$(upd 1 edited_message -100222 supergroup 333)" "$(upd 2 message 444 private 444)"
expect "edited_message из группы → группа" "-100222 supergroup 333"

# Пока патча 01 в пакете нет, ставит функция самого установщика: судится и она.
if ! grep -q '^паспорт_установки() {' "$src"; then
  patched=$(cat "$tmp/fn.sh")
  awk 'index($0, "узнать_chat_id() {")==1 {on=1} on {print} on && /^}$/ {exit}' "$src" > "$tmp/fn.sh"
  set_updates "$(upd 5 message 111 private 111)" "$(upd 6 message 111 private 111)"
  got=$(run 30 40); marked=$(cat "$tmp/сообщение-chat-id" 2>/dev/null)
  [ "$got $marked" = "111 6" ] && ok "без патча 01: chat_id прежним видом, номер сообщения записан" \
    || bad "без патча 01: ждали chat_id 111 и сообщение 6, вышло «$got» и «$marked»"
  printf '%s\n' "$patched" > "$tmp/fn.sh"
fi

# Пусто: без tty — код 3, статус «НУЖЕН ОТВЕТ», ожидание по INSTALL_CHAT_WAIT_SEC.
set_updates
t0=$(date +%s)
out=$(run 2 20); rc=$(cat "$tmp/rc"); took=$(( $(date +%s) - t0 ))
if [ "$rc" = 3 ]; then ok "пусто: код 3 за ${took} с"
else bad "пусто при INSTALL_CHAT_WAIT_SEC=2: ждали код 3, получили $rc за ${took} с (124 — предел 20 с вышел)"; fi
if [ -z "$(printf '%s' "$out" | tr -d '[:space:]')" ]; then ok "пусто: stdout пуст"
else bad "пусто: в stdout «$(printf '%s' "$out" | head -c 200)»"; fi
if grep -q '^ЖДУ СООБЩЕНИЯ БОТУ' "$tmp/status.log"; then ok "статус на ожидании — ЖДУ СООБЩЕНИЯ БОТУ"
else bad "статуса «ЖДУ СООБЩЕНИЯ БОТУ» не было: «$(tr '\n' '|' < "$tmp/status.log")»"; fi
last_status=$(tail -1 "$tmp/status.log")
if [[ "$last_status" == "НУЖЕН ОТВЕТ"* ]]; then ok "последний статус — $(tail -1 "$tmp/status.log")"
else bad "последний статус не «НУЖЕН ОТВЕТ …»: «$(tail -1 "$tmp/status.log")»"; fi

# ── старые сообщения боту ──
# Диспетчер стартует посреди установки и пересылал агенту /start, отправленный до неё (копия CRM Эрист
# 21.12). Обратная поломка дороже: слово владельца, присланное во время установки, теряться не смеет.
for f in диспетчер_жил отметить_начало спросить_бота забыть_старые_сообщения; do extract "$f"; done > "$tmp/forget.sh"
mkdir -p "$tmp/bin"
real_curl=$(command -v curl)
printf '#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s"\nexec "%s" "$@"\n' "$tmp/curl.argv" "$real_curl" > "$tmp/bin/curl"
chmod +x "$tmp/bin/curl"
token="000:STAND-TOKEN"  # не-секрет: выдуманный токен стенда, его утечку проба и ищет
NOW=$(date +%s)
msg() { printf '{"update_id":%s,"message":{"message_id":%s,"date":%s,"chat":{"id":111,"type":"private"},"text":"%s"}}' "$1" "$1" "$2" "${3:-слово}"; }
old() { msg "$1" $((NOW - 500)) /start; }
fresh() { msg "$1" $((NOW + 500)) "сделай отчёт"; }
new_stand() { # свой каталог на случай; начало установки — сейчас, с доводом — ещё не записано
  s=$(mktemp -d "$tmp/case-XXXX"); mkdir -p "$s/log" "$s/root" "$s/steps" "$s/etc"
  [ -n "${1:-}" ] || echo "$NOW" > "$s/root/начало-установки"
  api="http://127.0.0.1:$port"; active=0
}
call() { # функции установщика по очереди; вывод — в $s/out, общий — в all.out
  PATH="$tmp/bin:$PATH" TG_API_BASE="$api" LOG_DIR="$s/log" ROOT_LOG_DIR="$s/root" STAMP_DIR="$s/steps" \
    HARNESS_ROOT="$s/etc" ACTIVE="$active" TOKEN="$token" timeout 60 bash -c '
    set -Eeuo pipefail; DRY=0
    скажи() { printf "%s\n" "$*"; }
    read_saved_token() { echo "$TOKEN"; }
    systemctl() { [ "$ACTIVE" = 1 ]; }
    source "$1"; shift
    for f in "$@"; do "$f"; done' _ "$tmp/forget.sh" "$@" > "$s/out" 2>&1
  echo $? > "$s/rc"; cat "$s/out" >> "$tmp/all.out"
}
left() { python3 -c 'import json,sys; print(*[u["update_id"] for u in json.load(open(sys.argv[1]))])' "$tmp/updates.json"; }
# $1 имя, $2 что обязано остаться диспетчеру, $3 что обязан сказать вывод (пусто — молчание)
forgets() {
  call забыть_старые_сообщения
  local got said; got=$(left); said=$(cat "$s/out")
  if [ "$(cat "$s/rc")" = 0 ] && [ "$got" = "$2" ] && { [ -z "$3" ] && [ -z "$said" ] || { [ -n "$3" ] && [[ "$said" == *"$3"* ]]; }; }; then ok "$1"
  else bad "$1: диспетчеру «$got» вместо «$2», код $(cat "$s/rc"), вывод «$said»"; fi
}
new_stand; set_updates "$(old 7)" "$(old 8)"
forgets "старые сообщения отмечены, сказано после дела" "" "отмечены прочитанными: 2"
new_stand; set_updates "$(old 7)" "$(fresh 8)"
forgets "присланное посреди установки остаётся" "8" "отмечены прочитанными: 1"
new_stand; set_updates "$(old 7)" "$(fresh 8)" "$(fresh 9)"; echo 8 > "$s/root/сообщение-chat-id"
forgets "давшее chat_id отмечено, следующее остаётся" "9" "отмечены прочитанными: 2"
new_stand; set_updates "$(fresh 8)" "$(fresh 9)"; echo 9 > "$s/root/сообщение-chat-id"
forgets "перед давшим chat_id стоит слово владельца — не тронуто ничего" "8 9" ""
new_stand; set_updates '{"update_id":7,"callback_query":{"id":"1"}}' "$(old 8)"
forgets "событие без даты — сомнение, не тронуто" "7 8" ""
new_stand; set_updates "{\"update_id\":7,\"edited_message\":{\"message_id\":1,\"date\":$((NOW - 500)),\"edit_date\":$((NOW + 500)),\"text\":\"правка\"}}"
forgets "старое, исправленное во время установки, остаётся" "7" ""
new_stand; set_updates "$(old 7)"; echo нет > "$s/root/начало-установки"
forgets "начало установки неизвестно — молча ничего" "7" ""
new_stand; echo старт > "$s/log/tg-dispatcher.log"
forgets "диспетчер уже стартовал — молча ничего" "7" ""
new_stand; active=1
forgets "диспетчер работает — молча ничего" "7" ""
new_stand; echo 1 > "$tmp/updates.json.menu"
forgets "у бота меню прежней копии — молча ничего" "7" ""
: > "$tmp/updates.json.menu"
new_stand; echo 1 > "$tmp/updates.json.409"
forgets "409 — предупреждение, не «отмечены»" "7" "ВНИМАНИЕ: бот не ответил"
grep -q 'отмечены прочитанными' "$s/out" && bad "409, а сказано «отмечены прочитанными»"
: > "$tmp/updates.json.409"
new_stand; api="http://127.0.0.1:1"
forgets "сети нет — предупреждение, установка идёт дальше" "7" "ВНИМАНИЕ: бот не ответил"

# Начало пишется один раз: --resume его не двигает, а неизвестное не становится известным позже.
begin() { cat "$s/root/начало-установки" 2>/dev/null; }
new_stand без-начала
call отметить_начало; first=$(begin); sleep 2; : > "$s/steps/шаг_0.done"; call отметить_начало
[[ "$first" =~ ^[0-9]+$ ]] && [ "$(begin)" = "$first" ] && ok "начало записано раз и переживает --resume" \
  || bad "начало установки: «$first», после повтора «$(begin)»"
new_stand без-начала; api="http://127.0.0.1:1"
call отметить_начало; api="http://127.0.0.1:$port"; call отметить_начало
[ "$(begin)" = нет ] && ok "сети на старте не было — начало так и неизвестно" || bad "начало без сети: «$(begin)»"
for sign in steps/шаг_0.done etc/harness.conf log/tg_offset; do
  new_stand без-начала; : > "$s/$sign"; call отметить_начало
  [ "$(begin)" = нет ] && ok "не первая установка ($sign) — начало неизвестно" || bad "не первая установка ($sign): начало «$(begin)»"
done
grep -qF "$token" "$tmp/all.out" && bad "токен бота напечатан" || ok "токен бота не печатается"
[ -s "$tmp/curl.argv" ] && ! grep -qF "$token" "$tmp/curl.argv" && ok "токена нет в доводах curl" || bad "токен бота в доводах curl (или curl не звали)"

at() { awk -v from="$1" -v want="$2" 'index($0, from)==1 {on=1} on && $0 ~ want {print NR; exit}' "$inst"; }
a=$(at 'шаг_7() {' '^ *забыть_старые_сообщения$'); b=$(at 'шаг_7() {' 'enable --now harness-dispatcher"')
[ -n "$a" ] && [ "$a" -lt "$b" ] && ok "шаг 7 забывает старое до запуска диспетчера" || bad "шаг 7: забыть «$a», запуск диспетчера «$b»"
a=$(grep -n '^отметить_начало$' "$inst" | cut -d: -f1); b=$(grep -n '^опрос$' "$inst" | cut -d: -f1)
[ -n "$a" ] && [ "$a" -lt "$b" ] && ok "начало отмечается до опроса" || bad "начало: строка «$a», опрос «$b»"

[ "$fail" = 0 ] && echo "ВСЁ ЗЕЛЁНОЕ" || echo "ЕСТЬ КРАСНЫЕ"
exit "$fail"
