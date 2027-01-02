#!/usr/bin/env bash
#
# heartbeat-watch.sh — сторож меток: мёртвый демон называется по имени.
#
# Что держит: страховку нельзя оценивать по частоте обращений к ней
# (01-SPEC §9). Каждый демон ставит метку в $HEARTBEAT_DIR только при
# успешном прогоне; сторож раз в сутки сверяет возраст КАЖДОЙ метки с её
# периодом × множитель метки и шлёт владельцу сводку ВСЕГДА — и зелёную «все демоны живы»,
# и красную поимённо. Молчание сторожа неотличимо от его смерти, поэтому
# смерть самого сторожа владелец обнаруживает по ОТСУТСТВИЮ утреннего
# сообщения (норма UNIFIED/08).
#
# Откуда взят: собран для стартового пакета по 01-SPEC §9; таблица периодов —
# в harness.conf (HEARTBEAT_PERIODS), данные, не код.
#
# Чем доказывается: встроенным больным случаем (`--selftest`: просроченная
# метка → сводка называет имя) и живым больным случаем на приёмке —
# закомментировать строку одного демона в crontab → завтрашняя сводка обязана
# назвать его. Успех отправки — только ok:true (curl+jq); при провале отправки
# выход ненулевой и метку себе сторож НЕ ставит.
#
# Запуск: cron, раз в сутки 08:00, от имени $AGENT_USER.
# С `--по-падениям` (`--failures-only`) — частый cron: новое падение, державшееся два
# прохода, — карточкой смене; владельцу — только о присмотре за продом. Метка своя.
set -euo pipefail

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"

# ── самотест: больной случай во временном каталоге ──────────────────────────
if [ "${1:-}" = "--selftest" ]; then
    # Стенд называет свой паспорт через INSTALL_CONF; HARNESS_INSTALL_CONF снаружи
    # (прибор мутаций ставит его каждой пробе) старше и подменял бы паспорт стенда.
    unset HARNESS_INSTALL_CONF
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    mkdir -p "$T/hb"
    cat > "$T/install.conf" <<EOF
PROJECT_NAME="selftest"
PROJECT_DIR="$T"
AGENT_USER="selftest"
SECRETS_DIR="$T"
TG_TOKEN_FILE="$T/no-token"
TG_CHAT_ID=""
AUTONOMY="semi"
HEARTBEAT_DIR="$T/hb"
LOG_DIR="$T"
EOF
    cat > "$T/harness.conf" <<EOF
