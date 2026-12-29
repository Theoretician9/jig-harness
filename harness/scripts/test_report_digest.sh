#!/usr/bin/env bash
# Проба разборщика отчётов (scripts/report-digest.py) на стенде: журнал под капотом →
# карточки косяков, digest.json, пересылка беды, найденной под капотом, замер «было/стало».
#
# Зачем: служебное ушло под капот (фазы 1–2), и теперь журнал под капотом читает только
# разборщик. Если он молча пропустит карточку, повтор или беду, размеченную служебным, —
# её не увидит никто. Спека задачи «служебное — под капот», §5, §7 п.4, §11 п.7, 8, 14.
#
# Стенд: свой каталог, свои LOG_DIR / PANEL_STATE_DIR / HEARTBEAT_DIR, стендовая карта,
# подставной писатель тревог (HARNESS_ALERT_TASK) и настоящая дверь tg_send.sh с
# подставным Bot API (TG_API_BASE). Живой канал, живая карта и живые журналы не трогаются.
# Разборщик и библиотека берутся из "$HERE": при подмене «из-копии» проба судит копию.
#
# Двери для мутаций: HARNESS_CHANNEL_KINDS (копия таблицы видов) — та же, что у двери.
set -uo pipefail
export LC_ALL=C.UTF-8 PYTHONDONTWRITEBYTECODE=1
unset TMUX TMUX_PANE

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KOREN="$(cd "$HERE/.." && pwd)"
source "$HERE/lib/selftest_cases.sh"

DIGEST="$HERE/report-digest.py"
KINDS_LIB="$HERE/lib/channel_kinds.py"
LIVE_LOG=/var/log/harness
LIVE_HOOD_LOG="$LIVE_LOG/under-hood.jsonl"
LIVE_OUT_LOG="$LIVE_LOG/tg_out.jsonl"

STAND=$(mktemp -d)
API_PID=""
cleanup() {
    [ -n "$API_PID" ] && kill "$API_PID" 2>/dev/null
    rm -rf "$STAND"
}
trap cleanup EXIT

STAND_PROJECT="$STAND/proekt"
mkdir -p "$STAND_PROJECT"
ln -s "$HERE" "$STAND_PROJECT/scripts"
ln -s "$KOREN/harness" "$STAND_PROJECT/harness"
TODAY=$(date +%F)
cat > "$STAND_PROJECT/dev-map.yaml" <<YAML
version: 1
lines:
  - id: harness
    name: "Стенд"
    tasks:
      - {id: hr.stand-done, status: test, title: "Стенд: сданная карточка", when: {done: "$TODAY", tested: "$TODAY"}}
      - {id: hr.stand-wip, status: wip, title: "Стенд: карточка в работе"}
      - {id: hr.stand-plan, status: plan, title: "Стенд: карточка в плане"}
YAML

{
    printf 'TG_CHAT_ID="100500"\n'                       # не-секрет: выдуманный чат стенда
    printf 'TG_TOKEN_FILE="%s"\n' "$STAND/klyuch"        # не-секрет: путь, а не значение
    printf 'PROJECT_DIR="%s"\n' "$STAND_PROJECT"
    printf 'SECRETS_DIR="%s"\n' "$STAND"
    printf 'TMUX_SESSION="proba-razborshchika"\n'
    printf 'AGENT_START_CMD="true"\n'
} > "$STAND/install.conf"
python3 -c "import secrets,io,sys; io.open(sys.argv[1],'w').write('11'+secrets.token_hex(16)+'\n')" "$STAND/klyuch"

