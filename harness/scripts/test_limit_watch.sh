#!/usr/bin/env bash
# Проба ежеминутного сторожа лимита: свой стенд, свой канал, боевое не трогаем.
#
# Откуда взята. Владелец 13.09.2026: «почему это сразу не ловится как только
# появляется сообщение о лимите? Как сделать срабатывание мгновенным?» Смена
# простояла 3,5 часа; сообщение о начале простоя дошло за 5 минут, о конце —
# не дошло вовсе, пока смена не сказала сама.
#
# Проверка СОЗДАЁТ своё условие: подставной транскрипт с отказом 429, свой
# LOG_DIR и подменённый tg_send.sh — иначе она мерила бы боевую сессию и слала
# владельцу пробные сообщения (память: проба-играет-на-боевом).
#
# Имена переменных ЛАТИНИЦЕЙ: bash не берёт кириллические идентификаторы и
# печатает в ошибку само значение (память: cyrillic-in-bash-names).
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Дверь для мутаций: LIMIT_WATCH_UNDER_TEST — путь к испорченной копии сторожа
# (копия лежит в дереве с scripts/lib: сторож берёт загрузчик конфига от себя).
WATCHER="${LIMIT_WATCH_UNDER_TEST:-$HERE/../harness/demons/limit-watch.sh}"
source "$HERE/lib/selftest_cases.sh"

STAND=$(mktemp -d)
trap 'rm -rf "$STAND"' EXIT

# Подставное дерево: проект с фальшивым каналом и прибором из боевого кода.
# Каталог транскриптов назван ТАК ЖЕ, как его вычисляет сторож из пути проекта
# (путь с «/» заменёнными на «-»), иначе проба молча меряет пустоту: первая
# редакция пробы дала 7 «неудач» там, где сторож просто не находил транскрипт.
STAND_PROJECT="$STAND/proekt"
TR_DIR_NAME="${STAND_PROJECT//\//-}"
mkdir -p "$STAND/proekt/scripts/lib" "$STAND/zhurnal" "$STAND/transkripty/$TR_DIR_NAME"
cp "$HERE/limit-in-log.py" "$HERE/stall-in-log.py" "$HERE/limit_mark.py" "$STAND/proekt/scripts/"
cp "$HERE/lib/config.sh" "$HERE/lib/say.sh" "$HERE/lib/config.py" "$HERE/lib/append_reader.py" "$STAND/proekt/scripts/lib/"
# Подставной канал повторяет разбор доводов БОЕВОЙ двери: ключ
# «--несмотря-на-лимит» (им помечены сообщения о лимите и о смене сессии) не
# является текстом. Первая редакция писала «$1» и после появления ключа стала
# записывать в канал сам ключ — проба читала текст и перестала его видеть.
cat > "$STAND/proekt/scripts/tg_send.sh" <<'KANAL'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$LOG_DIR/kanal-args.txt"
for A in "$@"; do
    # Весть об аккаунтах судит test_limit_switch_e2e.sh (Ф5); здесь — только весть о лимите.
    case "$A" in "Автопереход при лимите выключен"*) exit 0 ;; esac
    [ "$A" = "--несмотря-на-лимит" ] && continue
    printf '%s\n' "$A" >> "$LOG_DIR/kanal.txt"
    break
done
KANAL
chmod +x "$STAND/proekt/scripts/tg_send.sh"

TRANSCRIPT="$STAND/transkripty/$TR_DIR_NAME/proba.jsonl"

progon() {  # запускает сторожа на стенде
    # LW_LOG / LW_TR — свой журнал и свой каталог транскриптов для случая, которому
    # нужна чистая память сторожа (строки «молчу:» считаются с нуля).
    env LOG_DIR="${LW_LOG:-$STAND/zhurnal}" PROJECT_DIR="$STAND/proekt" \
        HEARTBEAT_DIR="${LW_LOG:-$STAND/zhurnal}/heartbeat" \
        CLAUDE_PROJECTS_DIR="${LW_TR:-$STAND/transkripty}" \
        HARNESS_INSTALL_CONF="$STAND/net-takogo.conf" HARNESS_CONF="$STAND/net-takogo.conf" \
        bash "$WATCHER" >/dev/null 2>&1
}