HEARTBEAT_PERIODS="alpha:10 beta:10"
EOF
    touch "$T/hb/alpha"                          # живой: только что
    touch -d '2 hours ago' "$T/hb/beta"          # мёртвый: 120 мин > 10×2
    # bash "$0", не "$0": после scp с Windows exec-бита может не быть (П-5).
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'beta' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: просроченная beta не названа по имени"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'МЁРТВ' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: в сводке нет слова МЁРТВ"; echo "$OUT"; exit 1; }
    if echo "$OUT" | grep -q 'alpha.*МЁРТВ'; then
        echo "САМОТЕСТ ПРОВАЛЕН: живая alpha объявлена мёртвой"; echo "$OUT"; exit 1
    fi
    # отказавшая копия называет, сколько места заняли неудачные ночи; чужая метка — нет
    echo 'HEARTBEAT_PERIODS="backup:10 beta:10"' > "$T/harness-copies.conf"
    touch -d '2 hours ago' "$T/hb/backup"
    echo '2026-12-26 04:00:00  неполных копий 3, занимают 700 МБ' > "$T/backup.log"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness-copies.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с отказавшей копией упал"; echo "$OUT"; exit 1; }
    { grep -q 'backup — МЁРТВ.*; неполных копий 3, занимают 700 МБ' <<< "$OUT" && ! grep -q 'beta.*неполных' <<< "$OUT"; } \
        || { echo "САМОТЕСТ ПРОВАЛЕН: весть об отказе копии не называет неполные копии и их объём"; echo "$OUT"; exit 1; }
    rm -f "$T/hb/backup" "$T/backup.log"
    # больной случай: guard_exceptions.log вырос с прошлого прогона (LOG_DIR="$T")
    printf '%s\n' '{"ts":1,"reason":"т","detail":"т"}' '{"ts":2,"reason":"т","detail":"т"}' \
                  '{"ts":3,"reason":"т","detail":"т"}' > "$T/guard_exceptions.log"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с приростом лога упал (а не должен)"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'сторож команд падал 3 раз' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: прирост guard_exceptions.log не назван в сводке"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'guard_exceptions.log' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сводка не говорит, куда смотреть"; echo "$OUT"; exit 1; }
    # без прироста предупреждение обязано исчезнуть (размер запомнен)
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: повторный прогон упал"; echo "$OUT"; exit 1; }
    if echo "$OUT" | grep -q 'сторож команд падал'; then
        echo "САМОТЕСТ ПРОВАЛЕН: без прироста лога сводка всё равно пугает падениями"; echo "$OUT"; exit 1
    fi
    # больной случай Д-4а: сводка НЕ доставлена (канал не настроен) → размер
    # НЕ запоминается, прирост обязан всплыть в СЛЕДУЮЩЕЙ доставленной сводке.
    printf '%s\n' '{"ts":4,"reason":"т","detail":"т"}' >> "$T/guard_exceptions.log"
    if OUT=$(HARNESS_INSTALL_CONF="$T/install.conf" PROJECT_DIR="$T" HARNESS_CONF="$T/harness.conf" bash "$0" 2>&1); then
        echo "САМОТЕСТ ПРОВАЛЕН: недоставленная сводка не сделала прогон красным"; echo "$OUT"; exit 1
    fi
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон после недоставки упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'сторож команд падал 1 раз' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: недоставка съела сигнал прироста — SIZE_FILE записан до отправки (Д-4а)"; echo "$OUT"; exit 1; }
    # сводка обязана говорить о юните диспетчера (active или честное «не проверено»)
    echo "$OUT" | grep -q 'harness-dispatcher' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сводка молчит про юнит harness-dispatcher (Д-4б)"; echo "$OUT"; exit 1; }
    # строка расхода токенов включается в сводку, когда файл есть (Д-4в)
    echo "токены за сутки: 1234 (демо)" > "$T/tokens-daily.summary"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с tokens-daily.summary упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'токены за сутки: 1234' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: строка tokens-daily.summary не попала в сводку (Д-4в)"; echo "$OUT"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ 18.10.2026: при наличии подробного отчёта в канал уходила
    # одна строка «во вложении» — владелец: «стал приходить файлом, а не
    # сообщением. Плюс еще там нет отчёта по моделям». Теперь в сообщении
    # выжимка с моделями, а файл едет вложением с именем на .md.
    printf 'РАСХОД ЗА СУТКИ — 2026-10-17\n\nШаги (обращения к модели)   2972\n\nКэш\n  попаданий                 99,6%%\n\nОтветы модели\n  всего                     1,9M\n\nПо моделям\n  claude-opus-5             шагов 2874 · ответов 1,9M\n  <synthetic>               шагов 76 · ответов 0\n\nОтдача\n  коммитов за сутки         126\n  шагов на коммит           23\n' > "$T/tokens-daily.report"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с tokens-daily.report упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'По моделям: claude-opus-5 — шагов 2874' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: в сообщении нет разбивки по моделям (его слово 18.10)"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'Расход за сутки (2026-10-17): шагов 2972' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: в сообщении нет главных чисел расхода"; echo "$OUT"; exit 1; }
    # Судится СТРОКА сообщения, а не весь вывод: сам отчёт демон кладёт в
    # журнал целиком (строка 404), и grep по всему выводу нашёл бы <synthetic>
    # там, где владелец его не увидит.
    if echo "$OUT" | grep '^.*По моделям:' | grep -q '<synthetic>'; then
        echo "САМОТЕСТ ПРОВАЛЕН: служебная строка <synthetic> ушла владельцу — она токенов не стоит"; echo "$OUT"; exit 1
    fi
    echo "$OUT" | grep -qE 'вложение: .*\.md' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: вложение уходит не с расширением .md (его слово 18.10)"; echo "$OUT"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ 24.09.2026: сводка в 08:00 несла НЕПОЛНЫЕ текущие сутки
    # под заголовком «РАСХОД ЗА СУТКИ» — владелец прочитал «Шаги 1», а модель
    # за те сутки звали четыре раза. Законченный день перевешивает текущий.
    printf 'РАСХОД ЗА СУТКИ — вчерашний день\n  шагов                     4\n' \
        > "$T/tokens-daily.report.вчера"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с отчётом за вчера упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'шагов                     4' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сводка взяла неполные текущие сутки вместо законченных"; echo "$OUT"; exit 1; }
    if echo "$OUT" | grep -q 'медиана                   42'; then
        echo "САМОТЕСТ ПРОВАЛЕН: текущий неполный отчёт перевесил законченный"; echo "$OUT"; exit 1
    fi
    # Ревью спеки пайплайна I-2: журнал обходов честной двери не читал НИКТО —
    # ни панель, ни сводка. Дверь, которую видит только прошедший в неё, —
    # тихий обход, а не видимое решение.
    printf '{"ts": "%s", "гейт": "пайплайн", "задача": "hr.проба", "почему": "проба видимости"}\n' \
        "$(date +%Y-%m-%d)" > "$T/пайплайн-обходы.jsonl"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с журналом обходов упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'Обходов трубы за сутки: 1 ' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: обход честной двери не назван в сводке (I-2)"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'проба видимости' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сводка назвала число обходов без ПРИЧИНЫ"; echo "$OUT"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ 18.10.2026 (его снимок): пять строк обходов об ОДНОЙ
    # карточке, каждая обрезана посреди слова, и в тексте слова, которых уровень
    # «простой» не допускает. Журнал: три обхода задачи А (две длинные причины
    # одинаковы, третья короткая) и по одному обходу задач Б, В, Г.
    DLINNAYA=$(python3 -c "print('в коммите, репозитории, ротацией, конфига ' + ' '.join('слово%02d' % i for i in range(1, 31)))")
    printf '{"ts": "%s", "задача": "hr.zadacha-a", "почему": "%s"}\n' "$(date +%Y-%m-%d)" "$DLINNAYA" > "$T/пайплайн-обходы.jsonl"
    printf '{"ts": "%s", "задача": "hr.zadacha-a", "почему": "%s"}\n' "$(date +%Y-%m-%d)" "$DLINNAYA" >> "$T/пайплайн-обходы.jsonl"
    printf '{"ts": "%s", "задача": "hr.zadacha-a", "почему": "короткая причина"}\n' "$(date +%Y-%m-%d)" >> "$T/пайплайн-обходы.jsonl"
    printf '{"ts": "%s", "задача": "hr.zadacha-b", "почему": "другая причина"}\n' "$(date +%Y-%m-%d)" >> "$T/пайплайн-обходы.jsonl"
    printf '{"ts": "%s", "задача": "hr.zadacha-c", "почему": "третья"}\n' "$(date +%Y-%m-%d)" >> "$T/пайплайн-обходы.jsonl"
    printf '{"ts": "%s", "задача": "hr.zadacha-d", "почему": "четвёртая"}\n' "$(date +%Y-%m-%d)" >> "$T/пайплайн-обходы.jsonl"
    rm -f "$T/tokens-daily.report.вчера"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с обходами двух задач упал"; echo "$OUT"; exit 1; }
    # текст сводки — от заголовка до следующей строки журнала с отметкой времени
    TEKST=$(echo "$OUT" | awk '/Утренняя сводка/ { on = 1 } on && /^20[0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9:]+  / && !/Утренняя сводка/ { exit } on { print }')
    [ "$(echo "$TEKST" | grep -c 'hr.zadacha-a')" = 1 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: обходы одной задачи не слиты в одну строку"; echo "$TEKST"; exit 1; }
    echo "$TEKST" | grep -q 'hr.zadacha-a ×3:' && echo "$TEKST" | grep -q 'hr.zadacha-b ×1:' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: строка задачи не несёт точного числа её обходов («<задача> ×N:»)"; echo "$TEKST"; exit 1; }
    echo "$TEKST" | grep -q 'и ещё задач: 1' && ! echo "$TEKST" | grep -q 'hr.zadacha-d' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: больше трёх задач не обрезано до трёх с остатком числом"; echo "$TEKST"; exit 1; }
    [ "$(echo "$TEKST" | grep -c 'слово01')" = 1 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: повторяющаяся причина названа не один раз"; echo "$TEKST"; exit 1; }
    ZNAK_OBRYVA=$(echo "$TEKST" | grep -o 'слово[0-9]*[^ ]*…' | head -1 || true)
    case "$ZNAK_OBRYVA" in
        слово[0-9][0-9]…) ;;
        *) echo "САМОТЕСТ ПРОВАЛЕН: длинная причина не обрезана по границе слова со знаком обрыва («${ZNAK_OBRYVA:-нет}»)"; echo "$TEKST"; exit 1 ;;
    esac
    SLOVAR=""
    for cand in "$(dirname "$0")/../../scripts/language-level.py" "$(dirname "$0")/../scripts/language-level.py"; do
        [ -f "$cand" ] && { SLOVAR="$cand"; break; }
    done
    [ -n "$SLOVAR" ] || { echo "САМОТЕСТ ПРОВАЛЕН: не найден language-level.py — словарь терминов судить нечем"; exit 1; }
    ZAPRET=$(printf '%s' "$TEKST" | python3 -c "
import importlib.util, sys
s = importlib.util.spec_from_file_location('ll', sys.argv[1]); m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
print(', '.join(sorted({w.lower() for w in m.ГЛУБОКИЕ.findall(sys.stdin.read())})))" "$SLOVAR")
    [ -z "$ZAPRET" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: в сводке слова, которых уровень «простой» не допускает: $ZAPRET"; echo "$TEKST"; exit 1; }
    rm -f "$T/пайплайн-обходы.jsonl"
    # БОЛЬНОЙ СЛУЧАЙ: подробный отчёт расхода длиннее потолка канала. Сторож
    # канала отклоняет такой текст; отчёт уходит вложением, текст — коротким.
    python3 -c "print('РАСХОД ЗА СУТКИ — длинный\n' + '  строка отчёта расхода\n' * 150)" \
        > "$T/tokens-daily.report"
    OUT=$(INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон с длинным отчётом упал"; echo "$OUT"; exit 1; }
    # Имя вложения — копия отчёта с расширением .md (его слово 18.10), а не
    # сам tokens-daily.report: телеграм отдаёт файл без расширения без типа.
    echo "$OUT" | grep -qE "вложение: $T/.*\.md" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: длинный отчёт расхода не ушёл вложением с именем .md"; echo "$OUT"; exit 1; }
    DLINA=$(echo "$OUT" | sed -n 's/.*текст сводки: \([0-9]*\) знаков.*/\1/p' | tail -1)
    [ -n "$DLINA" ] && [ "$DLINA" -lt 1400 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: текст сводки ${DLINA:-?} знаков — сторож канала его не пропустит"; echo "$OUT"; exit 1; }
    rm -f "$T/tokens-daily.report" "$T/tokens-daily.report.вчера"
    # Д-4-остаток: свежий каталог БЕЗ метки — «ещё не прогонялся», не МЁРТВ;
    # заодно П-15: при TG_CHANNEL_VARIANT="A" — «диспетчер выключен», не крик.
    mkdir -p "$T/hb2"
    cat > "$T/install2.conf" <<EOF
PROJECT_NAME="selftest"
PROJECT_DIR="$T"
AGENT_USER="selftest"
SECRETS_DIR="$T"
TG_TOKEN_FILE="$T/no-token"
TG_CHAT_ID=""
AUTONOMY="semi"
HEARTBEAT_DIR="$T/hb2"
LOG_DIR="$T/log2"
TG_CHANNEL_VARIANT="A"
EOF
    mkdir -p "$T/log2"
    cat > "$T/harness2.conf" <<EOF
HEARTBEAT_PERIODS="gamma:10"
EOF
    OUT=$(INSTALL_CONF="$T/install2.conf" HARNESS_CONF="$T/harness2.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон со свежим каталогом упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'gamma — ещё не прогонялся' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: свежеустановленный демон без метки не назван «ещё не прогонялся» (Д-4)"; echo "$OUT"; exit 1; }
    if echo "$OUT" | grep -q '— МЁРТВ'; then
        echo "САМОТЕСТ ПРОВАЛЕН: свежий каталог без метки объявлен МЁРТВым (Д-4 — ложный крик до первого прогона)"; echo "$OUT"; exit 1
    fi
    echo "$OUT" | grep -q 'диспетчер выключен (вариант А — эксперимент)' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: при варианте А нет строки «диспетчер выключен» (П-15)"; echo "$OUT"; exit 1; }
    # маркер установки постарел, метки так и нет → по-прежнему МЁРТВ
    touch -d '2 hours ago' "$T/hb2/.install-stamp"
    OUT=$(INSTALL_CONF="$T/install2.conf" HARNESS_CONF="$T/harness2.conf" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон со старым маркером упал"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'gamma — МЁРТВ' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: метки нет при старом маркере установки, а gamma не МЁРТВ"; echo "$OUT"; exit 1; }
    # При 20 и больше мёртвых из 27 сводка длиннее потолка канала, сторож
    # канала её отклоняет кодом 1. Отказ двери — не повод её обойти прямым
    # curl: сводка ложится вложением через ту же дверь. Стенд СВОЙ: дверь и curl подменены, прогон
    # из env -i — иначе PROJECT_DIR/TG_CHAT_ID окружения победили бы конфиг
    # стенда, и проба сыграла бы на боевом ([[the-probe-played-on-production]]).
    K="$T/kanal"
    mkdir -p "$K/scripts" "$K/bin" "$K/hb" "$K/log"
    python3 -c "import secrets,io,sys; io.open(sys.argv[1],'w').write('11'+secrets.token_hex(16)+'\n')" "$K/klyuch"
    cat > "$K/scripts/tg_send.sh" <<'DOOR_EOF'
#!/usr/bin/env bash
# Подставная дверь: текст отклоняет кодом STAND_DOOR_TEXT_CODE, вложение —
# STAND_DOOR_FILE_CODE; каждый зов и копию вложения оставляет следом.
if [ "${1:-}" = "--file" ]; then
    printf 'file\t%s\n' "$*" >> "$STAND_DOOR_LOG"
    [ -f "${2:-}" ] && cp -f "$2" "$STAND_DOOR_LOG.vlozhenie"
    exit "${STAND_DOOR_FILE_CODE:-0}"
fi
printf 'text\n' >> "$STAND_DOOR_LOG"
exit "${STAND_DOOR_TEXT_CODE:-0}"
DOOR_EOF
    chmod +x "$K/scripts/tg_send.sh"
    cat > "$K/bin/curl" <<'CURL_EOF'
#!/usr/bin/env bash
printf 'vyzvan\n' >> "$STAND_CURL_LOG"
printf '{"ok":true,"result":{"message_id":1}}'
CURL_EOF
    chmod +x "$K/bin/curl"
    cat > "$K/install.conf" <<EOF
PROJECT_NAME="selftest"
PROJECT_DIR="$K"
AGENT_USER="selftest"
SECRETS_DIR="$K"
TG_TOKEN_FILE="$K/klyuch"
TG_CHAT_ID="100500"
AUTONOMY="semi"
HEARTBEAT_DIR="$K/hb"
LOG_DIR="$K/log"
TG_CHANNEL_VARIANT="A"
EOF
    IMENA=$(python3 -c "print(' '.join('demon%02d:10' % i for i in range(1, 28)))")
    printf 'HEARTBEAT_PERIODS="%s"\n' "$IMENA" > "$K/harness.conf"
    touch -d '30 days ago' "$K/hb/.install-stamp"
    kanal_progon() {  # $1 = код двери на текст, $2 = на вложение; печатает «код;curl;текст;вложение;метка»
        local rc=0
        : > "$K/dver.log"; : > "$K/curl.log"; rm -f "$K/dver.log.vlozhenie" "$K/hb/heartbeat-watch"
        env -i PATH="$K/bin:/usr/local/bin:/usr/bin:/bin" HOME="$K" LC_ALL=C.UTF-8 \
            HARNESS_INSTALL_CONF="$K/install.conf" HARNESS_CONF="$K/harness.conf" \
            STAND_DOOR_LOG="$K/dver.log" STAND_CURL_LOG="$K/curl.log" \
            STAND_DOOR_TEXT_CODE="$1" STAND_DOOR_FILE_CODE="$2" \
            bash "$0" > "$K/out" 2>&1 || rc=$?
        printf '%s;%s;%s;%s;%s\n' "$rc" "$(grep -c . "$K/curl.log")" \
            "$(grep -c '^text' "$K/dver.log")" "$(grep -c '^file' "$K/dver.log")" \
            "$([ -f "$K/hb/heartbeat-watch" ] && echo est || echo net)"
    }
    sostarit() {  # $1 = сколько меток состарить на 30 суток, остальные — свежие
        local i
        for i in $(seq 1 27); do
            if [ "$i" -le "$1" ]; then touch -d '30 days ago' "$K/hb/$(printf 'demon%02d' "$i")"
            else touch "$K/hb/$(printf 'demon%02d' "$i")"; fi
        done
    }
    # Контроль стенда: все живы, дверь принимает текст — вложения нет, curl нет.
    sostarit 0
    ITOG=$(kanal_progon 0 0)
    [ "$ITOG" = "0;0;1;0;est" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: стенд канала — короткая сводка не прошла дверью текстом (код;curl;текст;вложение;метка = $ITOG, ждали 0;0;1;0;est)"; cat "$K/out"; exit 1; }
    # Больной: 27 мёртвых, сторож канала отклонил текст по правилам (код 4).
    sostarit 27
    ITOG=$(kanal_progon 4 0)
    [ "$(echo "$ITOG" | cut -d';' -f2)" = 0 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: отказ двери — сводка ушла прямым curl мимо сторожа канала (curl позван $(echo "$ITOG" | cut -d';' -f2) раз; код;curl;текст;вложение;метка = $ITOG)"; exit 1; }
    [ "$(echo "$ITOG" | cut -d';' -f4)" = 1 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сводка не доставлена вложением через дверь после отказа текстом ($ITOG)"; cat "$K/out"; exit 1; }
    grep '^file' "$K/dver.log" | grep -q 'МЁРТВЫХ 27' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: подпись вложения не называет число мёртвых («МЁРТВЫХ 27»)"; cat "$K/dver.log"; exit 1; }
    [ "$(grep -c '— МЁРТВ' "$K/dver.log.vlozhenie" 2>/dev/null)" = 27 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: во вложении не все 27 мёртвых поимённо"; exit 1; }
    [ "$ITOG" = "0;0;1;1;est" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сводка ушла вложением, но прогон не успешен или метки нет ($ITOG, ждали 0;0;1;1;est)"; cat "$K/out"; exit 1; }
    # Дверь отказала и вложению: прогон красный, метки нет, curl нет.
    ITOG=$(kanal_progon 4 1)
    [ "$ITOG" = "1;0;1;1;net" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: дверь отказала и тексту, и вложению — ждали код 1, curl 0, метки нет (код;curl;текст;вложение;метка = $ITOG)"; cat "$K/out"; exit 1; }
    # Сбой связи (код 1): вложение не поможет — его не готовить, прогон красный.
    ITOG=$(kanal_progon 1 0)
    [ "$ITOG" = "1;0;1;0;net" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сбой связи (код 1) — сводка не должна уходить вложением (код;curl;текст;вложение;метка = $ITOG, ждали 1;0;1;0;net)"; cat "$K/out"; exit 1; }
    # Двери нет вовсе: прямого пути у сводки нет (строка снята с храповика
    # owner-senders.yaml) — прогон красный, мёртвого сторожа назовёт sentinel.
    chmod -x "$K/scripts/tg_send.sh"
    ITOG=$(kanal_progon 0 0)
    chmod +x "$K/scripts/tg_send.sh"
    [ "$ITOG" = "1;0;0;0;net" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: двери нет — сводка обязана провалить прогон, а не уйти прямым curl (код;curl;текст;вложение;метка = $ITOG, ждали 1;0;0;0;net)"; exit 1; }
    # Слово владельца 06.11: процесс, погашенный выключателем фоновых, — не мёртвый.
    # Судья гашения один — настоящий run-background.sh --разрешён; стенд подменяет
    # ему только конфиг (HARNESS_CONF) и библиотеку исключений (HARNESS_PROCESS_LIBRARY),
    # чтобы ответ не зависел от живого harness.conf.
    V="$T/vykl"
    mkdir -p "$V/hb" "$V/log"
    cat > "$V/install.conf" <<EOF
PROJECT_NAME="selftest"
PROJECT_DIR="$V"
AGENT_USER="selftest"
SECRETS_DIR="$V"
TG_TOKEN_FILE="$V/no-token"
TG_CHAT_ID=""
AUTONOMY="semi"
HEARTBEAT_DIR="$V/hb"
LOG_DIR="$V/log"
EOF
    cat > "$V/harness.conf" <<EOF
BACKGROUND_PROCESSES=off
HEARTBEAT_PERIODS="switched-off:10 switched-on:10 switched-off.tail:10 switched-on.tail:10 key-off:10 key-off-no-mark:10 key-on:10"
KEY_OFF_JOB=0
KEY_ON_JOB=1
EOF
    cat > "$V/process-library.yaml" <<EOF
выключатель:
  ключ: BACKGROUND_PROCESSES
  исключения:
    - id: switched-on
      основание: "стенд самотеста"
    - id: key-off
      основание: "стенд самотеста"
    - id: key-off-no-mark
      основание: "стенд самотеста"
    - id: key-on
      основание: "стенд самотеста"
процессы:
  switched-off:
    запуск: юнит
  switched-on:
    запуск: юнит
  key-off:
    запуск: юнит
  key-off-no-mark:
    запуск: юнит
  key-on:
    запуск: юнит
EOF
    # Своим ключом (`если_задан`) задание выключают без выключателя фоновых: key-* в его
    # исключениях, поэтому ответ о них даёт только ключ.
    cat > "$V/system-jobs.yaml" <<EOF
задания:
  - {имя: key-off, команда: harness/demons/key-off.sh, если_задан: KEY_OFF_JOB, равно: '1'}
  - {имя: key-off-no-mark, команда: harness/demons/key-off-no-mark.sh, если_задан: KEY_OFF_JOB, равно: '1'}
  - {имя: key-on, команда: harness/demons/key-on.sh, если_задан: KEY_ON_JOB, равно: '1'}
EOF
    touch -d '30 days ago' "$V/hb/.install-stamp"
    # Метки <id>.<хвост>: судья обязан услышать id задания. Для погашенного id полное
    # имя дало бы тот же ответ, поэтому путаницу ловит только хвост исключённого switched-on.
    touch -d '2 hours ago' "$V/hb/switched-off" "$V/hb/switched-on" "$V/hb/switched-off.tail" "$V/hb/switched-on.tail" \
        "$V/hb/key-off" "$V/hb/key-on"
    RUN_BG="$(dirname "$(readlink -f "$0")")/../../scripts/run-background.sh"
    # Контроль стенда: без него красный случай мог бы значить «стенд не погасил», а не «код не знает».
    stand_judge() {
        HARNESS_INSTALL_CONF="$V/install.conf" HARNESS_CONF="$V/harness.conf" \
            HARNESS_PROCESS_LIBRARY="$V/process-library.yaml" bash "$RUN_BG" --разрешён "$1" >/dev/null 2>&1
    }
    stand_judge switched-off && { echo "САМОТЕСТ ПРОВАЛЕН: стенд выключателя — судья не погасил switched-off (rc 0, ждали 1)"; exit 1; }
    stand_judge switched-on || { echo "САМОТЕСТ ПРОВАЛЕН: стенд выключателя — судья погасил исключённый switched-on (ждали rc 0)"; exit 1; }
    OUT=$(HARNESS_INSTALL_CONF="$V/install.conf" HARNESS_CONF="$V/harness.conf" \
          HARNESS_PROCESS_LIBRARY="$V/process-library.yaml" HEARTBEAT_MULT_FILE="$V/system-jobs.yaml" \
          HEARTBEAT_DRY_SEND=1 bash "$0") || { echo "САМОТЕСТ ПРОВАЛЕН: прогон стенда выключателя упал"; echo "$OUT"; exit 1; }
    # Здоровый: исключён из выключателя, метка старая — мёртвый, как прежде.
    echo "$OUT" | grep -q 'switched-on — МЁРТВ' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: включённый (в исключениях) процесс со старой меткой не назван МЁРТВ"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'switched-on.tail — МЁРТВ' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: метка switched-on.tail исключённого задания не названа МЁРТВ (судья спрошен не по id задания)"; echo "$OUT"; exit 1; }
    # Больной: погашен выключателем, метка старая — не мёртвый, а одна строка числом.
    if echo "$OUT" | grep -Eq 'switched-off(\.tail)? — МЁРТВ'; then
        echo "САМОТЕСТ ПРОВАЛЕН: погашенный выключателем switched-off или switched-off.tail объявлен МЁРТВ (слово владельца 06.11)"; echo "$OUT"; exit 1
    fi
    # Больной: задание выключено своим ключом, а срок остался — тоже не мёртвый.
    if grep -Eq 'key-off(-no-mark)? — МЁРТВ' <<< "$OUT"; then
        echo "САМОТЕСТ ПРОВАЛЕН: выключенное своим ключом задание (key-off, key-off-no-mark) объявлено МЁРТВ"; echo "$OUT"; exit 1
    fi
    grep -q 'key-on — МЁРТВ' <<< "$OUT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: включённое своим ключом задание key-on со старой меткой не названо МЁРТВ"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'выключены выключателем: 4$' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: в сводке нет строки «выключены выключателем: 4»"; echo "$OUT"; exit 1; }
    echo "САМОТЕСТ ПРОЙДЕН: мёртвая метка названа, живая не оклеветана, прирост лога сторожа замечен,"
    echo "недоставка не съедает сигнал (SIZE_FILE после отправки), юнит диспетчера и токены — в сводке,"
    echo "свежая установка без метки — «ещё не прогонялся», вариант А — «диспетчер выключен»"
    echo "отказ двери — сводка вложением через дверь, а не прямым curl; без двери и при отказе вложению — прогон красный"
    echo "(доставка в Telegram самотестом не проверяется — доказывается на живом при установке, 01-SPEC §7)"
    exit 0
fi

# Режим «только падения» — для частого cron (процесс heartbeat-failures):
# владельцу уходят лишь новые или изменившиеся падения, без них сторож молчит.
# Незнакомый довод — отказ: сторож, молча пропустивший флаг, шёл суточной
# веткой и слал полную сводку каждые 15 минут.
FAILURES_ONLY=0
case "${1:-}" in
    '') ;;
    --по-падениям|--failures-only) FAILURES_ONLY=1 ;;
    *) echo "heartbeat-watch: незнакомый довод «$1» — знаю --selftest, --по-падениям (--failures-only)" >&2
       exit 2 ;;
esac

# ── конфиги ─────────────────────────────────────────────────────────────────
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { echo "heartbeat-watch: нет $INSTALL_CONF — установка не завершена (01-SPEC §0)"; exit 1; }
[ -r "$HARNESS_CONF" ] || { echo "heartbeat-watch: нет $HARNESS_CONF — скопируйте harness/config/harness.conf в $(konf_koren)/"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit
: "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}" "${HEARTBEAT_PERIODS:?пуст HEARTBEAT_PERIODS — таблица периодов живёт в harness.conf}"

NOW=$(date +%s)

# Д-4-остаток: «метки нет вообще = МЁРТВ» кричал ложно сразу после установки —
# демон просто ещё не успел прогнаться. Маркер установки: файл создаётся этим
# сторожем при ПЕРВОМ прогоне и больше не трогается (каталог HEARTBEAT_DIR не
# годится — его mtime обновляет каждая новая метка). Метки нет при маркере
# моложе период×2 → «ещё не прогонялся», старше → по-прежнему МЁРТВ.
INSTALL_STAMP="$HEARTBEAT_DIR/.install-stamp"
mkdir -p "$HEARTBEAT_DIR"
[ -f "$INSTALL_STAMP" ] || touch "$INSTALL_STAMP"
STAMP_AGE_MIN=$(( (NOW - $(stat -c '%Y' "$INSTALL_STAMP")) / 60 ))

DEAD=""; FRESH=""; ALIVE_N=0; DEAD_N=0; FRESH_N=0
# ILL_N — из них те, кого обёртка запускает: падают или не отмечают успеха.
ILL_N=0
ALIVE_NAMES=(); DEAD_NAMES=(); DEAD_LINES=(); UNJUDGED=(); UNSCHEDULED=()

# Множитель порога — данные: раздел «запас-порога» system-jobs.yaml (имя метки →
# множитель). Страховка (копия, проба восстановления) судится строго ×1, гигиена
# прощает один пропуск; у не названных — умолчание ×2. Нет файла — умолчание ×2
# (безопасно); файл есть, но не читается — сторож падает громко (set -e).
MULT_FILE="${HEARTBEAT_MULT_FILE:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../config/system-jobs.yaml}"
DEFAULT_MULT=2
declare -A MULT=()
MULT_TABLE=$(python3 - "$MULT_FILE" <<'PYEOF'
import os, sys, yaml
if os.path.exists(sys.argv[1]):
    with open(sys.argv[1], encoding="utf-8") as fh:
        for name, mult in ((yaml.safe_load(fh) or {}).get("запас-порога") or {}).items():
            print(name, int(mult))
PYEOF
)
while read -r mname mval; do
    [ -n "$mname" ] && MULT[$mname]="$mval"
done <<< "$MULT_TABLE"

# Слово владельца 06.11: процесс, погашенный выключателем фоновых, — не мёртвый.
# Судья гашения один — run-background.sh --разрешён (rc 0 идёт, 1 погашен); своего
# чтения ключа и исключений здесь нет, окружение (HARNESS_CONF и др.) судья наследует.
# Метка → id процесса: имя метки — id задания (system-jobs.yaml «задания» или
# «процессы» библиотеки) → спрашиваем по нему; вид <id>.<хвост> при <id>-задании →
# по <id>; имя из «метки_без_задания» (выключатель их не гасит) → судье не отдаём;
# прочее имя спрашиваем как есть — судья сам скажет, исключён ли id.
# Судью зовём только по меткам, что иначе стали бы мёртвыми: отдельный bash+python на каждую.
RUN_BG="${HARNESS_RUN_BACKGROUND:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/run-background.sh}"
LIBRARY_FILE="${HARNESS_PROCESS_LIBRARY:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../config/process-library.yaml}"
# Задание, выключенное своим ключом (`если_задан`), судья фоновых не знает: о нём
# отвечает switched_off_marks — тот же ответ, что у доустановки и сверки сроков.
LIB_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib"
declare -A JOB_IDS=() NOJOB_NAMES=() KEY_OFF=() MARK_JOB=() LAUNCH=()
while read -r kind jname jvalue; do
    case "$kind" in
        job) JOB_IDS[$jname]=1 ;;
        nojob) NOJOB_NAMES[$jname]=1 ;;
        key-off) KEY_OFF[$jname]=1 ;;
        mark) MARK_JOB[$jname]="$jvalue" ;;
        launch) LAUNCH[$jname]="$jvalue" ;;
    esac
done < <(python3 - "$MULT_FILE" "$LIBRARY_FILE" "$LIB_DIR" "$HARNESS_CONF" <<'PYEOF'
import os, sys, yaml
def load(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}
jobs = load(sys.argv[1])
for job in jobs.get("задания") or []:
    print("job", job.get("имя"))
for name in jobs.get("метки_без_задания") or {}:
    print("nojob", name)
for name, record in (load(sys.argv[2]).get("процессы") or {}).items():
    print("job", name)
    print("launch", name, (record or {}).get("запуск"))
sys.path.insert(0, sys.argv[3])
import config
for job in jobs.get("задания") or []:
    print("mark", config.job_mark(job), job.get("имя"))
for name in config.switched_off_marks(jobs.get("задания") or [], config.из_файла(sys.argv[4])):
    print("key-off", name)
PYEOF
)
OFF_N=0
# Метка → id процесса; rc 1 — метка без задания (выключатель и журнал запусков её не знают).
job_id_of() {  # $1 = имя метки; печатает id
    local name="$1"
    if [ -z "${JOB_IDS[$name]:-}" ]; then
        if [ -n "${JOB_IDS[${name%%.*}]:-}" ]; then name="${name%%.*}"
        elif [ -n "${NOJOB_NAMES[$name]:-}" ]; then return 1
        # Метка названа по скрипту, а не по заданию: speed_mode у задания speed-mode.
        elif [ -n "${MARK_JOB[$name]:-}" ]; then name="${MARK_JOB[$name]}"
        fi
    fi
    printf '%s' "$name"
}
switched_off() {  # $1 = имя метки; rc 0 — процесс погашен выключателем или своим ключом
    local name="$1" id rc
    [ -z "${KEY_OFF[$name]:-}" ] || return 0
    id=$(job_id_of "$name") || return 1
    if [ ! -f "$RUN_BG" ]; then
        say "судьи выключателя нет ($RUN_BG): $name считаю включённым"; return 1
    fi
    bash "$RUN_BG" --разрешён "$id" >/dev/null 2>&1; rc=$?
    case "$rc" in
        0) return 1 ;;
        1) return 0 ;;
        *) say "судья выключателя вернул $rc по $id: $name считаю включённым"; return 1 ;;
    esac
}

# Службу проверок ставит таймер systemd, и копия вправе его не держать: судить нечего.
# Пропавшая строка крона — другое: доустановка её возвращает, поэтому пропажа — беда.
SYSTEMCTL="${HEARTBEAT_SYSTEMCTL:-systemctl}"
unscheduled() {  # $1 = имя метки; rc 0 — таймера службы проверок в этой копии нет или он выключен
    local id state
    id=$(job_id_of "$1") || return 1
    [ "${LAUNCH[$id]:-}" = "служба-проверок" ] || return 1
    state=$("$SYSTEMCTL" is-enabled "harness-$id.timer" 2>&1) || true
    case "$state" in
        disabled*|masked*|not-found*|*"No such file"*|*"does not exist"*) return 0 ;;
        *) return 1 ;;   # включён либо systemd не ответил: судим по метке
    esac
}
cron_lost() {  # $1 = имя метки; печатает добавку, если строки задания в кроне нет
    local id table
    id=$(job_id_of "$1") || return 0
    [ "${LAUNCH[$id]:-}" = "крон" ] || return 0
    table=$("${HEARTBEAT_CRONTAB:-crontab}" -l 2>/dev/null) || return 0
    grep -vE '^[[:space:]]*#' <<< "$table" | grep -F -- "run-background.sh $id -- " >/dev/null \
        || printf '; строки в расписании нет'
}