# ── подставной Bot API: строка «<метод>\t<text>» на запрос ──────────────────
cat > "$STAND/api.py" <<'PYEOF'
import json, sys, urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
port_file, ready, log = sys.argv[1], sys.argv[2], sys.argv[3]
class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
        fields = {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}
        method = self.path.rsplit("/", 1)[-1].split("?", 1)[0]
        said = fields.get("caption") or fields.get("text") or ""
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{method}\t{' '.join(said.splitlines())}\n")
        raw = json.dumps({"ok": True, "result": {"message_id": 7}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    do_GET = do_POST
    def log_message(self, *_):
        pass
server = HTTPServer(("127.0.0.1", 0), Handler)
open(port_file, "w").write(str(server.server_address[1]))
open(ready, "w").close()
server.serve_forever()
PYEOF
API_LOG="$STAND/api.log"
: > "$API_LOG"
python3 "$STAND/api.py" "$STAND/api.port" "$STAND/api.ready" "$API_LOG" > "$STAND/api.out" 2>&1 &
API_PID=$!
for _ in $(seq 1 40); do [ -e "$STAND/api.ready" ] && break; sleep 0.25; done
[ -e "$STAND/api.ready" ] || { echo "ПРОБА: Bot API стенда не поднялся"; cat "$STAND/api.out"; exit 1; }
API_BASE="http://127.0.0.1:$(cat "$STAND/api.port")"

# ── подставной писатель тревог ──────────────────────────────────────────────
# Повтор ключа — «повтор», не новая карточка (как alert-task.py, стр. 19). Каждый зов —
# строка «<режим>\t<ключ>\t<исход>» в calls.log; STUB_ALERT_RC≠0 — отказ (карта нечитаема).
cat > "$STAND/alert-stub.py" <<'PYEOF'
#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
state = Path(os.environ["STUB_ALERT_DIR"])
state.mkdir(parents=True, exist_ok=True)
keys_file, calls = state / "keys.json", state / "calls.log"
keys = json.loads(keys_file.read_text()) if keys_file.exists() else {}
argv = sys.argv[1:]
def log(mode, key, outcome):
    with calls.open("a", encoding="utf-8") as fh:
        fh.write(f"{mode}\t{key}\t{outcome}\n")
if "--open" in argv:
    log("open", "", "ok")
    for key, item in sorted(keys.items()):
        print(f"{key}\tSTAND-{item['n']}\tповторов {item['repeats']}\tс {item['ts']}")
    sys.exit(0)
if "--key" not in argv:
    log("other", " ".join(argv), "ok")
    sys.exit(0)
key = argv[argv.index("--key") + 1]
rc = int(os.environ.get("STUB_ALERT_RC") or 0)
if rc:
    log("key", key, "отказ")
    sys.exit(rc)
if key in keys:
    keys[key]["repeats"] += 1
    log("key", key, "повтор")
else:
    keys[key] = {"n": len(keys) + 1, "repeats": 0, "ts": "2026-01-01T00:00:00+05:00"}
    log("key", key, "заведена")
keys_file.write_text(json.dumps(keys))
print(f"{'повтор' if keys[key]['repeats'] else 'заведена'} STAND-{keys[key]['n']}")
PYEOF
chmod +x "$STAND/alert-stub.py"

# ── сцена: свои журналы, состояние панели, метки и писатель на каждый раздел ─
SCENE=""
scene() {  # $1 = имя сцены; $2 = порог повтора (по умолчанию 5)
    SCENE="$STAND/$1"
    LOG="$SCENE/log"; PANEL="$SCENE/panel"; HB="$SCENE/heartbeat"; ALERTS="$SCENE/alerts"
    HOOD="$LOG/under-hood.jsonl"; OUT_LOG="$LOG/tg_out.jsonl"
    mkdir -p "$LOG" "$PANEL" "$HB" "$ALERTS"
    printf 'DIGEST_REPEAT_MAX=%s\n' "${2:-5}" > "$SCENE/harness.conf"
    : > "$API_LOG"
}

OUTPUT="$STAND/vyvod.txt"
# Разборщик — только со стендовыми путями. Печатает код выхода.
digest() {
    local rc=0
    env -u CLAUDE_CODE_SESSION_ID -u HARNESS_REPORT -u HARNESS_TG_FORCE -u PRODUCT_REPO \
        -u HARNESS_LOG_DIR -u HARNESS_SENDER -u STATE_DIR \
        TG_API_BASE="$API_BASE" HARNESS_HOME="$STAND" LOG_DIR="$LOG" PROJECT_DIR="$STAND_PROJECT" \
        PANEL_STATE_DIR="$PANEL" HEARTBEAT_DIR="$HB" \
        HARNESS_INSTALL_CONF="$STAND/install.conf" HARNESS_CONF="$SCENE/harness.conf" \
        HARNESS_DEVMAP="$STAND_PROJECT/dev-map.yaml" CLAUDE_PROJECTS_DIR="$STAND/net" \
        HARNESS_ALERT_TASK="$STAND/alert-stub.py" STUB_ALERT_DIR="$ALERTS" \
        STUB_ALERT_RC="${STUB_ALERT_RC:-}" ${KINDS_COPY_USE:+HARNESS_CHANNEL_KINDS=$KINDS_COPY_USE} \
        python3 "$DIGEST" "$@" > "$OUTPUT" 2>&1 || rc=$?
    printf '%s\n' "$rc"
}

# Строка журнала под капотом в форме events.emit (§4.3). Доводы: src вид текст
# [ключ задачи] [часов назад] [сколько раз].
STAMP="stend$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
hood_row() {
    python3 - "$HOOD" "$@" <<'PY'
import datetime as dt, json, sys
path, src, kind, text = sys.argv[1:5]
task = sys.argv[5] if len(sys.argv) > 5 else ""
hours = float(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] else 0.0
times = int(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] else 1
ts = (dt.datetime.now().astimezone() - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
data = {"kind": kind, "level": "", "from_session": False, "method": "hood", "text": text}
if task:
    data.update(task_key=task, task_rc="0")
with open(path, "a", encoding="utf-8") as fh:
    for _ in range(times):
        fh.write(json.dumps({"v": 1, "ts": ts, "src": src, "event": "hood.row", "outcome": "ok",
                             "data": data}, ensure_ascii=False) + "\n")
PY
}
# Строка журнала исходящих (как record_outgoing двери): вид [часов назад] [сколько раз].
out_row() {
    python3 - "$OUT_LOG" "$@" <<'PY'
import datetime as dt, json, sys
path, kind = sys.argv[1:3]
hours = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0
times = int(sys.argv[4]) if len(sys.argv) > 4 else 1
ts = (dt.datetime.now().astimezone() - dt.timedelta(hours=hours)).isoformat(timespec="seconds")
with open(path, "a", encoding="utf-8") as fh:
    for _ in range(times):
        fh.write(json.dumps({"ts": ts, "level": "", "kind": kind, "from_session": False,
                             "method": "text", "text": "строка стенда"}, ensure_ascii=False) + "\n")
PY
}

# Нет журнала зовов — писателя не звали ни разу: это ноль, а не пустая строка.
cards_born() { [ -f "$ALERTS/calls.log" ] || { echo 0; return; }; grep -c "	заведена$" "$ALERTS/calls.log"; }
key_calls() { [ -f "$ALERTS/calls.log" ] || { echo 0; return; }; grep -c "^key	$1	" "$ALERTS/calls.log"; }
has_card() { grep -q "^key	$1	заведена$" "$ALERTS/calls.log" 2>/dev/null && echo есть || echo нет; }
api_calls() { grep -c "^$1	" "$API_LOG" 2>/dev/null || true; }
dj() {  # $1 = jq-выражение над digest.json сцены
    [ -f "$PANEL/digest.json" ] || { echo "«digest.json нет»"; return; }
    jq -r "$1" "$PANEL/digest.json" 2>/dev/null || echo "«не JSON»"
}

LIVE_HOOD_BEFORE=$(grep -c -F -- "$STAMP" "$LIVE_HOOD_LOG" 2>/dev/null || true)
LIVE_OUT_BEFORE=$(grep -c -F -- "$STAMP" "$LIVE_OUT_LOG" 2>/dev/null || true)

echo "── §5.3 п.1: журнал под капотом пуст — digest.json с нулями, не авария ──"
scene pusto
RC=$(digest)
case_check "п.1: прогон на пустом журнале — код 0" "0" "$RC"
case_check "п.1: digest.json записан и это JSON с v == 1, окно_ч == 24" "1 24" "$(dj '"\(.v) \(.["окно_ч"])"')"
case_check "п.1: под капот — нули" "0 0" "$(dj '"\(.["канал"]["под_капот"]["служебное"]) \(.["канал"]["под_капот"]["отчёт"])"')"
case_check "п.1: hidden_alarm — нули" "0 0" "$(dj '"\(.["канал"].hidden_alarm["найдено"]) \(.["канал"].hidden_alarm["переслано"])"')"
case_check "п.1: прогон 0, ни одной карточки, ни одного запроса к Bot API" "0 0 0" "$RC $(cards_born) $(api_calls sendMessage)"

echo "── §5.2: формат digest.json ──"
# Порядок — как сортирует jq (по коду знака): латиница, затем кириллица.
case_check "формат: верхние ключи по §5.2 (+битых)" \
    "ts v аварии битых ждёт_владельца здоровье идёт канал окно_ч сделано" "$(dj 'keys | join(" ")')"
case_check "формат: ключи здоровья" "ворота диск_проц лимит мёртвых_демонов нагрузка токены_сутки_k" \
    "$(dj '.["здоровье"] | keys | join(" ")')"
case_check "формат: в_чат — виды чата по таблице" "авария вопрос объявление ответ сводка" "$(dj '.["канал"]["в_чат"] | keys | join(" ")')"
case_check "формат: ts — RFC 3339 с поясом" "да" \
    "$(dj '.ts' | grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}[+-][0-9]{2}:[0-9]{2}$' && echo да || echo нет)"
case_check "формат: сделано — сданная карточка стенда" "hr.stand-done" "$(dj '[.["сделано"][].id] | join(" ")')"
case_check "формат: идёт — карточка wip стенда" "hr.stand-wip" "$(dj '[.["идёт"][].id] | join(" ")')"
case_check "формат: суточный архив digest-$TODAY.json рядом с журналами" "да" \
    "$([ -s "$LOG/digest-$TODAY.json" ] && jq -e '.v == 1' "$LOG/digest-$TODAY.json" >/dev/null 2>&1 && echo да || echo нет)"
case_check "запуск: метка жизни report-digest поставлена" "да" "$([ -e "$HB/report-digest" ] && echo да || echo нет)"
case_check "запуск: журнал запусков report-digest с run.end" "да" \
    "$(grep -q '"run.end"' "$LOG/report-digest.jsonl" 2>/dev/null && echo да || echo нет)"

echo "── счёт канала: tg_out по видам, под капотом по видам, квитанции ──"
scene schet
out_row ответ 1 3; out_row авария 2 1; out_row ответ 30 5
hood_row harness/demons/stand_a.sh служебное "Уборка tmp прошла, освобождено 10 МБ $STAMP" "" 1 2
hood_row harness/demons/stand_b.sh отчёт "Суточный отчёт гигиены $STAMP"
printf '{"v":1,"ts":"%s","src":"scripts/tg-dispatcher.sh","event":"delivery.ack","outcome":"ok","data":{}}\n' \
    "$(date -Is)" "$(date -Is)" > "$LOG/доставка.jsonl"
digest >/dev/null
case_check "счёт: в_чат.ответ 3 (старше суток не в счёт), авария 1" "3 1" \
    "$(dj '"\(.["канал"]["в_чат"]["ответ"]) \(.["канал"]["в_чат"]["авария"])"')"
case_check "счёт: под_капот служебное 2, отчёт 1" "2 1" \
    "$(dj '"\(.["канал"]["под_капот"]["служебное"]) \(.["канал"]["под_капот"]["отчёт"])"')"
case_check "счёт: квитанций 2 (delivery.ack из доставка.jsonl)" "2" "$(dj '.["канал"]["квитанции"]')"

echo "── §11 п.7: ключ kind: card → писатель тревог; второй прогон — ноль новых ──"
scene kartochki
hood_row harness/demons/nightly-gates.sh служебное "Ночные ворота: три проверки не прошли $STAMP" nightly-gates:red
hood_row harness/demons/heartbeat-watch.sh служебное "Демон backup молчит $STAMP" heartbeat-watch:dead:backup
hood_row harness/demons/speed_mode.py служебное "Режим скорости сменился $STAMP" speed-mode:change
RC=$(digest)
case_check "п.7: первый прогон — код 0" "0" "$RC"
case_check "п.7: nightly-gates:red (card в owner-senders) — карточка заведена" "есть" "$(has_card nightly-gates:red)"
case_check "п.7: heartbeat-watch:dead:backup (префикс card «heartbeat-watch:dead:*») — заведена" "есть" \
    "$(has_card heartbeat-watch:dead:backup)"
case_check "п.7: speed-mode:change (у speed_mode.py только owner-only) — прогон 0, писатель не звался" "0 0" \
    "$RC $(key_calls speed-mode:change)"
case_check "п.7: новых карточек ровно 2" "2" "$(cards_born)"
case_check "п.7: второй прогон на том же журнале — код 0" "0" "$(digest)"
case_check "п.7: БОЛЬНОЙ СЛУЧАЙ: второй прогон — ноль новых карточек и ноль новых зовов" "2 1" \
    "$(cards_born) $(key_calls nightly-gates:red)"
case_check "п.7: смещение сохранено в PANEL_STATE_DIR/report-digest.offset" "да" \
    "$([ -s "$PANEL/report-digest.offset" ] && echo да || echo нет)"
case_check "аварии: открытые ключи писателя в digest.json" "heartbeat-watch:dead:backup nightly-gates:red" \
    "$(dj '[.["аварии"][] | select(.["открыта"] == true) | .["ключ"]] | sort | join(" ")')"

echo "── §11 п.8: повтор служебного от одного src ≥ DIGEST_REPEAT_MAX за сутки ──"
scene povtor 5
hood_row harness/demons/stand_demon.sh служебное "Ротация журнала прошла $STAMP" "" 0 6
hood_row harness/demons/quiet_demon.sh служебное "Тихая весть $STAMP" "" 0 4
hood_row harness/demons/old_demon.sh служебное "Старая весть $STAMP" "" 30 6
RC=$(digest)
case_check "п.8: шесть одинаковых от stand_demon.sh — карточка report-digest:repeat:stand-demon" "есть" \
    "$(has_card report-digest:repeat:stand-demon)"
case_check "п.8: четыре от quiet_demon.sh (< порога) — прогон 0, карточки нет" "0 0" "$RC $(key_calls report-digest:repeat:quiet-demon)"
case_check "п.8: шесть, но старше суток (old_demon.sh) — прогон 0, карточки нет" "0 0" "$RC $(key_calls report-digest:repeat:old-demon)"
case_check "п.8: второй прогон без новых строк — повтор не зовётся снова" "1" \
    "$(digest >/dev/null; key_calls report-digest:repeat:stand-demon)"
scene povtor-porog 10
hood_row harness/demons/stand_demon.sh служебное "Ротация журнала прошла $STAMP" "" 0 6
digest >/dev/null
case_check "п.8: порог из harness.conf (DIGEST_REPEAT_MAX=10) — шести мало, карточки нет" "0 да" \
    "$(key_calls report-digest:repeat:stand-demon) $([ -f "$PANEL/digest.json" ] && echo да || echo нет)"

sed -i '/^DIGEST_REPEAT_MAX=/d' "$SCENE/harness.conf"
cat > "$STAND/threshold.py" <<'PYEOF'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("report_digest", sys.argv[1])
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
module.config.sample_value = lambda key: "17" if key == "DIGEST_REPEAT_MAX" else ""
print(module.repeat_threshold())
PYEOF
case_check "п.8: ключа нет в harness.conf — порог из образца, своего числа в коде нет" 17 \
    "$(env -u DIGEST_REPEAT_MAX HARNESS_CONF="$SCENE/harness.conf" python3 "$STAND/threshold.py" "$KOREN/scripts/report-digest.py" 2>&1 | tail -n1)"

scene povtor-cifry 5
hood_row harness/demons/stand_num.sh служебное "Ротация журнала: удалено 12 файлов $STAMP" "" 0 3
hood_row harness/demons/stand_num.sh служебное "Ротация журнала: удалено 345 файлов $STAMP" "" 0 3
digest >/dev/null
case_check "п.8: тексты, различающиеся только числами, — одна весть: шесть за сутки — карточка report-digest:repeat:stand-num" "есть" \
    "$(has_card report-digest:repeat:stand-num)"

echo "── §11 п.14: строка с ключом card и признаком беды — только карточка, без пересылки владельцу ──"
scene karta-beda
hood_row harness/demons/nightly-gates.sh служебное "Ночные ворота красные, откат $STAMP" nightly-gates:red
RC=$(digest)
case_check "п.14: ключ card и «красн» в тексте — карточка по ключу заведена, прогон 0" "0 есть" "$RC $(has_card nightly-gates:red)"
case_check "п.14: ...владельцу не переслано (ноль sendMessage) и hidden-alarm не заведён" "0 0" \
    "$(api_calls sendMessage) $(key_calls report-digest:hidden-alarm:nightly-gates)"

echo "── §11 п.14: беда под капотом → дверь --вид авария «найдено под капотом» + карточка ──"
scene beda
hood_row harness/demons/stand_alarm.sh служебное "Демон копий упал, копии за ночь нет $STAMP"
hood_row harness/demons/stand_calm.sh служебное "Копия за ночь на месте $STAMP"
RC=$(digest)
case_check "п.14: прогон — код 0" "0" "$RC"
case_check "п.14: один sendMessage в Bot API стенда" "1" "$(api_calls sendMessage)"
case_check "п.14: текст несёт «найдено под капотом» и исходный текст" "да" \
    "$(grep '^sendMessage	' "$API_LOG" | grep -F 'найдено под капотом' | grep -qF "Демон копий упал" && echo да || echo нет)"
case_check "п.14: строка tg_out двери — kind == авария" "авария" \
    "$(tail -n 1 "$OUT_LOG" 2>/dev/null | jq -r '.kind' 2>/dev/null || echo «нет строки»)"
case_check "п.14: карточка report-digest:hidden-alarm:stand-alarm" "есть" "$(has_card report-digest:hidden-alarm:stand-alarm)"
case_check "п.14: спокойная весть — прогон 0, карточки нет" "0 0" "$RC $(key_calls report-digest:hidden-alarm:stand-calm)"
case_check "п.14: digest.json hidden_alarm найдено 1, переслано 1" "1 1" \
    "$(dj '"\(.["канал"].hidden_alarm["найдено"]) \(.["канал"].hidden_alarm["переслано"])"')"
: > "$API_LOG"
case_check "п.14: второй прогон — ноль новых пересылок" "0 0" "$(digest) $(api_calls sendMessage)"

echo "── суд беды по смыслу строки: слово беды при нуле или отрицании — не беда, рядом с бедой — беда ──"
# Спокойные строки — дословно из зовов служебного и отчётов (sentinel, session-warden,
# heartbeat-watch, check-builder); второй ряд — та же строка с настоящей бедой рядом.
scene smysl
calm_n=0
while IFS= read -r text; do
    calm_n=$((calm_n + 1))
    hood_row "harness/demons/stand_calm$calm_n.sh" служебное "$text $STAMP"
done <<'CALM'
Сервер загрузился: пунктов 12, красных 0
Смену сессии отменил: идут помощники. Контекст цел, работа не потеряна. Сессия сменится сама.
Утренняя сводка харнеса: живых 40, МЁРТВЫХ нет, ещё не прогонялись 2
Данные целы, это ошибка в одной карточке — чиню сам, откат не нужен.
CALM
RC=$(digest)
case_check "смысл: четыре спокойные вести — код 0, ноль пересылок, ноль карточек" "4 0 0 0" \
    "$calm_n $RC $(api_calls sendMessage) $(cards_born)"
scene smysl-beda
alarm_n=0
while IFS= read -r text; do
    alarm_n=$((alarm_n + 1))
    hood_row "harness/demons/stand_real$alarm_n.sh" служебное "$text $STAMP"
done <<'REAL'
Сервер загрузился: красных 0, но диспетчер упал
Сервер загрузился: пунктов 12, красных 10
Утренняя сводка: МЁРТВЫХ 2, работа не потеряна
Правка потеряна, откат не помог
Не нашёл копию: данные потеряны
REAL
RC=$(digest)
case_check "смысл: настоящая беда рядом со спокойным оборотом — переслана каждая" "0 $alarm_n" \
    "$RC $(grep -c '	заведена$' "$ALERTS/calls.log" 2>/dev/null)"

echo "── ревью ф3: строки старше окна суток — не пересылаются и карточек не поднимают ──"
# Разборщик включают ключом DIGEST_ENABLED, когда журнал под капотом уже копился неделями:
# первый проход без смещения не должен вывалить владельцу все старые беды и поднять снятые карточки.
scene staroe
hood_row harness/demons/stand_old.sh служебное "Демон копий упал $STAMP" "" 30
hood_row harness/demons/nightly-gates.sh служебное "Ночные ворота: проверка не прошла $STAMP" nightly-gates:red 30
hood_row harness/demons/stand_new.sh служебное "Демон копий упал $STAMP"
RC=$(digest)
case_check "старое: первый проход без смещения — код 0, переслана только свежая беда" "0 1 есть" \
    "$RC $(api_calls sendMessage) $(has_card report-digest:hidden-alarm:stand-new)"
case_check "старое: беда и ключ card старше суток — писатель не звался ни разу" "0 0" \
    "$(key_calls report-digest:hidden-alarm:stand-old) $(key_calls nightly-gates:red)"

echo "── ревью ф3: пересылку не пропустили правила переписки — проход не встаёт на строке ──"
scene dlinnoe
LONG_TEXT="Демон копий упал $STAMP $(printf 'хвост журнала %.0s' $(seq 1 200))"
hood_row harness/demons/stand_long.sh служебное "$LONG_TEXT"
hood_row harness/demons/nightly-gates.sh служебное "Ночные ворота: проверка не прошла $STAMP" nightly-gates:red
RC=$(digest)
case_check "длинное: беда длиннее потолка правил — переслана укороченной, строка за ней разобрана" "0 1 есть" \
    "$RC $(api_calls sendMessage) $(has_card nightly-gates:red)"
: > "$API_LOG"
case_check "длинное: второй прогон — ноль пересылок" "0 0" "$(digest) $(api_calls sendMessage)"
scene pravila
# Текст сцены — разбор себя, который сторож переписки отвергает. Голое «урок» он
# пропускает (занятие курса): без этой сверки сцена тихо перестала бы судить отказ.
LESSON_TEXT="Ворота красные, урок на будущее $STAMP"
case_check "правила: сторож переписки отвергает текст сцены" "1" \
    "$(printf 'найдено под капотом (harness/demons/stand_lesson.sh): %s' "$LESSON_TEXT" \
        | python3 "$HERE/check-channel-messages.py" >/dev/null 2>&1; echo $?)"
hood_row harness/demons/stand_lesson.sh служебное "$LESSON_TEXT"
hood_row harness/demons/nightly-gates.sh служебное "Ночные ворота: проверка не прошла $STAMP" nightly-gates:red
RC=$(digest)
case_check "правила: отказ правил (код 4) — карточка беды есть, строка за ней разобрана, прогон 0" "0 есть есть" \
    "$RC $(has_card report-digest:hidden-alarm:stand-lesson) $(has_card nightly-gates:red)"
case_check "правила: hidden_alarm найдено 1, переслано 0" "1 0" \
    "$(dj '"\(.["канал"].hidden_alarm["найдено"]) \(.["канал"].hidden_alarm["переслано"])"')"
case_check "правила: второй прогон — карточку беды не зовёт снова" "1" \
    "$(digest >/dev/null; key_calls report-digest:hidden-alarm:stand-lesson)"

echo "── признаки беды — из таблицы channel-kinds.yaml, не из кода ──"
case_check "таблица: ключ признаки_беды — список, в нём слова спеки §5.1" "" \
    "$(python3 - "$KOREN/harness/config/channel-kinds.yaml" <<'PY'
import sys, yaml
signs = (yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("признаки_беды")
if not isinstance(signs, list):
    print(f"нет списка признаки_беды ({type(signs).__name__})"); sys.exit()
need = ["упал", "красн", "откат", "потер", "не работает", "мёртв", "в лимите"]
print(" ".join(f"нет:{w}" for w in need if w not in signs))
PY
)"
KINDS_COPY="$STAND/kinds-kopiya.yaml"
python3 - "$KOREN/harness/config/channel-kinds.yaml" "$KINDS_COPY" <<'PY'
import sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
data["признаки_беды"] = ["стендоваябеда"]
open(sys.argv[2], "w", encoding="utf-8").write(yaml.safe_dump(data, allow_unicode=True))
PY
case_check "библиотека: channel_kinds.alarm_signs() отдаёт признаки копии таблицы" "стендоваябеда" \
    "$(HARNESS_CHANNEL_KINDS="$KINDS_COPY" python3 -c "
import sys; sys.path.insert(0, sys.argv[1]); import channel_kinds as k
print(' '.join(k.alarm_signs(k.load())))" "$HERE/lib" 2>/dev/null || echo «нет alarm_signs»)"
scene priznaki
hood_row harness/demons/stand_fell.sh служебное "Демон упал $STAMP"
hood_row harness/demons/stand_odd.sh служебное "Случилась стендоваябеда $STAMP"
digest_rc=$(KINDS_COPY_USE="$KINDS_COPY" digest)
case_check "признаки: прогон с копией таблицы — код 0" "0" "$digest_rc"
case_check "признаки: «упал» в копии не признак — не переслано; «стендоваябеда» — переслано" "нет есть" \
    "$(has_card report-digest:hidden-alarm:stand-fell) $(has_card report-digest:hidden-alarm:stand-odd)"
case_check "признаки: слова спеки не зашиты в код разборщика" "" \
    "$([ -f "$DIGEST" ] || { echo «разборщика нет»; exit; }
       grep -v '^[[:space:]]*#' "$DIGEST" | grep -oE '"(упал|красн|откат|потер|не работает|мёртв|в лимите)"' | sort -u | tr '\n' ' ')"

echo "── §5.3 п.2: битые строки — счёт и карточка report-digest:broken ──"
scene bitye
hood_row harness/demons/stand_a.sh служебное "Годная строка $STAMP"
printf '{"v":1,"ts":"битая\n' >> "$HOOD"
printf 'совсем не JSON\n' >> "$HOOD"
case_check "п.2: прогон с битыми строками — код 0" "0" "$(digest)"
case_check "п.2: битых 2, годная посчитана" "2 1" "$(dj '"\(.["битых"]) \(.["канал"]["под_капот"]["служебное"])"')"
case_check "п.2: карточка report-digest:broken" "есть" "$(has_card report-digest:broken)"

echo "── §5.3 п.4: писатель тревог отказал — смещение не сдвигается ──"
scene otkaz
hood_row harness/demons/nightly-gates.sh служебное "Ночные ворота: одна проверка не прошла $STAMP" nightly-gates:red
hood_row harness/demons/stand_alarm.sh служебное "Демон копий упал $STAMP"
RC=$(STUB_ALERT_RC=1 digest)
case_check "п.4: при отказе — прогон дошёл (код 0 или 1), карточки нет, зов писателя был" "да 0 да" \
    "$(case "$RC" in 0|1) echo да ;; *) echo "нет, код $RC" ;; esac) $(cards_born) $([ "$(key_calls nightly-gates:red)" -ge 1 ] && echo да || echo нет)"
case_check "п.4: следующий прогон (писатель здоров) повторил строку — карточка заведена" "есть" \
    "$(digest >/dev/null; has_card nightly-gates:red)"
case_check "п.4: беда за строкой отказа переслана ровно один раз за оба прогона" "1" "$(api_calls sendMessage)"

echo "── §7 п.4: --замер N — таблица по виду «в чат / под капот»; утечка → report-digest:leak ──"
scene zamer
out_row ответ 1 3; out_row служебное 1 2; out_row отчёт 2 1; out_row ответ 200 5
hood_row harness/demons/stand_a.sh служебное "Служебное $STAMP" "" 1 4
RC=$(digest --замер 7)
case_check "замер: --замер 7 — код 0" "0" "$RC"
case_check "замер: строка «ответ<TAB>3<TAB>0» (старше 7 сут не в счёт)" "да" "$(grep -qP '^ответ\t3\t0$' "$OUTPUT" && echo да || echo нет)"
case_check "замер: строка «служебное<TAB>2<TAB>4»" "да" "$(grep -qP '^служебное\t2\t4$' "$OUTPUT" && echo да || echo нет)"
case_check "замер: по строке на каждый вид таблицы" "6" \
    "$(grep -cP '^(ответ|вопрос|авария|сводка|служебное|отчёт)\t\d+\t\d+$' "$OUTPUT" || true)"
case_check "замер: за 7 сут в среднем ≤ 1 в сутки (3/7) — прогон 0, утечки нет" "0 0" "$RC $(key_calls report-digest:leak)"
case_check "замер: --замер 1 — служебное+отчёт в чат 3 > 1 — карточка report-digest:leak" "0 есть" \
    "$(digest --замер 1) $(has_card report-digest:leak)"
scene zamer-gran
out_row служебное 1 1
hood_row harness/demons/stand_a.sh служебное "Служебное $STAMP"
RC=$(digest --замер 1)
case_check "замер: ровно 1 в сутки — код 0, не утечка, смещение журнала под капотом не тронуто" "0 0 нет" \
    "$RC $(key_calls report-digest:leak) $([ -e "$PANEL/report-digest.offset" ] && echo есть || echo нет)"

echo "── регистрация разборщика (план-ф3 §Регистрация) ──"
CONF_DIR="$KOREN/harness/config"
case_check "harness.conf: DIGEST_REPEAT_MAX=5" "да" \
    "$(grep -qxE 'DIGEST_REPEAT_MAX=5' "$CONF_DIR/harness.conf" && echo да || echo нет)"
case_check "journals.yaml: журнал report-digest, писатель scripts/report-digest.py" "да" \
    "$(python3 -c "
import sys, yaml; j=(yaml.safe_load(open(sys.argv[1], encoding='utf-8')) or {}).get('journals') or {}
e=j.get('report-digest') or {}; print('да' if 'scripts/report-digest.py' in (e.get('writers') or []) else 'нет')" "$CONF_DIR/journals.yaml" 2>&1 | tail -n1)"
case_check "process-library.yaml: задание report-digest, крон раз в 10 мин, метка" "да" \
    "$(python3 -c "
import sys, yaml; d=yaml.safe_load(open(sys.argv[1], encoding='utf-8')) or {}
z=(d.get('процессы') or {}).get('report-digest') or {}; m=(d.get('метки') or {}).get('report-digest')
print('да' if z.get('команда')=='scripts/report-digest.py' and z.get('расписание')=='*/10 * * * *' and m else 'нет')" "$CONF_DIR/process-library.yaml" 2>&1 | tail -n1)"
case_check "system-jobs.yaml: порождённое задание report-digest" "да" \
    "$(grep -qE 'команда: scripts/report-digest.py' "$CONF_DIR/system-jobs.yaml" && echo да || echo нет)"
case_check "process-library.json: процесс report-digest с припиской run-background.sh" "да" \
    "$(python3 -c "
import json, sys; d=json.load(open(sys.argv[1], encoding='utf-8'))
p=[x for x in d.get('процессы') or [] if x.get('id')=='report-digest']
print('да' if p and 'run-background.sh report-digest' in json.dumps(p, ensure_ascii=False) else 'нет')" "$CONF_DIR/process-library.json" 2>&1 | tail -n1)"
case_check "mechanisms.yaml: записи разборщика и этой пробы" "2" \
    "$(grep -cE '^- файл: scripts/(report-digest\.py|test_report_digest\.sh)$' "$CONF_DIR/mechanisms.yaml" || true)"
case_check "retention.yaml: маска суточного архива digest-*.json" "да" \
    "$(grep -qF 'digest-*.json' "$CONF_DIR/retention.yaml" && echo да || echo нет)"
case_check "owner-senders.yaml: разборщик зовёт дверь — запись card report-digest:hidden-alarm:*" "да" \
    "$(grep -qF 'report-digest:hidden-alarm:*' "$CONF_DIR/owner-senders.yaml" && echo да || echo нет)"
# Прибор мутаций зовёт из копии дерева путь КЛЮЧА записи, найденный в доказательстве: нет его
# там — ни одна мутация не гоняется («некуда подставить»), и реестр молча врёт о живости.
case_check "probe-mutations.yaml: путь ключа записи стоит в её доказательстве" "да" \
    "$(python3 -c "
import sys, yaml; p=(yaml.safe_load(open(sys.argv[1], encoding='utf-8')) or {}).get('пробы') or {}
e=p.get('scripts/test_report_digest.sh') or {}
print('да' if 'scripts/test_report_digest.sh' in str(e.get('доказательство', '')) else 'нет')" "$CONF_DIR/probe-mutations.yaml" 2>&1 | tail -n1)"

echo "── MINOR ревью ф2: читатель таблицы без мёртвых ключей, правда в шапке таблицы ──"
case_check "MINOR 1: у channel_kinds.py нет --маршрут и --умолчание (вызывающих нет)" "0" \
    "$(grep -cE -- '"--(маршрут|умолчание)"' "$KINDS_LIB" || true)"
case_check "MINOR 4: в channel-kinds.yaml нет ложного «гейт отправителей (фаза 2)»" "0" \
    "$(grep -c 'гейт отправителей' "$CONF_DIR/channel-kinds.yaml" || true)"

echo "── стенд не тронул боевые журналы ──"
for pair in "$LIVE_HOOD_LOG:$LIVE_HOOD_BEFORE" "$LIVE_OUT_LOG:$LIVE_OUT_BEFORE"; do
    f="${pair%:*}"; before="${pair##*:}"
    if [ -f "$f" ]; then
        case_check "метки стенда в боевом $f не прибавилось" "$before" "$(grep -c -F -- "$STAMP" "$f" 2>/dev/null || true)"
    else
        echo "  ПРОПУСК боевого журнала нет ($f) — случай не судим"
    fi
done

if [ "$CASES_FAILED" -eq 0 ]; then
    printf '\nПРОБА ЗЕЛЁНАЯ: случаев %d\n' "$CASES_PATHS"; exit 0
fi
printf '\nПРОБА КРАСНАЯ: неудач %d из %d\n' "$CASES_FAILED" "$CASES_PATHS"; exit 1