skazano() { grep -c . "$STAND/zhurnal/kanal.txt" 2>/dev/null || echo 0; }

# Жизнь смены задаётся ЗАПИСЬЮ УСПЕШНОГО ОТВЕТА, а не `touch` (ревью 27.09,
# F-01). Прежний стенд оживлял смену прикосновением к файлу — и тем кодировал
# в пробе тот самый дефект, который она должна ловить: сторож считал работой
# любую дописанную строку, включая отказ 429 и пинок сторожа. Проба, задающая
# условие тем же неверным способом, что и код, не проверяет ничего.
# Каждая запись несёт "entrypoint": "cli" — транскрипт СМЕНЫ: сторож судит смену, а
# безголовые прогоны (sdk-cli), что лежат рядом, пропускает (спека §0.1).
zhurnal() {  # $1 = секунд назад успешный ответ (или «нет»), $2 = секунд назад отказ
    python3 - "$TRANSCRIPT" "$1" "$2" <<'ZH'
import datetime, json, sys, time
путь, ответ, отказ = sys.argv[1], sys.argv[2], sys.argv[3]


def метка(сек):
    момент = datetime.datetime.fromtimestamp(time.time() - int(сек), datetime.UTC)
    return момент.isoformat()


строки = []
if ответ != "нет":
    строки.append(json.dumps({"type": "assistant", "entrypoint": "cli", "timestamp": метка(ответ)}))
if отказ != "нет":
    строки.append(json.dumps({"type": "assistant", "entrypoint": "cli", "error": "rate_limit",
                              "isApiErrorMessage": True, "apiErrorStatus": 429,
                              "timestamp": метка(отказ)}))
with open(путь, "w", encoding="utf-8") as файл:
    файл.write("\n".join(строки) + ("\n" if строки else ""))
ZH
}

echo "── БОЛЬНОЙ СЛУЧАЙ: свежий отказ 429, смена молчит ──"
zhurnal 240 60
progon
case_check "о лимите сказано с ПЕРВОГО обхода" "1" "$(skazano)"
case_check "метка выставлена — session-warden не повторит" \
    "да" "$([ -f "$STAND/zhurnal/лимит-подписки.состояние" ] && echo да || echo нет)"

echo "── тот же лимит на следующем обходе: молчим ──"
progon
case_check "повторного сообщения нет (один судья — общая метка)" "1" "$(skazano)"

echo "── БОЛЬНОЙ СЛУЧАЙ 13.09: журнал свеж, но отказ свежий — это НЕ возобновление ──"
# Улика владельца: «Не верно определяет что работа вознобновилась и шлёт мне
# эти сообщения пока она стоит… Зачем мне этот спам». Пока сессия стоит в
# лимите, каждая её попытка дописывает в журнал запись об ОТКАЗЕ и обновляет
# время файла — свежесть журнала сама по себе работой не является.
zhurnal 1500 60
progon
case_check "о возобновлении молчим, пока отказ свежий" "1" "$(skazano)"
case_check "метка НЕ снята — работа всё ещё стоит" \
    "да" "$([ -f "$STAND/zhurnal/лимит-подписки.состояние" ] && echo да || echo нет)"

echo "── свежий ответ И свежий 429 при стоящей метке — НЕ возобновление ──"
# Второе условие возобновления своим стендом: свежий ответ уже снимает первое,
# и без свежего отказа рядом правило «отказа нет» ничем не охранялось.
zhurnal 30 60
progon
case_check "свежий ответ рядом со свежим 429 возобновлением не объявлен" "1" "$(skazano)"
case_check "метка НЕ снята при свежем отказе" \
    "да" "$([ -f "$STAND/zhurnal/лимит-подписки.состояние" ] && echo да || echo нет)"