# Метку демон ставит и при запуске, который затем падает трейсбеком: свежая метка
# не доказывает здоровья. И наоборот: старая метка при свежем запуске — не смерть.
# Судья здесь один — последний запуск id, записанный обёрткой (файл last-run и журнал
# запусков): rc вне законных кодов — демон падающий. Законные коды — данные
# библиотеки процессов (общие + поле записи «законные_коды_выхода»): вердикт или
# пауза не есть падение. Частый режим читает хвост журнала, суточная сводка — журнал с прошлой
# частью: у месячной службы на копии, где файла last-run ещё нет, другого следа запуска нет.
declare -A LAST_RC=() LAST_CODE=() LAST_END=()
RUNS_LOG="$LOG_DIR/process-runs.jsonl"
if [ -f "$RUNS_LOG" ] || [ -d "$LOG_DIR/last-run" ]; then
    # В переменную, не в подстановку процесса: сбой судьи под set -e должен быть громким.
    tail=0; [ "$FAILURES_ONLY" = 0 ] || tail=4000000
    RUNS_TABLE=$(python3 "$LIB_DIR/last_runs.py" "$RUNS_LOG" "$LOG_DIR/last-run" "$tail")
    while read -r rid rrc rcode rend; do
        [ -n "$rid" ] || continue
        LAST_RC[$rid]="$rrc"; LAST_CODE[$rid]="$rcode"; LAST_END[$rid]="$rend"
    done <<< "$RUNS_TABLE"