echo "── смена ожила: о возобновлении говорим СРАЗУ ──"
# Работа пошла = свежих отказов в журнале больше нет. Старый отказ остаётся
# историей, а не признаком остановки.
zhurnal 30 3600
progon
case_check "о возобновлении сказано на первом же обходе" "2" "$(skazano)"
case_check "метка снята" \
    "нет" "$([ -f "$STAND/zhurnal/лимит-подписки.состояние" ] && echo да || echo нет)"
# БОЛЬНОЙ СЛУЧАЙ 27.09.2026 (снимок владельца): прибор объявил «Упёрся в лимит
# подписки», а через 12 минут — «Признака лимита не было». Повод терялся,
# потому что этот демон писал в метку одно поле, а читали оба демона два.
# Проба считала СООБЩЕНИЯ и текста не читала, поэтому дефект жил.
case_check "весть о возобновлении называет ЛИМИТ, а не «признака не было»" \
    "да" "$(grep -q 'Лимит обновился' "$STAND/zhurnal/kanal.txt" && echo да || echo нет)"
case_check "весть о возобновлении после лимита — под капот" \
    "да" "$(grep -q 'Лимит обновился.*--вид служебное' "$STAND/zhurnal/kanal-args.txt" && echo да || echo нет)"
case_check "и не опровергает сама себя" \
    "нет" "$(grep -q 'Признака лимита не было' "$STAND/zhurnal/kanal.txt" && echo да || echo нет)"

echo "── БОЛЬНОЙ СЛУЧАЙ: старый отказ при молчащей смене — тревоги нет ──"
zhurnal 240 3600
progon
case_check "прошедший лимит владельца не будит" "2" "$(skazano)"

echo "── отказ свежий, но смена ПИШЕТ: помощник упал, работа идёт ──"
zhurnal 30 60
progon
case_check "живая смена с упавшим помощником тревоги не даёт" "2" "$(skazano)"

echo "── отказов нет вовсе ──"
zhurnal 240 нет
progon
case_check "чистый журнал — молчание" "2" "$(skazano)"

echo "── БОЛЬНОЙ СЛУЧАЙ 26.09 (ревью 27.09, F-01): файл пишется, работа стоит ──"
# Сторож сессий в 21:20 пишет «тишина 25 мин — пробую разбудить смену», и его
# пинок дописывает строку в журнал. Прежний прибор смотрел на время ФАЙЛА и
# в 21:21 объявлял владельцу «работа пошла снова, простой 0 мин». Таких
# «простой 0 мин» в боевом журнале пять.
zhurnal 1500 60          # успешного ответа нет 25 минут, отказ свежий
progon
case_check "о новом лимите сказано" "3" "$(skazano)"
zhurnal 1500 400         # отказ уже не свежий, строки в журнал дописаны
progon
case_check "дописанные строки возобновлением не считаются" "3" "$(skazano)"
case_check "метка на месте: успешного ответа не было 25 минут" \
    "да" "$([ -f "$STAND/zhurnal/лимит-подписки.состояние" ] && echo да || echo нет)"

echo "── БОЛЬНОЙ СЛУЧАЙ 14.10: лимит пришёл, когда стояла тихая метка «blocked» ──"
# Метку «blocked» ставит сторож сессий, пока работы нет и смена у приглашения.
# Пришёл лимит — о нём обязаны сказать: тихая метка не занимает места громкой.
rm -f "$STAND/zhurnal/лимит-подписки.состояние"
printf '%s blocked\n' "$(( $(date +%s) - 900 ))" > "$STAND/zhurnal/лимит-подписки.состояние"
zhurnal 1500 60
progon
case_check "лимит поверх «blocked» — владельцу сказано" "4" "$(skazano)"