fi
failing_rc() {  # $1 = имя метки; печатает rc последнего запуска, если он ненулевой
    local id rc
    id=$(job_id_of "$1") || return 1
    rc="${LAST_RC[$id]:-0}"
    [ "$rc" != 0 ] || return 1
    printf '%s' "$rc"
}

# Молчит метка, а не служба: обёртка видела законченный запуск в пределах порога. Такая служба
# не мертва, но и не здорова — строка называет, чем кончился запуск. Здоровой её назвать нельзя:
# зависший прогон держит замок, и следующие выходят с кодом 0, ничего не сделав.
launched_instead() {  # $1 = имя метки, $2 = порог, мин, $3 = давность метки словами; печатает строку беды
    local id bad ago
    id=$(job_id_of "$1") || return 1
    [ "${LAST_END[$id]:-0}" -gt 0 ] || return 1
    ago=$(( (NOW - LAST_END[$id]) / 60 ))
    [ "$ago" -le "$2" ] || return 1
    if bad=$(failing_rc "$1"); then
        printf '%s — ПАДАЕТ: запускается, последний раз %s мин назад, код %s; %s' "$1" "$ago" "$bad" "$3"
    else
        printf '%s — БЕЗ УСПЕХА: запускается, последний раз %s мин назад, код %s; %s' "$1" "$ago" "${LAST_CODE[$id]}" "$3"
    fi
}
silent_mark() {  # $1 = имя метки, $2 = порог, мин, $3 = давность метки словами, $4 = строка о мёртвом
    local line
    if switched_off "$1"; then OFF_N=$((OFF_N + 1)); return 0; fi
    if unscheduled "$1"; then UNSCHEDULED+=("$1"); return 0; fi
    if line=$(launched_instead "$1" "$2" "$3"); then ILL_N=$((ILL_N + 1)); else line="$4$(cron_lost "$1")"; fi
    add_dead "$1" "$line"
}
add_dead() {  # $1 = имя метки, $2 = строка беды
    DEAD="${DEAD}
• $2"
    DEAD_N=$((DEAD_N + 1))
    DEAD_NAMES+=("$1"); DEAD_LINES+=("$2")
}

# Мёртвая копия называет и занятое неудачами место: строку пишет backup.sh в свой журнал.
failed_copies() {  # $1 = имя метки
    [ "$1" = backup ] || return 0
    tail -n 20 "$LOG_DIR/backup.log" 2>/dev/null | sed -n 's/.*\(неполных копий [0-9]*, занимают [0-9]* МБ\).*/; \1/p' | tail -1
}

# Частый режим после простоя машины или паузы (проходов не было дольше двух шагов) не судит
# службу с меткой старше простоя, пока не выйдет её собственный срок: иначе мёртвыми стали бы все.
FAILURES_PASS="$HEARTBEAT_DIR/.failures-pass"
FAILURES_RESUMED="$HEARTBEAT_DIR/.failures-resumed"
RESUMED_MIN=0
if [ "$FAILURES_ONLY" = 1 ]; then
    if [ -n "$(find "$FAILURES_PASS" -mmin -35 2>/dev/null)" ] && [ -f "$FAILURES_RESUMED" ]; then
        RESUMED_MIN=$(( (NOW - $(stat -c '%Y' "$FAILURES_RESUMED")) / 60 ))
    elif [ "${HEARTBEAT_DRY_SEND:-0}" != 1 ]; then
        touch "$FAILURES_RESUMED"
    fi
    [ "${HEARTBEAT_DRY_SEND:-0}" = 1 ] || touch "$FAILURES_PASS"
fi

# Таблица: "имя:период-в-минутах …". Порог тревоги = период × множитель метки.
for entry in $HEARTBEAT_PERIODS; do
    name="${entry%%:*}"; period_min="${entry##*:}"
    mult="${MULT[$name]:-$DEFAULT_MULT}"
    mark="$HEARTBEAT_DIR/$name"
    # Службу с суточным сроком и реже частый режим не ускоряет: её называет утренняя сводка.
    [ "$FAILURES_ONLY" = 1 ] && [ "$period_min" -ge 1440 ] && continue
    note=$(failed_copies "$name") || note=""
    # Метки ещё не было: срок службы идёт с прохода, который увидел её впервые.
    if [ "$FAILURES_ONLY" = 1 ] && [ ! -f "$mark" ]; then
        mark="$HEARTBEAT_DIR/.failures-new.$name"; note="; своей метки ещё не было"
        [ -f "$mark" ] || [ "${HEARTBEAT_DRY_SEND:-0}" = 1 ] || touch "$mark"
        [ -f "$mark" ] || continue
    fi
    if [ ! -f "$mark" ]; then
        if [ "$STAMP_AGE_MIN" -lt $((period_min * mult)) ]; then
            FRESH="${FRESH}