echo "── лимит снят: повторный заход devmap-selfheal по флагу, и только по нему ──"
# Подставной демон карты лежит в проекте стенда: сторож зовёт его от
# PROJECT_DIR, и боевой демон с боевым журналом недосягаем. Каждый запуск —
# строка с LOG_DIR, которым его позвали.
mkdir -p "$STAND/proekt/harness/demons"
cat > "$STAND/proekt/harness/demons/devmap-selfheal.sh" <<STUB
#!/usr/bin/env bash
printf '%s\n' "\$LOG_DIR" >> "$STAND/devmap-zapuski.txt"
STUB
# Подставная обёртка: разбор доводов боевой run-background.sh, без её выключателя
# (конфига у стенда нет, а боевая при пустом конфиге гасит запуск). Id пишется в
# файл: заход мимо обёртки или под чужим именем — неудача.
cat > "$STAND/proekt/scripts/run-background.sh" <<STUB
#!/usr/bin/env bash
[ "\${2:-}" = "--" ] || exit 2
printf '%s\n' "\$1" >> "$STAND/obertka-zapuski.txt"
shift 2
exec "\$@"
STUB
chmod +x "$STAND/proekt/scripts/run-background.sh"
RETRY_FLAG="$STAND/zhurnal/devmap/retry-after-limit"
zapuski() { grep -c . "$STAND/devmap-zapuski.txt" 2>/dev/null || echo 0; }
wait_zapusk() {  # демон уходит в фон: ждём его строку до 10 с
    local i
    for i in $(seq 1 20); do [ "$(zapuski)" -ge "$1" ] && return 0; sleep 0.5; done
}
# Метка стоит с прошлого случая; флага нет — ветка возобновления пройдена, демон не зван.
rm -f "$RETRY_FLAG"
zhurnal 30 3600
progon
sleep 2
case_check "без флага: метка снята (ветка «лимит снят» пройдена)" \
    "нет" "$([ -f "$STAND/zhurnal/лимит-подписки.состояние" ] && echo да || echo нет)"
case_check "без флага: devmap-selfheal не запущен" "0" "$(zapuski)"
zhurnal 1500 60
progon
case_check "лимит снова доказан — метка стоит" \
    "да" "$([ -f "$STAND/zhurnal/лимит-подписки.состояние" ] && echo да || echo нет)"
mkdir -p "$STAND/zhurnal/devmap"; : > "$RETRY_FLAG"
zhurnal 30 3600
progon
wait_zapusk 1
case_check "с флагом: devmap-selfheal запущен ровно один раз" "1" "$(zapuski)"
case_check "с флагом: флаг повтора снят" "нет" "$([ -e "$RETRY_FLAG" ] && echo да || echo нет)"
case_check "демон позван с LOG_DIR стенда, а не боевым" "$STAND/zhurnal" "$(head -1 "$STAND/devmap-zapuski.txt" 2>/dev/null)"
case_check "демон пошёл через обёртку под своим id" "devmap-selfheal" "$(head -1 "$STAND/obertka-zapuski.txt" 2>/dev/null)"
progon
sleep 2
case_check "следующий обход второго захода не даёт" "1" "$(zapuski)"

molchu_strok() { cat "$1" 2>/dev/null | grep -c 'молчу:'; }   # 0, а не «0\n0», при пустом/нет файла
sdk_progon() {  # $1 = каталог транскриптов проекта: свежий журнал безголового прогона без отказа
    printf '{"type":"assistant","entrypoint":"sdk-cli","timestamp":"%s"}\n' \
        "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$1/progon-sdk.jsonl"
}