• $name — ещё не прогонялся (установлен недавно)"
            FRESH_N=$((FRESH_N + 1))
        else
            silent_mark "$name" $((period_min * mult)) "метки успеха нет вообще$note" \
                "$name — МЁРТВ: метки нет вообще (ни одного успешного прогона за период ×${mult})$note"
        fi
        continue
    fi
    age_min=$(( (NOW - $(stat -c '%Y' "$mark")) / 60 ))
    if [ "$FAILURES_ONLY" = 1 ] && [ "$age_min" -ge "$RESUMED_MIN" ] && [ "$RESUMED_MIN" -le $((period_min * mult)) ]; then
        UNJUDGED+=("$name")
        continue
    fi
    if [ "$age_min" -gt $((period_min * mult)) ]; then
        silent_mark "$name" $((period_min * mult)) "метка успеха ${age_min} мин при периоде ${period_min}$note" \
            "$name — МЁРТВ: метка ${age_min} мин при периоде ${period_min} (порог ×${mult})$note"
    elif bad_rc=$(failing_rc "$name"); then
        ILL_N=$((ILL_N + 1))
        add_dead "$name" "$name — ПАДАЕТ: последний запуск вышел с кодом ${bad_rc} (метка свежая, но это не здоровье)"
    else
        ALIVE_N=$((ALIVE_N + 1))
        ALIVE_NAMES+=("$name")
    fi
done

# Беда вне меток демонов: строка «⚠» и признак для вида вести ставятся одной рукой,
# иначе тревога уехала бы отчётом под капот.
WARNED=0
summary_warn() { # $1 = текст беды
    WARNED=1
    SUMMARY="$SUMMARY
⚠ $1"
}

# ── отправка: успех только при ok:true ──────────────────────────────────────
tg_deliver() {
    if [ ! -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        say "КАНАЛ НЕ НАСТРОЕН: двери $PROJECT_DIR/scripts/tg_send.sh нет — сводке некуда идти"
        return 1
    fi
    # Дверь зовётся БЕЗ ключей: сводка несёт перечень МЁРТВЫХ демонов
    # (страховка И-1), она редка (суточная или новое падение), и при лимите
    # обязана уехать досылом, а не пропасть.
    # Мёртвый демон и любая строка «⚠» — авария; «все живы» — отчёт, он ложится под капот.
    local rc=0 kind=отчёт
    local -x HARNESS_SENDER=harness/demons/heartbeat-watch.sh
    [ "$DEAD_N" = 0 ] && [ "$WARNED" = 0 ] || kind=авария
    "$PROJECT_DIR/scripts/tg_send.sh" "$SUMMARY" --вид "$kind" || rc=$?
    [ "$rc" = 0 ] && return 0
    # Код 4 — отказ правил переписки, не повод обойти дверь: перечень мёртвых —
    # документ, он уходит вложением через ту же дверь. Иной код — сбой связи.
    [ "$rc" = 4 ] || return 1
    local doc="$LOG_DIR/сводка-$(date +%F).md"
    printf '%s\n' "$SUMMARY" > "$doc"
    say "текстом не прошло — шлю вложением $doc"
    local head="${SUMMARY%%$'\n'*}"
    "$PROJECT_DIR/scripts/tg_send.sh" --file "$doc" --caption "${head%:} — список во вложении" --вид "$kind"
}

# ── писатель карточек: его нет — сторож не падает ───────────────────────────
ALERT_RC=0
alert_task() {  # $@ = доводы писателя; код писателя — в ALERT_RC
    ALERT_RC=0
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1 || ALERT_RC=$?
}
# Писатель принимает ключ только [a-z0-9][a-z0-9:._-]: имя демона вне формы
# (кириллица в «session-warden.запуск») получает латинский хвост + хэш имени,
# чтобы ключ был детерминирован, различал разные имена и годился для гашения.
dead_slug() {
    local name="$1" ascii
    if [[ "$name" =~ ^[a-z0-9][a-z0-9._-]{0,50}$ ]]; then
        printf '%s' "$name"
        return
    fi
    ascii=$(printf '%s' "$name" | LC_ALL=C tr -c 'a-z0-9._-' '-' | sed 's/^[^a-z0-9]*//' | cut -c1-40)
    printf '%s-%s' "${ascii:-d}" "$(printf '%s' "$name" | sha1sum | cut -c1-8)"
}
# ── режим «только падения» ──────────────────────────────────────────────────
# Две памяти, по имени службы в строке: о ком уже сказано и кто лежал в прошлый проход.
# Ожившая служба уходит из обеих молча. Мигание карточек не множит: пока карточка открыта
# (гасит её утренняя сводка), писатель считает повтор. Сказанное владельцу — своя строка
# «владельцу:<имя>»: отказ писателя карточек весть о проде не глушит и не множит.
FAILURES_SENT="$HEARTBEAT_DIR/.failures-sent"
FAILURES_SEEN="$HEARTBEAT_DIR/.failures-seen"
PROD_WATCH=product-health
listed() { grep -qxF -- "$1" "$2" 2>/dev/null; }
card_landed() {  # отказ писателя красит прогон (rc вызвавшего), потолок — нет: повторит следующий проход
    case "$ALERT_RC" in
        0|4) return 0 ;;  # 4 — ждёт в очереди писателя
        5) say "потолок карточек: повторю следующим проходом" ;;
        *) say "карточка не легла (код $ALERT_RC)"; rc=1 ;;
    esac
    return 1
}
tell_owner() {  # $1 = имя, $2 = строка беды
    listed "владельцу:$1" "$FAILURES_SENT" && return 0
    SUMMARY="Присмотр за продом не работает: если прод ляжет, сообщения не будет.
$2"
    tg_deliver
}
failures_only_run() {
    local i name sent="" seen="" fresh="" held=() mass="" rc=0
    for name in "${UNJUDGED[@]}" "${UNJUDGED[@]/#/владельцу:}"; do
        if listed "$name" "$FAILURES_SENT"; then sent+="$name"$'\n'; fi
    done
    for i in "${!DEAD_NAMES[@]}"; do
        name="${DEAD_NAMES[$i]}"
        seen+="$name"$'\n'
        if ! listed "$name" "$FAILURES_SENT"; then
            say "${DEAD_LINES[$i]}"
            listed "$name" "$FAILURES_SEEN" || continue
            fresh+="${DEAD_LINES[$i]}"$'\n'
        fi
        held+=("$i")
    done
    say "лежат $DEAD_N, после простоя ждут срока ${#UNJUDGED[@]}"
    [ "${HEARTBEAT_DRY_SEND:-0}" != 1 ] || return 0
    if [ "${#held[@]}" -ge "${ALERT_MASS_MIN:-3}" ] && [ -n "$fresh" ]; then
        alert_task --key heartbeat-watch:mass --title "Падения служб харнеса (${#held[@]})" --text "$fresh"
        if card_landed; then mass=landed; else mass=refused; fi
    fi
    for i in "${held[@]}"; do
        name="${DEAD_NAMES[$i]}"
        if [ "$name" = "$PROD_WATCH" ]; then
            if tell_owner "$name" "${DEAD_LINES[$i]}"; then sent+="владельцу:$name"$'\n'; else rc=1; fi
        fi
        if ! listed "$name" "$FAILURES_SENT" && [ "$mass" != landed ]; then
            [ -z "$mass" ] || continue
            alert_task --key "heartbeat-watch:dead:$(dead_slug "$name")" --title "Демон $name мёртв" --text "${DEAD_LINES[$i]}"
            card_landed || continue
        fi
        sent+="$name"$'\n'
    done
    printf '%s' "$sent" > "$FAILURES_SENT"
    printf '%s' "$seen" > "$FAILURES_SEEN"
    [ "$rc" = 0 ] || { say "весть НЕ доставлена — прогон ПРОВАЛЕН"; return 1; }
    touch "$HEARTBEAT_DIR/heartbeat-failures"
}
if [ "$FAILURES_ONLY" = 1 ]; then
    failures_only_run
    exit $?
fi

if [ "$DEAD_N" = 0 ] && [ "$FRESH_N" = 0 ]; then
    SUMMARY="Утренняя сводка харнеса: все службы живы ($ALIVE_N/$ALIVE_N)."
elif [ "$DEAD_N" = 0 ]; then
    SUMMARY="Утренняя сводка харнеса: живых $ALIVE_N, МЁРТВЫХ нет, ещё не прогонялись $FRESH_N:$FRESH"
else
    TRULY_DEAD=$((DEAD_N - ILL_N))
    [ "$TRULY_DEAD" != 0 ] || TRULY_DEAD=нет
    [ "$ILL_N" = 0 ] || TRULY_DEAD="$TRULY_DEAD, с ошибкой $ILL_N"
    SUMMARY="Утренняя сводка харнеса: живых $ALIVE_N, МЁРТВЫХ $TRULY_DEAD:$DEAD$FRESH
Лечение: лог службы в $LOG_DIR/<имя>.log, прогон вручную в env -i (01-SPEC §9)."
fi

# Погашенные выключателем не мёртвые и в счёт МЁРТВЫХ не идут; свежая метка — живой как был.
if [ "$OFF_N" -gt 0 ]; then
    SUMMARY="$SUMMARY
выключены выключателем: $OFF_N"
fi
if [ "${#UNSCHEDULED[@]}" -gt 0 ]; then
    SUMMARY="$SUMMARY
не стоят в расписании этой копии: ${UNSCHEDULED[*]}"
fi

# ── прирост guard_exceptions.log: сбои сторожа команд — карточка смене ─────
# Без этой сверки след никто не читает — молчаливый сбой неотличим от
# здорового сторожа. Прирост НЕ делает прогон красным: демоны-то живы.
# Падение — любая строка, кроме названных причин: «не успел» решил запасной, более
# строгий суд, остальные — след разрешённого. Незнакомая причина и битая строка — падение.
# Владельцу — вызов, который прошёл без всякого суда: после падения самого суда необратимое отменяет
# запасной, непрочитанный запрет копии молчит один. Пустой вход — ручной запуск, команды в нём не было.
# О прочем он узнаёт, если карточка смене не сработала (sync_tasks).
GUARD_SLOW='^\{"ts": [0-9.]+, "reason": "сторож не успел"'
GUARD_TRACE='^\{"ts": [0-9.]+, "reason": "(дверь: |корень защиты проигнорирован)'
GUARD_UNJUDGED='^\{"ts": [0-9.]+, "reason": "(исключение в сторож чтения секретов|битый JSON на stdin)"'
GUARD_EMPTY='на входе байт: 0"\}$'
GUARD_LOG="${LOG_DIR}/guard_exceptions.log"
GUARD_FELL=0
SIZE_FILE="$HEARTBEAT_DIR/.guard_exceptions.size"
GUARD_NEWSIZE=""
if [ -f "$GUARD_LOG" ]; then
    prev=$(cat "$SIZE_FILE" 2>/dev/null || echo 0)
    case "$prev" in (''|*[!0-9]*) prev=0;; esac
    cur=$(stat -c '%s' "$GUARD_LOG")
    if [ "$cur" -gt "$prev" ]; then
        fresh=$(tail -c +"$((prev + 1))" "$GUARD_LOG" | tr -d '\0')
        slow=$(grep -acE "$GUARD_SLOW" <<< "$fresh" || true)
        n=$(grep -acvE "$GUARD_SLOW|$GUARD_TRACE" <<< "$fresh" || true)
        [ "$slow" = 0 ] || say "сторож команд: не успел за срок $slow раз с прошлой сводки, решал запасной суд"
        if [ "$n" != 0 ]; then
            GUARD_FELL="$n"
            say "сторож команд падал $n раз с прошлой сводки — смотреть $GUARD_LOG"
        fi
        passed=$(grep -aE "$GUARD_UNJUDGED" <<< "$fresh" | grep -acvE "$GUARD_EMPTY" || true)
        [ "$passed" = 0 ] || summary_warn "сторож команд сломался и пропустил команды без проверки: $passed. Смена разбирается"
    fi
    GUARD_NEWSIZE="$cur"
fi

# SIZE_FILE — ТОЛЬКО после доставленной сводки (Д-4а): запись до отправки
# съедала водораздел, и при недоставке сигнал о падениях терялся навсегда.
remember_guard_size() {
    if [ -n "$GUARD_NEWSIZE" ]; then
        mkdir -p "$HEARTBEAT_DIR"
        echo "$GUARD_NEWSIZE" > "$SIZE_FILE"
    fi
}

# ── юнит диспетчера канала (Д-4б): мёртвый диспетчер = глухой владелец ──────
# П-15: при варианте А канала (TG_CHANNEL_VARIANT из install.conf) диспетчера
# НЕТ по замыслу — getUpdates владеет telegram-плагин; красный крик про
# выключенный юнит был бы ложью.
DISPATCHER_UNIT="${DISPATCHER_UNIT:-harness-dispatcher}"
if [ "${TG_CHANNEL_VARIANT:-B}" = "A" ]; then
    SUMMARY="$SUMMARY
диспетчер выключен (вариант А — эксперимент)"
elif command -v systemctl >/dev/null 2>&1; then
    UNIT_STATE=$(systemctl is-active "$DISPATCHER_UNIT" 2>&1 | head -1) || true
    if [ "$UNIT_STATE" = "active" ]; then
        # Живой юнит называется так же, как мёртвый: сводка обязана говорить о
        # диспетчере ВСЕГДА (Д-4б). Молчание о нём читается как «не проверяли».
        SUMMARY="$SUMMARY
диспетчер канала: юнит $DISPATCHER_UNIT active"
    else
        summary_warn "диспетчер канала: юнит $DISPATCHER_UNIT НЕ active (${UNIT_STATE:-нет ответа}) — входящие владельца не читаются"
    fi
else
    SUMMARY="$SUMMARY
systemctl недоступен — состояние юнита $DISPATCHER_UNIT не проверено"
fi

# ── расход токенов (Д-4в): строку готовит демон-счётчик, мы только включаем ─
# Владелец 18.10.2026: «отчёт об использовании токенов стал приходить файлом, а
# не сообщением. Плюс еще там нет отчёта по моделям» и следом: «подробный фаил
# тоже можно слать, только надо в нём расширение сделать md, просто в сообщении
# как раньше надо основную инфу». Его правило 27.08 — отчёт ТЕКСТОМ, вложение
# только для документа.
#
# Поэтому в СООБЩЕНИЕ уходит выжимка из подробного отчёта (сутки, шаги, ответы,
# кэш и разбивка по моделям), а сам отчёт едет вложением с именем на .md.
# Прежнее решение — «подробный отчёт вытесняет короткую строку» — отменено его
# словом: вытеснение оставляло в канале одну строчку «во вложении».
TOKENS_SUMMARY="${LOG_DIR}/tokens-daily.summary"
TOKENS_REPORT="${LOG_DIR}/tokens-daily.report"
# Утренняя сводка несёт ЗАКОНЧЕННЫЕ сутки, а не восемь часов текущих. 24.09.2026
# владелец прочитал в сводке «Шаги 1», хотя за те сутки модель звали четыре
# раза: отчёт собирался ежечасно и к 08:00 знал только ночь, а заголовок обещал
# «РАСХОД ЗА СУТКИ». Копию прошедшего дня кладёт сборщик (tokens-collector).
[ -f "$TOKENS_REPORT.вчера" ] && TOKENS_REPORT="$TOKENS_REPORT.вчера"
[ -f "$TOKENS_REPORT" ] && TOKENS_SUMMARY="$TOKENS_REPORT"
# Короткая строка счётчика входит в текст; подробный отчёт (тридцать строк)
# уходит вложением: целиком в текст он выводит сводку за потолок канала, и
# сторож канала её отклоняет.
# Выжимка подробного отчёта для канала. Имена переменных awk ЛАТИНИЦЕЙ:
# кириллический идентификатор awk не берёт вовсе — «invalid char in expression»
# ([[cyrillic-in-bash-names]], тот же капкан, что и в bash).
tokens_vyzhimka() {  # $1 = файл подробного отчёта
    awk '
        NR == 1 { day = $NF }
        /^Шаги \(обращения/ { steps = $NF }
        /^Кэш$/ { part = "cache"; next }
        /^Ответы модели/ { part = "answers"; next }
        /^По моделям/ { part = "models"; next }
        /^Отдача/ { part = "output"; next }
        part == "answers" && /^  всего/ { answers = $NF }
        part == "cache" && /^  попаданий/ { hits = $NF }
        part == "models" && /^  [^ ]/ {
            name = $1; st = ""; an = ""
            for (i = 2; i <= NF; i++) {
                if ($i == "шагов")  st = $(i + 1)
                if ($i == "ответов") an = $(i + 1)
            }
            if (name != "<synthetic>" && st != "")
                models = models (models ? "; " : "") name " — шагов " st ", ответов " an
        }
        part == "output" && /^  коммитов за сутки/ { commits = $NF }
        part == "output" && /^  шагов на коммит/ { per_commit = $NF }
        END {
            printf "Расход за сутки (%s): шагов %s, ответов модели %s, повторно прочитано (дёшево) %s.\n",
                   day, steps, answers, hits
            if (models)  printf "По моделям: %s.\n", models
            if (commits) printf "Правок сохранено %s, шагов на правку %s.\n", commits, per_commit
        }
    ' "$1"
}

TOKENS_FILE=""
if [ -f "$TOKENS_REPORT" ]; then
    SUMMARY="$SUMMARY
$(tokens_vyzhimka "$TOKENS_REPORT")"
    # Имя вложения — с расширением .md (его слово 18.10): без него телеграм
    # отдаёт файл без типа, и владелец не может его открыть прямо в чате.
    TOKENS_FILE="${LOG_DIR}/расход-за-сутки.md"
    cp -f "$TOKENS_REPORT" "$TOKENS_FILE" 2>/dev/null || TOKENS_FILE="$TOKENS_REPORT"
elif [ -f "$TOKENS_SUMMARY" ]; then
    SUMMARY="$SUMMARY
$(head -n 3 "$TOKENS_SUMMARY")"
fi

# ── Обходы гейта пайплайна: честная дверь обязана быть ВИДНА ────────────────
# Ревью спеки 23.09 (I-2): спека утверждала «дверь видна на панели», а журнал
# обходов не читал НИКТО — ни панель, ни сводка. Дверь, которую видит только
# тот, кто в неё прошёл, — это не видимое решение, а тихий обход. Сводка
# называет число за сутки и причины: смена отвечает за каждую.
OBHODY="${LOG_DIR}/пайплайн-обходы.jsonl"
SLOVAR_TERMINOV=""
for cand in "$(dirname "$0")/../../scripts/language-level.py" "$(dirname "$0")/../scripts/language-level.py"; do
    [ -f "$cand" ] && { SLOVAR_TERMINOV="$cand"; break; }
done
if [ -f "$OBHODY" ]; then
    OBHODY_TEKST=$(python3 - "$OBHODY" "$SLOVAR_TERMINOV" <<'PYEOF' 2>/dev/null || true
import datetime, importlib.util, json, sys
вчера = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
сегодня = datetime.date.today().isoformat()
по_задачам = {}
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        for строка in fh:
            строка = строка.strip()
            if not строка:
                continue
            try:
                з = json.loads(строка)
            except ValueError:
                continue
            if str(з.get("ts", ""))[:10] in (вчера, сегодня):
                по_задачам.setdefault(з.get("задача", "-"), []).append(з.get("почему", ""))
except OSError:
    sys.exit()


# Причина — живой текст смены, и в нём бывают слова, которых уровень «простой» не
# допускает. Что считать таким словом, судит ГЛУБОКИЕ из language-level.py (тот
# же список, что у сторожа переписки); здесь только чем заменить — по ОСНОВЕ,
# падеж не учитывается. Слово без замены остаётся и видно замечанием сторожа.
ЗАМЕНА = {"пайплайн": "трубы", "гейт": "проверка", "коммит": "правка", "ротаци": "смена сессии",
          "репозитори": "хранилище", "конфиг": "настройки", "хук": "перехватчик",
          "демон": "служба", "кэш": "готовое", "бэкап": "копия", "дамп": "копия базы",
          "миграци": "перенос базы", "индекс": "указатель", "валидац": "проверка"}


def обиходно(текст):
    путь = sys.argv[2] if len(sys.argv) > 2 else ""
    if not путь:
        return текст
    спец = importlib.util.spec_from_file_location("уровень", путь)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)

    def заменить(м):
        слово = м.group(0).lower()
        return next((в for о, в in ЗАМЕНА.items() if слово.startswith(о)), м.group(0))
    return модуль.ГЛУБОКИЕ.sub(заменить, текст)


def по_слову(текст, предел=90):
    # Резать по знаку рвёт слово («не работа по спе»); рвём по пробелу и ставим «…».
    if len(текст) <= предел:
        return текст
    return текст[:предел].rsplit(" ", 1)[0].rstrip(" ,;:—-") + "…"


всего = sum(len(п) for п in по_задачам.values())
if всего:
    print(f"Обходов трубы за сутки: {всего} (задач {len(по_задачам)}).")
    for задача, почему in list(по_задачам.items())[:3]:
        главная = max(dict.fromkeys(почему), key=почему.count)
        print(f"  • {задача if задача != '-' else 'без задачи'} ×{len(почему)}: {по_слову(обиходно(главная))}")
    if len(по_задачам) > 3:
        print(f"  …и ещё задач: {len(по_задачам) - 3}")
PYEOF
)
    [ -n "$OBHODY_TEKST" ] && SUMMARY="$SUMMARY