echo "── С-2 (узкий): свежее смены лежит безголовый прогон — отказ смены виден ──"
# Улика 25.11 sample-28 (спека §0.1, Г1): сторож брал свежайший .jsonl каталога —
# журнал прогона sdk-cli без отказа — и молча выходил, пока смена стояла в лимите.
rm -f "$STAND/zhurnal/лимит-подписки.состояние"
BEFORE=$(skazano)
zhurnal 1500 60
touch -d '-60 sec' "$TRANSCRIPT"
sdk_progon "$STAND/transkripty/$TR_DIR_NAME"
progon
case_check "С-2: при свежем sdk-cli о лимите СМЕНЫ сказано" "$((BEFORE + 1))" "$(skazano)"
rm -f "$STAND/transkripty/$TR_DIR_NAME/progon-sdk.jsonl"

echo "── С-8: молчание различимо, но не каждую минуту ──"
# «Лога нет 17:11–21:00» не отличал «не шёл» от «шёл и не видел лимита» (спека §0.2).
LW8="$STAND/zhurnal-c8"; mkdir -p "$LW8"
zhurnal 240 нет
for _ in 1 2 3; do LW_LOG="$LW8" progon; done
case_check "С-8: 3 обхода без лимита — ровно 1 строка «молчу:»" "1" "$(molchu_strok "$LW8/limit-watch.log")"
case_check "С-8: строка называет причину, транскрипт и entrypoint" "да" \
    "$(grep -q 'молчу: отказа 429 в журнале смены нет (транскрипт proba, entrypoint cli)' "$LW8/limit-watch.log" && echo да || echo нет)"
case_check "С-8: причина лежит в limit-watch.причина" "отказа 429 в журнале смены нет" "$(cat "$LW8/limit-watch.причина" 2>/dev/null)"
zhurnal 30 60       # причина сменилась: отказ есть, смена пишет
LW_LOG="$LW8" progon
case_check "С-8: смена причины — вторая строка" "2" "$(molchu_strok "$LW8/limit-watch.log")"

echo "── С-8: событие между молчащими обходами второй строки «молчу» не даёт ──"
# Решение управляющего 26.11: say файл причины НЕ стирает, строка «молчу» — только при
# смене причины. Иначе падающий судья работы (say «судья работы не ответил» каждый обход,
# затем молчащий выход) давал бы строку «молчу» каждую минуту — та же лента, от которой
# С-8 бережёт журнал. Судью роняет обёртка: --работа отказывает кодом 3, остальные
# ключи (путь смены, вход, минуты главной) идут в настоящий модуль.
LWJ="$STAND/zhurnal-sudya"; mkdir -p "$LWJ"
mv "$STAND/proekt/scripts/stall-in-log.py" "$STAND/proekt/scripts/stall-in-log-real.py"
cat > "$STAND/proekt/scripts/stall-in-log.py" <<'SUDYA'
import os, sys
if sys.argv[1:2] == ["--работа"]:
    sys.exit(3)
real = os.path.join(os.path.dirname(os.path.abspath(__file__)), "stall-in-log-real.py")
os.execv(sys.executable, [sys.executable, real, *sys.argv[1:]])
SUDYA
zhurnal 240 нет
for _ in 1 2 3; do LW_LOG="$LWJ" progon; done
case_check "С-8: судья работы падал 3 обхода — событие записано каждый обход" "3" \
    "$(grep -c 'судья работы не ответил' "$LWJ/limit-watch.log" 2>/dev/null || echo 0)"
case_check "С-8: падающий судья 3 обхода — ровно 1 строка «молчу:»" "1" "$(molchu_strok "$LWJ/limit-watch.log")"
case_check "С-8: после события причина на месте (mtime — «сторож шёл»)" "отказа 429 в журнале смены нет" \
    "$(cat "$LWJ/limit-watch.причина" 2>/dev/null)"
mv -f "$STAND/proekt/scripts/stall-in-log-real.py" "$STAND/proekt/scripts/stall-in-log.py"

echo "── судья работы читает с места остановки: смена транскрипта весть о лимите не прячет ──"
# Память судьи говорит «смена отвечала только что». Каждая подмена транскрипта обязана её
# отменить: иначе сторож промолчит «отказ есть, смена работает», а смена стоит в лимите.
remembered_answer() {  # $1 = имя случая: чистый журнал, обход запомнил работающую смену
    LWM="$STAND/zhurnal-memory-$1"; mkdir -p "$LWM"
    zhurnal 5 нет
    LW_LOG="$LWM" progon
}
limit_told() {  # $1 = имя случая; после подмены: одна весть с первого же обхода
    LW_LOG="$LWM" progon
    case_check "$1 — о лимите сказано с первого обхода" "1" "$(grep -c . "$LWM/kanal.txt" 2>/dev/null || echo 0)"
}
remembered_answer first
case_check "обход запомнил прочитанное (иначе случаи ниже пусты)" "да" "$([ -s "$LWM/stall-memory.json" ] && echo да || echo нет)"
zhurnal 1500 60
limit_told "усечён и записан заново на месте"
remembered_answer replaced
zhurnal 1500 60; cp "$TRANSCRIPT" "$TRANSCRIPT.draft"; mv "$TRANSCRIPT.draft" "$TRANSCRIPT"
limit_told "подменён другим файлом (ротация)"
remembered_answer appended
python3 - "$TRANSCRIPT" <<'GROW'
import datetime, json, sys
stamp = lambda age: (datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=age)).isoformat()
rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8")]
refusal = {"type": "assistant", "entrypoint": "cli", "error": "rate_limit", "isApiErrorMessage": True,
           "apiErrorStatus": 429, "timestamp": stamp(1)}
with open(sys.argv[1], "a", encoding="utf-8") as stream:
    stream.write(json.dumps(refusal))   # без перевода строки: писатель на полпути
GROW
LW_LOG="$LWM" progon
case_check "отказ последней строкой без перевода — виден тем же обходом" "отказ есть, смена работает" "$(cat "$LWM/limit-watch.причина")"
remembered_answer other
mv "$TRANSCRIPT" "$STAND/прежняя-смена.jsonl"; SHIFT_BEFORE="$TRANSCRIPT"; TRANSCRIPT="${TRANSCRIPT%/*}/next-shift.jsonl"
zhurnal 1500 60
limit_told "смена сессии: новый транскрипт"
rm -f "$TRANSCRIPT"; TRANSCRIPT="$SHIFT_BEFORE"

echo "── отказ помощника виден рядом с негодным транскриптом соседа ──"
remembered_answer helper
zhurnal 1500 нет
mkdir -p "${TRANSCRIPT%.jsonl}/subagents"
printf '["429"]\n' > "${TRANSCRIPT%.jsonl}/subagents/agent-a0000000000000001.jsonl"
printf '{"type":"assistant","error":"rate_limit","apiErrorStatus":429,"timestamp":"%s"}\n' "$(date -u -d '-60 sec' +%Y-%m-%dT%H:%M:%SZ)" \
    > "${TRANSCRIPT%.jsonl}/subagents/agent-a0000000000000002.jsonl"
limit_told "отказ 429 у помощника"
rm -r "${TRANSCRIPT%.jsonl}"

echo "── память о чистых журналах: её сбой лимит не прячет, отказ после неё виден ──"
CLEAN_MARKS="limit-watch.чисто.json"
remembered_answer clean-marks
case_check "место чистого журнала запомнено (иначе случаи ниже пусты)" "да" \
    "$(grep -q '"position"' "$LWM/$CLEAN_MARKS" 2>/dev/null && echo да || echo нет)"