$OBHODY_TEKST"
fi

# Придержанное лимитом подписки дверь канала пишет в журнал; без строки в
# сводке сколько вестей проглотило правило, владелец не видит.
HELD_LOG="${LOG_DIR}/придержано-лимитом.jsonl"
if [ -s "$HELD_LOG" ]; then
    HELD_TEKST=$(python3 - "$HELD_LOG" <<'PYEOF' 2>&1 || true
import json, os, sys
from datetime import datetime, timedelta
# Окно: скользящие 24 часа от момента прогона. Файл больше водораздела
# читается с хвоста: журнал растёт без уборщика, целиком его читать нельзя.
ВОДОРАЗДЕЛ = 16 * 1024 * 1024
try:
    сейчас = datetime.now().astimezone()
    порог = сейчас - timedelta(hours=24)
    размер = os.path.getsize(sys.argv[1])
    всего = без_досыла = 0
    with open(sys.argv[1], "rb") as файл:
        if размер > ВОДОРАЗДЕЛ:
            файл.seek(размер - ВОДОРАЗДЕЛ)
            файл.readline()  # обрезанная первая строка
        for сырая in файл:
            try:
                запись = json.loads(сырая.decode("utf-8", errors="replace"))
                when = datetime.fromisoformat(запись["ts"])
                if when.tzinfo is None:
                    when = when.astimezone()
            except (ValueError, KeyError, TypeError):
                continue
            if not порог <= when <= сейчас:
                continue
            всего += 1
            if запись.get("досыл") is False:
                без_досыла += 1
    хвост = f" (журнал {размер // 1048576} МиБ, считан хвост {ВОДОРАЗДЕЛ // 1048576} МиБ)" if размер > ВОДОРАЗДЕЛ else ""
    if всего or хвост:
        print(f"придержано лимитом за сутки {всего}, из них без досыла {без_досыла}{хвост}")
except Exception:
    print("придержано: журнал не прочитан")
PYEOF
)
    [ -n "$HELD_TEKST" ] && SUMMARY="$SUMMARY
$HELD_TEKST"
fi

say "$SUMMARY"
[ -n "$TOKENS_FILE" ] && say "$(cat "$TOKENS_FILE")"
say "текст сводки: $(LC_ALL=C.UTF-8 bash -c 'printf %s "${#1}"' _ "$SUMMARY") знаков${TOKENS_FILE:+, вложение: $TOKENS_FILE}"

# Самотест не ходит в сеть: доставка доказывается на живом при установке.
if [ "${HEARTBEAT_DRY_SEND:-0}" = 1 ]; then
    say "(HEARTBEAT_DRY_SEND=1 — отправка пропущена)"
    [ -n "$TOKENS_FILE" ] && say "(вложение: $TOKENS_FILE)"
    remember_guard_size
    exit 0
fi

# Смены может не быть, а карточка — висеть или не лечь: тогда о падениях говорит сама сводка.
sync_guard_task() {
    local open=""
    if [ "$GUARD_FELL" = 0 ]; then
        alert_task --resolve heartbeat-watch:guard-fell
        return 0
    fi
    open=$(python3 "$PROJECT_DIR/scripts/alert-task.py" --open </dev/null 2>/dev/null || true)
    alert_task --key heartbeat-watch:guard-fell --title "Сторож команд падал" \
        --text "сторож команд падал $GUARD_FELL раз с прошлой сводки — смотреть $GUARD_LOG"
    case "$ALERT_RC" in
        0|4) ;;  # 4 — ждёт в очереди писателя
        *) summary_warn "сторож команд падал $GUARD_FELL раз, а карточка смене не завелась"; return 0 ;;
    esac
    [[ $'\n'"$open" != *$'\n'heartbeat-watch:guard-fell$'\t'* ]] \
        || summary_warn "сторож команд падал $GUARD_FELL раз, а карточка смены о прошлых падениях ещё открыта"
}

# ── задачи модели: мёртвый демон — карточка, живой гасит свою ───────────────
# Сводка у владельца одна, а ключей несколько, поэтому писатель зовётся прямо:
# дверь берёт один --task на весть. При массовом падении (≥ ALERT_MASS_MIN)
# карточка одна на всех — 27 карточек про одно событие заглушили бы очередь.
sync_tasks() {
    local i name mass_min="${ALERT_MASS_MIN:-3}"
    sync_guard_task
    if [ "$DEAD_N" -ge "$mass_min" ]; then
        alert_task --key heartbeat-watch:mass --title "${SUMMARY%%$'\n'*}" --text "$SUMMARY"
    else
        alert_task --resolve heartbeat-watch:mass
        for i in "${!DEAD_NAMES[@]}"; do
            alert_task --key "heartbeat-watch:dead:$(dead_slug "${DEAD_NAMES[$i]}")" \
                --title "Демон ${DEAD_NAMES[$i]} мёртв" --text "${DEAD_LINES[$i]}"
        done
    fi
    for name in "${ALIVE_NAMES[@]}"; do
        alert_task --resolve "heartbeat-watch:dead:$(dead_slug "$name")"
    done
    # Демон убран из таблицы периодов — его метку никто не поставит и не
    # проверит, карточка «мёртв» повисла бы навсегда. Гасим открытые
    # heartbeat-watch:dead:* с именами вне таблицы; чужие ключи не трогаем.
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    local known=" " key
    for entry in $HEARTBEAT_PERIODS; do known+="heartbeat-watch:dead:$(dead_slug "${entry%%:*}") "; done
    while IFS=$'\t' read -r key _; do
        case "$key" in heartbeat-watch:dead:*) ;; *) continue ;; esac
        [[ "$known" == *" $key "* ]] || alert_task --resolve "$key"
    done < <(python3 "$PROJECT_DIR/scripts/alert-task.py" --open </dev/null 2>/dev/null || true)
}
sync_tasks

if tg_deliver; then
    say "сводка доставлена (ok:true)"
    if [ -n "$TOKENS_FILE" ]; then
        HARNESS_SENDER=harness/demons/heartbeat-watch.sh "$PROJECT_DIR/scripts/tg_send.sh" --file "$TOKENS_FILE" \
            --caption "Расход токенов за прошедшие сутки — подробный отчёт" --вид отчёт \
            || say "отчёт расхода вложением НЕ доставлен — сводка ушла без него"
    fi
    remember_guard_size
else
    # Недоставленная сводка = сторож молчит = сторож мёртв. Метку не ставим,
    # выходим с ошибкой — след остаётся хотя бы в логе cron.
    say "сводка НЕ доставлена — считаю прогон ПРОВАЛЕННЫМ"
    exit 1
fi

touch "$HEARTBEAT_DIR/heartbeat-watch"