python3 - "$LWM/$CLEAN_MARKS" <<'SPOIL'
import json, sys
memory = json.load(open(sys.argv[1], encoding="utf-8"))
memory["marks"] = 5
json.dump(memory, open(sys.argv[1], "w", encoding="utf-8"))
SPOIL
zhurnal 1500 60
limit_told "негодная память: отбор упал, журнал судится целиком"
remembered_answer clean-append
python3 - "$TRANSCRIPT" <<'GROW'
import datetime, json, sys
stamp = lambda age: (datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=age)).isoformat()
with open(sys.argv[1], "a", encoding="utf-8") as stream:
    stream.write("{битая строка\n" + json.dumps({"type": "assistant", "entrypoint": "cli", "error": "rate_limit",
                 "isApiErrorMessage": True, "apiErrorStatus": 429, "timestamp": stamp(1)}) + "\n")
GROW
for _ in 1 2; do LW_LOG="$LWM" progon; done
case_check "отказ, дописанный за битой строкой, виден и вторым обходом" "отказ есть, смена работает" "$(cat "$LWM/limit-watch.причина")"

echo "── общий интерпретатор убит посреди вопроса двери: это не «текущий аккаунт свободен» ──"
LWK="$STAND/zhurnal-host-killed"; mkdir -p "$LWK/account"
printf '{"профили": [{"имя": "alpha"}, {"имя": "beta"}]}\n' > "$LWK/account/profiles.json"
cat > "$STAND/proekt/scripts/account-switch.py" <<'DOOR'
import os, signal, sys
parent = os.getppid()
if "--авто" in sys.argv and b"python3" in open(f"/proc/{parent}/cmdline", "rb").read().split(b"\0")[0]:
    os.kill(parent, signal.SIGKILL)
    os.kill(os.getpid(), signal.SIGKILL)
sys.exit(2)
DOOR
zhurnal 1500 60
HARNESS_ACCOUNT_DIR="$LWK/account" LW_LOG="$LWK" progon
case_check "интерпретатор убит — о лимите владельцу сказано" "1" "$(grep -c . "$LWK/kanal.txt" 2>/dev/null || echo 0)"
case_check "вердикта «текущий свободен» в памяти нет" "нет" "$([ -e "$LWK/лимит-подписки.авто" ] && echo да || echo нет)"
rm -f "$STAND/proekt/scripts/account-switch.py"

echo "── писатель тревог узнаёт сторожа над общим интерпретатором ──"
# Командные строки предков он читает как пути: длинный код в доводе ронял его.
HOST_ARGS=$(awk '/^coproc PYTHON /' "$WATCHER")
case_check "код интерпретатора в его доводы не попадает" "да нет" \
    "$([ -n "$HOST_ARGS" ] && echo да || echo нет) $(grep -q -- '-c "\$PYTHON_HOST"' <<< "$HOST_ARGS" && echo да || echo нет)"

# Находка копии сети: «read … <"$VERDIKT_FILE" 2>/dev/null» — перенаправления идут слева
# направо, ошибка открытия файла печаталась до глушения и сыпалась в журнал каждый обход.
echo "── вердикта ещё нет: чтение его файла молчит ──"
FN_VERDIKT=$(awk '/^verdikt_derzhit\(\) \{/,/^}/' "$WATCHER")
FN_AHEAD=$(awk '/^switch_ahead\(\) \{/,/^}/' "$WATCHER")
ERR_VERDIKT=$(VERDIKT_FILE="$STAND/net-verdikta" bash -c "$FN_VERDIKT"'
verdikt_derzhit' 2>&1 >/dev/null)
ERR_AHEAD=$(VERDIKT_FILE="$STAND/net-verdikta" PCT=90 LIMIT_SWITCH_AHEAD_PCT=50 bash -c "$FN_AHEAD"'
auto_perehod() { :; }; verdikt_derzhit() { return 1; }; switch_ahead' 2>&1 >/dev/null)
case_check "функции чтения вердикта разобраны из сторожа (пустой разбор — провал)" "да да" \
    "$(grep -q 'VERDIKT_FILE' <<< "$FN_VERDIKT" && echo да || echo нет) $(grep -q 'VERDIKT_FILE' <<< "$FN_AHEAD" && echo да || echo нет)"
case_check "БОЛЬНОЙ: файла вердикта нет — verdikt_derzhit и switch_ahead в stderr не пишут" "|" \
    "$ERR_VERDIKT|$ERR_AHEAD"

echo "── смены в каталоге нет: только безголовый прогон ──"
LWN="$STAND/zhurnal-net"; TRN="$STAND/transkripty-net"; mkdir -p "$LWN" "$TRN/$TR_DIR_NAME"
sdk_progon "$TRN/$TR_DIR_NAME"
LW_LOG="$LWN" LW_TR="$TRN" progon
case_check "смены нет — строка называет свежайший прогон и его entrypoint" "да" \
    "$(grep -q 'молчу: смены в каталоге нет (транскрипт progon-sdk, entrypoint sdk-cli)' "$LWN/limit-watch.log" && echo да || echo нет)"

# Подменённый или открытый группе agent-state сторож читал как «профилей 0»: владельцу уходила
# ложная весть, а причина терялась в stderr. Лимит при этом обязан быть назван как обычно.
echo "── каталог состояния агента отказан: это не «аккаунтов 0» ──"
LWS="$STAND/zhurnal-otkaz"; mkdir -p "$LWS" "$STAND/koren/panel-state/agent-state/account"
printf '{"профили": [{"имя": "alpha"}, {"имя": "beta"}]}\n' > "$STAND/koren/panel-state/agent-state/account/profiles.json"
chmod 770 "$STAND/koren/panel-state/agent-state"; chmod 555 "$STAND/koren"
cat > "$STAND/proekt/scripts/alert-task.py" <<'ALERT'
import os, sys
with open(os.environ["LOG_DIR"] + "/alert.txt", "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
sys.exit(int(os.environ.get("ALERT_RC", 0)))
ALERT
refused_run() {
    env -u HARNESS_ACCOUNT_DIR STATE_DIR="$STAND/koren" PANEL_STATE_DIR="$STAND/koren/panel-state" LOG_DIR="$LWS" \
        PROJECT_DIR="$STAND/proekt" HEARTBEAT_DIR="$LWS/heartbeat" CLAUDE_PROJECTS_DIR="$STAND/transkripty" \
        HARNESS_INSTALL_CONF="$STAND/net-takogo.conf" HARNESS_CONF="$STAND/net-takogo.conf" \
        bash "$WATCHER" >/dev/null 2>&1
}
said() { grep -c -- "$1" "$LWS/$2" 2>/dev/null || true; }
zhurnal 1500 60
ALERT_RC=4 refused_run
case_check "отказ каталога: вести «заведено аккаунтов» нет" 0 "$(said 'заведено аккаунтов' kanal-args.txt | grep . || echo 0)"
case_check "отказ каталога: о лимите сказано как обычно" 1 "$(said . kanal.txt)"
case_check "отказ каталога: журнал сторожа называет путь" да \
    "$(grep -qF "каталог состояния агента $STAND/koren/panel-state/agent-state не агента или открыт" "$LWS/limit-watch.log" 2>/dev/null && echo да || echo нет)"
refused_run; refused_run
case_check "отказ каталога: карточка повторена до приёма писателем и только (2 зова за 3 обхода)" 2 \
    "$(said '^--key limit-watch:agent-state ' alert.txt | grep . || echo 0)"
chmod 700 "$STAND/koren/panel-state/agent-state"
refused_run; refused_run
case_check "каталог снова годен: тревога снята один раз, вести о числе аккаунтов нет (их 2)" "1|0" \
    "$(said '^--resolve limit-watch:agent-state$' alert.txt | grep . || echo 0)|$(said 'заведено аккаунтов' kanal-args.txt | grep . || echo 0)"
chmod 755 "$STAND/koren"

printf '\nЛИМИТ-СТОРОЖ: путей %d, неудач %d\n' "$CASES_PATHS" "$CASES_FAILED"
[ "$CASES_FAILED" -eq 0 ]
