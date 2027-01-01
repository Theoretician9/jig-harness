#!/usr/bin/env bash
#
# tokens-collector.sh — учёт расхода токенов по транскриптам Claude Code.
#
# Что держит: видимость расхода (Б-5 ревью 09.08.2026): владелец платит за
# токены, а до этого демона расход не мерил никто. Раз в пять минут демон обходит
# JSONL-транскрипты сессий /home/$AGENT_USER/.claude/projects/*/*.jsonl
# ИНКРЕМЕНТАЛЬНО — курсор лежит JSON-ом в $LOG_DIR/tokens.cursor (запись
# атомарная: tmp + os.replace): {"files": {путь: {"pos": байты, "seen":
# [пары]}}, "recent": [пары]}; записи файлов, исчезнувших с диска, вычищаются
# при прогоне (П-17). Из новых строк берутся usage
# (input/output/cache_creation/cache_read) и model; ts события — из поля
# timestamp строки транскрипта (момент расхода), fallback — время прогона.
#
# Дедуп (П-3): стриминговый транскрипт пишет ОДИН ответ ассистента несколькими
# строками с одинаковым message.usage — без дедупа расход завышается кратно.
# Ключ — пара message.id + requestId; виденные пары живут в курсоре: у файлов,
# чей курсор не в конце, — пофайлово, у дочитанных — последние 500 пар в общем
# окне "recent" (множество не растёт вечно). Дубль — пропуск со счётчиком
# «дублей пропущено: K». Строка без message.id не дедупится — ключа нет.
#
# События уходят в ПОМЕСЯЧНЫЙ файл $LOG_DIR/tokens-YYYY-MM.jsonl (П-4:
# один вечный tokens.jsonl рос без предела и сканировался целиком ежечасно);
# символлинк $LOG_DIR/tokens.jsonl указывает на файл текущего месяца, прошлые
# месяцы лежат рядом в $LOG_DIR как tokens-YYYY-MM.jsonl. Формат события:
#   {"ts","session","model","in","out","cache_w","cache_r"}
# после прохода пересчитывается суточный итог ТОЛЬКО по файлу текущего
# месяца — ОДНА строка в $LOG_DIR/tokens-daily.summary, её включает в
# утреннюю сводку heartbeat-watch (Д-4в) как есть. Рядом кладётся подробный
# отчёт $LOG_DIR/tokens-daily.report (13.08.2026, запрос владельца): среднее
# на вопрос «почему кэш такой большой» не отвечает — одинаковое среднее дают
# и ровные шаги, и десяток гигантских среди мелочи. В отчёте распределение
# контекста (медиана, 90-й и 95-й процентили, максимум), доля попаданий кэша
# и сверка баланса «контекст × шаги ≈ фактически прошло»: разойдись она —
# врёт счётчик шагов или суточная выборка, и остальным числам верить нельзя.
#
# Поле model — с первого дня: заготовка мультимодельности. Когда моделей
# станет больше одной, разрез «по моделям» уже будет в данных, а не начнётся
# с нуля задним числом.
#
# Битая строка транскрипта пропускается со счётчиком, не валит прогон:
# транскрипт пишет чужой процесс, его формат — не наш контракт. Строка без
# usage (ход пользователя и т.п.) — не битая, просто не про токены.
#
# Чем доказывается: `bash tokens-collector.sh --selftest` — фейковые
# транскрипты: 3 строки с usage + 1 битая дают 3 события; стриминговый файл
# (3 строки с одинаковыми message.id+requestId) даёт ОДНО событие и «дублей
# пропущено: 2»; итог верен; повторный прогон не дублирует (курсор);
# исчезнувший файл вычищается из курсора.
#
# Запуск: cron, раз в пять минут, от имени $AGENT_USER (01-SPEC §9).
set -euo pipefail

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"

# ── самотест: фейковый транскрипт во временном каталоге ─────────────────────
if [ "${1:-}" = "--selftest" ]; then
    # Самотест сам создаёт своё условие: PROJECT_DIR от запускающего (gates.sh)
    # перебил бы временный конфиг и подсунул живую карту/репозиторий.
    unset PROJECT_DIR
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    mkdir -p "$T/hb" "$T/log" "$T/tr/-home-agent-proj"
    cat > "$T/install.conf" <<EOF
AGENT_USER="no-such-user-selftest"
HEARTBEAT_DIR="$T/hb"
LOG_DIR="$T/log"
EOF
    : > "$T/harness.conf"
    # Даты набора и обоих прогонов — ОДНА И ТА ЖЕ явная дата, а не «сегодня»
    # запускающего: иначе исход пробы зависит от часа суток (пункт 13).
    # Берём дату по UTC: моменты в наборе записаны с суффиксом «Z».
    # Дата ФИКСИРОВАНА, а не «сегодня». Улика 12.09.2026, 01:51 местного:
    # дата бралась по UTC (11.09), события строились с ней, а сбор считал сутки
    # по часам владельца (12.09) — и в итог попадало одно событие из четырёх.
    # Самотест краснел каждую ночь с 19:00 UTC до полуночи и был зелёным днём:
    # дефект ТЕСТА, выглядевший как дефект прибора. Тест, зависящий от времени
    # своего запуска, проверяет часы, а не прибор.
    TODAY="2026-06-15"
    export TOKENS_TODAY="$TODAY"
    # Гейты за сутки: два прогона, один красный. Третья запись — вчерашняя:
    # без отсечки по дате отчёт считал бы всю историю журнала суточной.
    printf '%s\n' \
        "{\"ts\":\"${TODAY}T09:00:00+00:00\",\"gate\":\"pre-commit\",\"verdict\":\"pass\"}" \
        "{\"ts\":\"${TODAY}T09:30:00+00:00\",\"gate\":\"pre-commit\",\"verdict\":\"fail\"}" \
        "{\"ts\":\"2000-01-01T00:00:00+00:00\",\"gate\":\"pre-commit\",\"verdict\":\"fail\"}" \
        > "$T/log/gates.jsonl"
    # Месяц — из фиксированной даты событий, а не из «сейчас»: иначе прибор
    # пишет в файл месяца события, а тест ищет файл текущего месяца.
    MONTH="${TODAY%-*}"
    EVENTS="$T/log/tokens-$MONTH.jsonl"
    # 3 строки с usage (две модели), 1 строка без usage, 1 битая.
    # У КАЖДОГО события свой timestamp. Без него прибор берёт дату из «сейчас»,
    # и набор оказывался привязан ко дню запуска: с фиксированной датой события
    # без метки уезжали в чужие сутки, а с «сегодня» ломался зеркальный прогон
    # в UTC. Проверка, исход которой зависит от часа запуска, не проверка.
    cat > "$T/tr/-home-agent-proj/sess-0001.jsonl" <<EOF
{"type":"assistant","timestamp":"${TODAY}T09:00:00.000Z","sessionId":"sess-0001","message":{"model":"claude-opus-4","usage":{"input_tokens":100,"output_tokens":10,"cache_creation_input_tokens":5,"cache_read_input_tokens":50}}}
{"type":"user","sessionId":"sess-0001","message":{"role":"user","content":"строка без usage — не событие и не битая"}}
{"type":"assistant","timestamp":"${TODAY}T09:01:00.000Z","sessionId":"sess-0001","message":{"model":"claude-opus-4","usage":{"input_tokens":200,"output_tokens":20,"cache_read_input_tokens":100}}}
это не JSON — битая строка, демон обязан пропустить её со счётчиком
{"type":"assistant","timestamp":"${TODAY}T09:02:00.000Z","sessionId":"sess-0001","message":{"model":"claude-sonnet-4","usage":{"input_tokens":50,"output_tokens":5}}}
EOF
    # П-3: стриминг — ТРИ строки одного ответа с одинаковыми message.id +
    # requestId и одинаковым usage; событие обязано получиться ОДНО.
    cat > "$T/tr/-home-agent-proj/sess-0002.jsonl" <<EOF
{"type":"assistant","timestamp":"${TODAY}T10:00:00.000Z","requestId":"req_001","sessionId":"sess-0002","message":{"id":"msg_001","model":"claude-opus-4","usage":{"input_tokens":7,"output_tokens":3}}}
{"type":"assistant","timestamp":"${TODAY}T10:00:01.000Z","requestId":"req_001","sessionId":"sess-0002","message":{"id":"msg_001","model":"claude-opus-4","usage":{"input_tokens":7,"output_tokens":3}}}
{"type":"assistant","timestamp":"${TODAY}T10:00:02.000Z","requestId":"req_001","sessionId":"sess-0002","message":{"id":"msg_001","model":"claude-opus-4","usage":{"input_tokens":7,"output_tokens":3}}}
EOF
    # Событие в 20:00 UTC: для владельца в UTC+5 это уже 01:00 СЛЕДУЮЩЕГО дня.
    # Пока сервер стоял в UTC, сравнение UTC-строки с локальной датой совпадало
    # случайно; после перевода сервера в пояс владельца (12.08.2026) такие
    # события уезжали в чужие сутки. Ниже итог считается дважды — в UTC+5 и в
    # UTC — на ОДНИХ И ТЕХ ЖЕ данных.
    cat > "$T/tr/-home-agent-proj/sess-0003.jsonl" <<EOF
{"type":"assistant","timestamp":"${TODAY}T20:00:00.000Z","requestId":"req_009","sessionId":"sess-0003","message":{"id":"msg_009","model":"claude-opus-4","usage":{"input_tokens":1000,"output_tokens":0,"cache_creation_input_tokens":11}}}
EOF
    # Прибор шага: два ответа с инструментами — один дробит (1 вызов), второй
    # собирает (3 вызова). БОЛЬНОЙ СЛУЧАЙ в знаменателе: ответы БЕЗ инструментов
    # (их выше четыре) в долю попасть не должны — иначе она мерила бы
    # разговорчивость, а не дробление. Расход нулевой, чтобы суточные суммы
    # выше остались прежними: прибор проверяется отдельно от арифметики.
    cat > "$T/tr/-home-agent-proj/sess-0004.jsonl" <<EOF
{"type":"assistant","timestamp":"${TODAY}T10:30:00.000Z","requestId":"req_010","sessionId":"sess-0004","message":{"id":"msg_010","model":"claude-opus-4","content":[{"type":"tool_use","name":"Bash"}],"usage":{"input_tokens":0,"output_tokens":0}}}
{"type":"assistant","timestamp":"${TODAY}T10:31:00.000Z","requestId":"req_011","sessionId":"sess-0004","message":{"id":"msg_011","model":"claude-opus-4","content":[{"type":"text","text":"собираю три проверки в один шаг"},{"type":"tool_use","name":"Bash"},{"type":"tool_use","name":"Read"},{"type":"tool_use","name":"Grep"}],"usage":{"input_tokens":0,"output_tokens":0}}}
EOF
    # Виды работ (01.10.2026): два журнала, и в каждом есть запись ЧУЖИХ суток —
    # без отсечки по дате отчёт приписал бы модели всю историю журнала.
    printf '%s\n' \
        "{\"ts\":\"${TODAY}T09:10:00Z\",\"skill\":\"harness-code-review\",\"источник\":\"хук\"}" \
        "{\"ts\":\"${TODAY}T09:20:00Z\",\"skill\":\"harness-code-review\",\"источник\":\"хук\"}" \
        "{\"ts\":\"${TODAY}T09:30:00Z\",\"skill\":\"plan-writing\",\"источник\":\"хук\"}" \
        "{\"ts\":\"2000-01-01T00:00:00Z\",\"skill\":\"чужие-сутки\",\"источник\":\"хук\"}" \
        > "$T/log/skills.jsonl"
    # «время» в журнале вызовов — epoch, и местная дата его обязана совпасть с
    # TODAY в поясе прогона (UTC+5), а не в UTC: иначе проба мерила бы часы.
    WHEN_EPOCH=$(TZ=Etc/GMT-5 date -d "${TODAY} 12:00:00" +%s)
    printf '%s\n' \
        "{\"время\":${WHEN_EPOCH},\"зачем\":\"о-чём-сообщение-владельца\",\"модель\":\"sonnet\"}" \
        "{\"время\":${WHEN_EPOCH},\"зачем\":\"о-чём-сообщение-владельца\",\"модель\":\"sonnet\"}" \
        "{\"время\":946684800,\"зачем\":\"чужие-сутки\",\"модель\":\"sonnet\"}" \
        > "$T/log/модель-вызовы.jsonl"
    # bash "$0", не "$0": после scp с Windows exec-бита может не быть (П-5).
    OUT=$(TZ=Etc/GMT-5 TOKENS_TODAY="$TODAY" INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
          TOKENS_TRANSCRIPTS_DIR="$T/tr" bash "$0") \
        || { echo "САМОТЕСТ ПРОВАЛЕН: первый прогон упал"; echo "$OUT"; exit 1; }
    N=$(wc -l < "$EVENTS" | tr -d ' ')
    [ "$N" = 7 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: событий в tokens-$MONTH.jsonl $N, ждали 7 (3 + 1 из стриминга + 1 ночное + 2 с инструментами)"; exit 1; }
    [ -L "$T/log/tokens.jsonl" ] && [ "$(readlink "$T/log/tokens.jsonl")" = "tokens-$MONTH.jsonl" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: tokens.jsonl не символлинк на файл текущего месяца (П-4)"; exit 1; }
    echo "$OUT" | grep -q 'битых строк пропущено: 1' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: битая строка не посчитана"; echo "$OUT"; exit 1; }
    echo "$OUT" | grep -q 'дублей пропущено: 2' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: стриминговые дубли не пропущены со счётчиком (П-3)"; echo "$OUT"; exit 1; }
    # П-17: ts события — из поля timestamp строки транскрипта
    grep -q "${TODAY}T10:00:00" "$EVENTS" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: ts события не взят из timestamp транскрипта (П-17)"; exit 1; }
    # итог: вх 100+200+50+7, вых 10+20+5+3, кэш-чтение 50+100
    # БОЛЬНОЙ СЛУЧАЙ: в поясе владельца (UTC+5) событие 20:00Z принадлежит
    # СЛЕДУЮЩИМ суткам — его 1000 входных в сегодняшний итог попасть не должны.
    grep -q 'токены за сутки: вх 357 · вых 38 · кэш-запись 5 · кэш-чтение 150' "$T/log/tokens-daily.summary" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: суточный итог в поясе UTC+5 неверен:"; cat "$T/log/tokens-daily.summary"; exit 1; }
    grep -q 'claude-sonnet-4' "$T/log/tokens-daily.summary" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: разреза по моделям нет в итоге"; exit 1; }
    [ "$(wc -l < "$T/log/tokens-daily.summary" | tr -d ' ')" = 2 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: итог не двумя строками (расход + прибор шага)"; exit 1; }
    # Прибор шага. Знаменатель — только шаги С инструментами (их 2 из шести
    # сегодняшних), доля одиночных — 1 из 2. Возьми знаменателем все события,
    # и та же картина показала бы 16% — беда выглядела бы вшестеро меньше.
    grep -q 'с одним вызовом 50% (из 2)' "$T/log/tokens-daily.summary" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: доля шагов с одним вызовом неверна:"; cat "$T/log/tokens-daily.summary"; exit 1; }
    grep -q 'шагов 6 · контекст на шаг 85' "$T/log/tokens-daily.summary" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: шаги и контекст на шаг неверны:"; cat "$T/log/tokens-daily.summary"; exit 1; }
    # Подробный отчёт. БОЛЬНОЙ СЛУЧАЙ уже в данных: шаги нарочно неровные
    # (0, 0, 7, 50, 155, 300), и среднее 85 говорит о них неправду в обе
    # стороны. Отчёт обязан показать и медиану 7, и максимум 300 — иначе он
    # не прибор, а то же среднее в новой рамке.
    REPORT="$T/log/tokens-daily.report"
    [ -f "$REPORT" ] || { echo "САМОТЕСТ ПРОВАЛЕН: tokens-daily.report не создан"; exit 1; }
    grep -q 'медиана                   7$' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: медиана в отчёте неверна:"; cat "$REPORT"; exit 1; }
    grep -q 'максимум                  300$' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: максимум в отчёте неверен:"; cat "$REPORT"; exit 1; }
    # 90-й процентиль ловит метод счёта: ближайший ранг даёт 300, а срез с
    # округлением вниз — 155. Без этой строки подмена метода прошла бы молча
    # (проверено: медиана на этих данных у обоих методов одна и та же).
    grep -q '90-й процентиль           300$' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: 90-й процентиль в отчёте неверен:"; cat "$REPORT"; exit 1; }
    # Доля попаданий кэша: 150 прочитано из 512 всего контекста. Здесь она
    # низкая — на живом сервере она около 99%, и разница между этими двумя
    # картинами и есть ответ на вопрос «почему кэш такой большой».
    grep -q 'попаданий                 29,3%' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: доля попаданий кэша неверна:"; cat "$REPORT"; exit 1; }
    # Машинный файл: те же числа потребителям кодом. Сверяется с отчётом
    # величинами, а не наличием, — иначе он мог бы разойтись с ним молча.
    MACHINE="$T/log/tokens-daily.json"
    [ -f "$MACHINE" ] || { echo "САМОТЕСТ ПРОВАЛЕН: tokens-daily.json не создан"; exit 1; }
    python3 - "$MACHINE" <<'PROVERKA' || exit 1
import json, sys
числа = json.load(open(sys.argv[1], encoding="utf-8"))
ждали = {"шагов": 6, "с вызовом инструмента": 2, "вызовов на шаг": 2.0,
         "доля одиночных шагов": 0.5, "контекст на шаг": 85,
         "медиана контекста": 7, "90-й процентиль": 300, "95-й процентиль": 300,
         "максимум контекста": 300, "кэш прочитано": 150, "кэш записано": 5,
         "свежий вход": 357, "контекст всего": 512,
         "доля попаданий кэша": 0.293, "ответов всего": 38,
         "ответов на шаг": 6, "прогонов гейтов": 2, "красных гейтов": 1,
         "дата": "2026-06-15"}
разошлись = {к: (в, числа.get(к)) for к, в in ждали.items() if числа.get(к) != в}
if разошлись:
    print(f"САМОТЕСТ ПРОВАЛЕН: машинный отчёт разошёлся (ждали, вышло): {разошлись}")
    sys.exit(1)
PROVERKA
    # Права: панель работает под своим пользователем и читает этот файл.
    [ "$(stat -c '%a' "$MACHINE")" = "644" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: tokens-daily.json не читается панелью: $(stat -c '%a' "$MACHINE")"; exit 1; }
    # Сверка баланса: 85 × 6 = 510 при фактических 512 (потеря на целочисленном
    # среднем). Разойдись эти числа сильно — врёт счётчик шагов или выборка.
    grep -q 'Сверка: 85 × 6 шагов = 510; фактически прошло 512' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: строка сверки неверна:"; cat "$REPORT"; exit 1; }
    # Разрез по моделям с видами работ (01.10.2026, запрос владельца).
    # Модель смены — opus-4: шагов у неё больше всех, и работы смены приписаны ей.
    grep -q '^По моделям$' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: блока «По моделям» в отчёте нет"; cat "$REPORT"; exit 1; }
    grep -q 'работы смены (журнал скилов): harness-code-review 2, plan-writing 1' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: виды работ смены неверны (чужие сутки не отсечены?):"; cat "$REPORT"; exit 1; }
    # БОЛЬНОЙ СЛУЧАЙ: записи «чужие-сутки» есть в ОБОИХ журналах, и приписаться
    # они не имеют права — иначе отчёт мерил бы историю, а не сутки.
    grep -q 'чужие-сутки' "$REPORT" \
        && { echo "САМОТЕСТ ПРОВАЛЕН: вид работ из чужих суток попал в суточный отчёт"; cat "$REPORT"; exit 1; }
    # Демоны: модель названа коротко («sonnet»), а в отчёте строка полного имени
    # («claude-sonnet-4») — привязка по вхождению подстроки.
    grep -q 'работы демонов («зачем»): о-чём-сообщение-владельца 2' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: виды работ демонов не приписаны модели по вхождению имени:"; cat "$REPORT"; exit 1; }
    grep -qE '^  claude-opus-4 +шагов 5 · ответов 33 · кэш-чтение 150$' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: числа модели в разрезе неверны:"; cat "$REPORT"; exit 1; }
    grep -q 'прогонов гейтов           2, красных 1' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: гейты за сутки посчитаны неверно (вчерашняя запись не отсечена?):"; cat "$REPORT"; exit 1; }
    # PROJECT_DIR в конфиге самотеста нет — репозитория не существует, и отдача
    # обязана честно показать прочерк. Ноль здесь читался бы как «за сутки не
    # сделано ни одного коммита», а это разные утверждения.
    grep -q 'коммитов за сутки         —' "$REPORT" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: без репозитория коммиты обязаны быть прочерком:"; cat "$REPORT"; exit 1; }
    # ЗЕРКАЛЬНО: те же данные в поясе UTC — событие 20:00Z принадлежит сегодня,
    # и вход вырастает ровно на его 1000. Один и тот же файл событий, разный
    # пояс — значит сутки считаются по часам владельца, а не по строке UTC.
    TZ=Etc/UTC TOKENS_TODAY="$TODAY" INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
        TOKENS_TRANSCRIPTS_DIR="$T/tr" bash "$0" >/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: прогон в поясе UTC упал"; exit 1; }
    grep -q 'токены за сутки: вх 1357 · вых 38 · кэш-запись 16 · кэш-чтение 150' "$T/log/tokens-daily.summary" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: в поясе UTC ночное событие обязано попасть в сутки:"; cat "$T/log/tokens-daily.summary"; exit 1; }

    # повторный прогон без новых строк — курсор обязан не дать дублей
    TZ=Etc/GMT-5 TOKENS_TODAY="$TODAY" INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
        TOKENS_TRANSCRIPTS_DIR="$T/tr" bash "$0" >/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: повторный прогон упал"; exit 1; }
    N2=$(wc -l < "$EVENTS" | tr -d ' ')
    [ "$N2" = 7 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: повторный прогон надул события до $N2 — курсор не работает"; exit 1; }
    # П-17: файл исчез с диска → его запись вычищается из курсора
    rm "$T/tr/-home-agent-proj/sess-0002.jsonl"
    INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
        TOKENS_TRANSCRIPTS_DIR="$T/tr" bash "$0" >/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: прогон после удаления файла упал"; exit 1; }
    if grep -q 'sess-0002' "$T/log/tokens.cursor"; then
        echo "САМОТЕСТ ПРОВАЛЕН: запись исчезнувшего файла не вычищена из курсора (П-17)"; exit 1
    fi
    # ── Разрез «По шагам» (18.10.2026): СВОЯ площадка, чтобы числа выше не
    # сдвинулись. Одна смена S1 с двумя шагами, помощники в subagents/, вторая
    # смена S2 без единого шага.
    S2="$T/s2"
    mkdir -p "$S2/hb" "$S2/log" "$S2/tr/-home-agent-proj/S1/subagents"
    cat > "$S2/install.conf" <<CONF
AGENT_USER="no-such-user-selftest"
HEARTBEAT_DIR="$S2/hb"
LOG_DIR="$S2/log"
CONF
    : > "$S2/harness.conf"
    # БОЛЬНЫЕ СЛУЧАИ журнала: запись ЧУЖИХ суток той же смены (иначе она взяла бы
    # утренний ответ 08:30), запись ЧУЖОЙ смены, и рукописная запись в 10:00
    # (украла бы ответ 10:30 у шага spec-x).
    printf '%s\n' \
        "{\"ts\":\"2000-01-01T00:00:00Z\",\"skill\":\"чужие-сутки\",\"источник\":\"хук\",\"сессия\":\"S1\"}" \
        "{\"ts\":\"${TODAY}T08:00:00Z\",\"skill\":\"чужая-смена\",\"источник\":\"хук\",\"сессия\":\"S9\"}" \
        "{\"ts\":\"${TODAY}T09:00:00Z\",\"skill\":\"spec-x\",\"источник\":\"хук\",\"сессия\":\"S1\"}" \
        "{\"ts\":\"${TODAY}T10:00:00Z\",\"skill\":\"рукописный\",\"источник\":\"руками\",\"сессия\":\"S1\"}" \
        "{\"ts\":\"${TODAY}T11:00:00Z\",\"skill\":\"code-y\",\"источник\":\"хук\",\"сессия\":\"S1\"}" \
        > "$S2/log/skills.jsonl"
    cat > "$S2/tr/-home-agent-proj/S1.jsonl" <<EOF2
{"type":"assistant","timestamp":"${TODAY}T08:30:00.000Z","sessionId":"S1","message":{"model":"claude-opus-9","usage":{"input_tokens":10,"output_tokens":1,"cache_read_input_tokens":100}}}
{"type":"assistant","timestamp":"${TODAY}T10:30:00.000Z","sessionId":"S1","message":{"model":"claude-opus-9","usage":{"input_tokens":10,"output_tokens":2,"cache_read_input_tokens":200}}}
{"type":"assistant","timestamp":"${TODAY}T11:30:00.000Z","sessionId":"S1","message":{"model":"claude-opus-9","usage":{"input_tokens":10,"output_tokens":4,"cache_read_input_tokens":400}}}
EOF2
    cat > "$S2/tr/-home-agent-proj/S1/subagents/agent-a.jsonl" <<EOF2
{"type":"assistant","isSidechain":true,"timestamp":"${TODAY}T11:40:00.000Z","sessionId":"S1","message":{"model":"claude-sonnet-9","usage":{"input_tokens":10,"output_tokens":8,"cache_read_input_tokens":800}}}
{"type":"assistant","isSidechain":true,"timestamp":"${TODAY}T08:10:00.000Z","sessionId":"S1","message":{"model":"claude-haiku-9","usage":{"input_tokens":10,"output_tokens":16,"cache_read_input_tokens":1600}}}
EOF2
    cat > "$S2/tr/-home-agent-proj/S2.jsonl" <<EOF2
{"type":"assistant","timestamp":"${TODAY}T12:00:00.000Z","sessionId":"S2","message":{"model":"claude-opus-9","usage":{"input_tokens":10,"output_tokens":32,"cache_read_input_tokens":3200}}}
EOF2
    TZ=Etc/UTC TOKENS_TODAY="$TODAY" INSTALL_CONF="$S2/install.conf" HARNESS_CONF="$S2/harness.conf" \
        TOKENS_TRANSCRIPTS_DIR="$S2/tr" bash "$0" >/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: прогон площадки «По шагам» упал"; exit 1; }
    R2="$S2/log/tokens-daily.report"
    grep -q '^По шагам$' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: раздела «По шагам» в отчёте нет"; cat "$R2"; exit 1; }
    # Роли: смена — opus-9 (S1: 3 шага, S2: 1), помощники — sonnet-9 и haiku-9.
    grep -q '^  основная сессия (смена): claude-opus-9 — шагов 4 · вх 40 · вых 39 ' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: строка основной сессии неверна (помощник вошёл в смену?):"; cat "$R2"; exit 1; }
    grep -q '^  помощники: claude-haiku-9 — шагов 1 · вх 10 · вых 16 .*; claude-sonnet-9 — шагов 1 · вх 10 · вых 8 ' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: строка помощников неверна:"; cat "$R2"; exit 1; }
    # Шаг от своей записи до следующей ТОЙ ЖЕ смены; помощник идёт под шагом смены.
    grep -qE '^  spec-x \(смена\) +claude-opus-9 +шагов 1 · ответов 2 · кэш-чтение 200$' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: ответ 10:30 не приписан шагу spec-x (рукописная запись украла?):"; cat "$R2"; exit 1; }
    grep -qE '^  code-y \(смена\) +claude-opus-9 +шагов 1 · ответов 4 ' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: ответ 11:30 не приписан шагу code-y:"; cat "$R2"; exit 1; }
    grep -qE '^  code-y \(помощник\) +claude-sonnet-9 +шагов 1 · ответов 8 ' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: помощник не приписан шагу смены code-y:"; cat "$R2"; exit 1; }
    # БОЛЬНОЙ: шаг из ЧУЖИХ суток и из ЧУЖОЙ смены не приписан никому.
    sed -n '/^По шагам$/,$p' "$R2" | grep -qE 'чужие-сутки|чужая-смена|рукописный' \
        && { echo "САМОТЕСТ ПРОВАЛЕН: шаг чужих суток, чужой смены или рукописный попал в разрез"; cat "$R2"; exit 1; }
    grep -qE '^  основная сессия +claude-opus-9 +шагов 2 · ответов 33 ' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: ответы смены вне шагов (08:30 и смена S2) потеряны:"; cat "$R2"; exit 1; }
    grep -qE '^  помощник без шага +claude-haiku-9 +шагов 1 · ответов 16 ' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: помощник вне шагов потерян:"; cat "$R2"; exit 1; }
    # БОЛЬНОЙ: токены вне шагов не потеряны — сумма строк равна суткам.
    grep -q 'вне шагов: шагов 3 · ответов 49 ' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: итог «вне шагов» неверен:"; cat "$R2"; exit 1; }
    grep -q 'по строкам шагов 6, за сутки 6 — сошлось' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: сумма раздела «По шагам» не равна суткам:"; cat "$R2"; exit 1; }
    # Выжимка сводки читает строки под «По моделям» — раздел шагов стоит ПОСЛЕ «Отдача».
    awk '/^По шагам$/{s=NR} /^Отдача$/{o=NR} END{exit !(s>o && o>0)}' "$R2" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: «По шагам» стоит до «Отдача» — выжимка сводки примет шаги за модели"; cat "$R2"; exit 1; }
    # Метка помощника только у помощников: события смены не меняют вид.
    [ "$(grep -c '"side": true' "$S2/log/tokens-2026-06.jsonl")" = 2 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: метка side стоит не на двух событиях помощников"; exit 1; }

    # ── Выход по ПОСЛЕДНЕЙ строке ответа: СВОЯ площадка. Стриминг пишет ответ
    # строками с РАСТУЩИМ output_tokens; первая строка частичная. Первая дала
    # бы 5, сумма строк — 345, верно — 300. Два других ответа — свои события.
    S3="$T/s3"
    mkdir -p "$S3/hb" "$S3/log" "$S3/tr/-home-agent-proj"
    printf 'AGENT_USER="no-such-user-selftest"\nHEARTBEAT_DIR="%s/hb"\nLOG_DIR="%s/log"\n' "$S3" "$S3" > "$S3/install.conf"
    : > "$S3/harness.conf"
    cat > "$S3/tr/-home-agent-proj/S3.jsonl" <<EOF3
{"type":"assistant","timestamp":"${TODAY}T09:00:00.000Z","requestId":"req_A","sessionId":"S3","message":{"id":"msg_A","model":"claude-opus-9","usage":{"input_tokens":1,"output_tokens":5,"cache_read_input_tokens":100}}}
{"type":"assistant","timestamp":"${TODAY}T09:00:01.000Z","requestId":"req_A","sessionId":"S3","message":{"id":"msg_A","model":"claude-opus-9","usage":{"input_tokens":1,"output_tokens":40,"cache_read_input_tokens":100}}}
{"type":"assistant","timestamp":"${TODAY}T09:00:02.000Z","requestId":"req_A","sessionId":"S3","message":{"id":"msg_A","model":"claude-opus-9","usage":{"input_tokens":1,"output_tokens":300,"cache_read_input_tokens":100}}}
{"type":"assistant","timestamp":"${TODAY}T09:01:00.000Z","requestId":"req_B","sessionId":"S3","message":{"id":"msg_B","model":"claude-opus-9","usage":{"input_tokens":1,"output_tokens":7}}}
{"type":"assistant","timestamp":"${TODAY}T09:02:00.000Z","requestId":"req_C","sessionId":"S3","message":{"id":"msg_C","model":"claude-opus-9","usage":{"input_tokens":1,"output_tokens":11}}}
EOF3
    TZ=Etc/UTC TOKENS_TODAY="$TODAY" INSTALL_CONF="$S3/install.conf" HARNESS_CONF="$S3/harness.conf" \
        TOKENS_TRANSCRIPTS_DIR="$S3/tr" bash "$0" >/dev/null \
        || { echo "САМОТЕСТ ПРОВАЛЕН: прогон площадки «последняя строка» упал"; exit 1; }
    OUTS=$(python3 -c 'import json,sys; print(" ".join(str(json.loads(l)["out"]) for l in open(sys.argv[1])))' "$S3/log/tokens-$MONTH.jsonl")
    [ "$OUTS" = "300 7 11" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: выход по ответам «$OUTS», ждали «300 7 11» (5 — первая строка, 345 — сумма строк)"; exit 1; }

    [ -f "$T/hb/tokens-collector" ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: метка heartbeat не поставлена"; exit 1; }
    echo "САМОТЕСТ ПРОЙДЕН: 7 событий (битая посчитана, 2 стриминговых дубля пропущены), ts из транскрипта,"
    echo "сутки по часам владельца (одни данные, пояса UTC+5 и UTC дают разный итог), кэш-запись в сводке,"
    echo "прибор шага (шагов 6, контекст на шаг 85, одиночных 50% — знаменатель только по шагам с вызовами),"
    echo "подробный отчёт (медиана 7 и максимум 300 при среднем 85, попаданий кэша 29,3%, сверка баланса),"
    echo "помесячный файл с символлинком, повторный прогон без дублей, мёртвый файл вычищен из курсора,"
    echo "«По шагам»: шаг чужих суток и чужой смены не приписан, помощники отдельно, токены вне шагов не потеряны"
    exit 0
fi

# ── конфиги ─────────────────────────────────────────────────────────────────
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { echo "tokens-collector: нет $INSTALL_CONF — установка не завершена (01-SPEC §0)"; exit 1; }
[ -r "$HARNESS_CONF" ] || { echo "tokens-collector: нет $HARNESS_CONF — скопируйте harness/config/harness.conf в $(konf_koren)/"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit
: "${AGENT_USER:?пуст AGENT_USER}" "${LOG_DIR:?пуст LOG_DIR}" "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}"

TRANSCRIPTS_DIR="${TOKENS_TRANSCRIPTS_DIR:-/home/$AGENT_USER/.claude/projects}"
mkdir -p "$LOG_DIR" "$HEARTBEAT_DIR"

# Каталога транскриптов нет — агент ещё не запускался: считать нечего, это успех.
if [ ! -d "$TRANSCRIPTS_DIR" ]; then
    say "каталога транскриптов $TRANSCRIPTS_DIR ещё нет — агент не запускался, считать нечего"
    touch "$HEARTBEAT_DIR/tokens-collector"
    exit 0
fi

# Коммиты за сутки — знаменатель отдачи: расход сам по себе не говорит,
# много это или мало. Считает git, а не демон: чужую работу мерить нечем,
# репозитория может не быть вовсе — тогда «—» вместо выдуманного числа.
# Сутки закрывает отдельный проход: отчёт за вчера уходит владельцу утренней сводкой, и без последних минут перед
# полуночью он разошёлся бы с экраном панели. Две минуты запаса — на ответ, начатый до полуночи и ещё не дописанный.
if [ -z "${TOKENS_TODAY:-}" ]; then
    TOKENS_TODAY="$(date -d '-2 minutes' +%F)"
    export TOKENS_TODAY
    closing="$(date -d "$TOKENS_TODAY -1 day" +%F)"
    if [ -f "$LOG_DIR/tokens-daily.report" ] && [[ "$(head -n 1 "$LOG_DIR/tokens-daily.report")" == *"$closing"* ]]; then
        say "закрываю сутки $closing"
        TOKENS_TODAY="$closing" bash "$0"
    fi
fi

# Курсор и журнал одни на всех: два прохода разом прочли бы одно и то же место, и расход записался бы дважды. Замок — после
# закрытия суток: оно идёт отдельным проходом и берёт его само.
exec 9>"$LOG_DIR/.tokens-collector.lock"
flock -w "${TOKENS_LOCK_WAIT_S:-240}" 9 || { say "другой проход ещё идёт — этот не нужен"; exit 0; }

COMMITS_TODAY="—"
if [ -n "${PROJECT_DIR:-}" ] && git -C "$PROJECT_DIR" rev-parse --git-dir >/dev/null 2>&1; then
    COMMITS_TODAY=$(git -C "$PROJECT_DIR" log --since="$TOKENS_TODAY 00:00" --until="$TOKENS_TODAY 23:59:59" --oneline 2>/dev/null | wc -l | tr -d ' ')
fi

# ── проход: курсор → новые строки → события → суточный итог ─────────────────
python3 - "$TRANSCRIPTS_DIR" "$LOG_DIR" "$COMMITS_TODAY" <<'PY'
import sys, os, re, json, glob, math, datetime, tempfile, collections

troot, log_dir = sys.argv[1], sys.argv[2]
коммитов_txt = sys.argv[3] if len(sys.argv) > 3 else "—"
def _сегодня():
    """Дата «сегодня». TOKENS_TODAY задаёт её явно — только для самотеста.

    Без явной даты самотест зависел от часа запуска: набор строился по местной
    дате, а сутки сверялись в двух поясах, и с расхождением дат проба краснела
    каждую ночь (разбор кода 11.09.2026, пункт 13). Проверка, исход которой
    зависит от времени суток, не проверка ([[a-check-creates-its-own-condition]]).
    """
    задано = os.environ.get("TOKENS_TODAY")
    if задано:
        try:
            return datetime.date.fromisoformat(задано)
        except ValueError:
            pass
    return datetime.date.today()


month = _сегодня().strftime("%Y-%m")
cursor_path  = os.path.join(log_dir, "tokens.cursor")
# П-4: помесячная ротация — события в tokens-YYYY-MM.jsonl текущего месяца,
# прошлые месяцы лежат рядом в log_dir; tokens.jsonl — символлинк на текущий.
events_path  = os.path.join(log_dir, f"tokens-{month}.jsonl")
events_link  = os.path.join(log_dir, "tokens.jsonl")
summary_path = os.path.join(log_dir, "tokens-daily.summary")
# Подробный отчёт (13.08.2026, запрос владельца): одна усреднённая строка не
# отвечает на вопрос «почему кэш такой большой». Отчёт показывает РАСПРЕДЕЛЕНИЕ
# контекста и сходимость «контекст × шаги ≈ прочитано из кэша».
report_path  = os.path.join(log_dir, "tokens-daily.report")
# Те же числа машине: панель и прочие потребители берут их отсюда, а не
# выковыривают из подписей отчёта.
machine_path = os.path.join(log_dir, "tokens-daily.json")
RECENT_MAX = 500  # окно глобально помнимых пар дедупа (П-3)

def write_atomic(path, text, mode=0o600):
    """mkstemp создаёт файл 0600 — и суточный ОТЧЁТ о расходе оказывался
    нечитаемым для службы панели (она работает под своим пользователем).
    Владелец видел в панели «нет данных» вместо чисел расхода, а причина
    молчала: файл существовал и был свежим (ревью панели 11.09.2026; замер
    12.09: sudo -u harness-panel cat → Permission denied). Права передаются
    явно: отчёт — читаемый, курсор и сырые данные остаются 0600."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".tokens-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)

# Курсор: {"files": {путь: {"pos": байты, "seen": [пары]}}, "recent": [пары]}.
# Старый формат {путь: байты} мигрируется на лету. Битый курсор — честная
# строка и чтение с нуля: дубль события хуже потерянного не настолько,
# чтобы умирать.
cursor = {"files": {}, "recent": []}
if os.path.exists(cursor_path):
    try:
        with open(cursor_path, encoding="utf-8") as fh:
            raw_cur = json.load(fh)
        if isinstance(raw_cur, dict) and isinstance(raw_cur.get("files"), dict):
            cursor = {"files": raw_cur["files"], "recent": list(raw_cur.get("recent") or [])}
        elif isinstance(raw_cur, dict):
            cursor = {"files": {p: {"pos": int(v), "seen": []}
                                for p, v in raw_cur.items() if isinstance(v, (int, float))},
                      "recent": []}
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        print("курсор tokens.cursor битый — читаю транскрипты с нуля (возможны дубли событий)")

files = cursor["files"]

# П-17: записи файлов, которых больше нет на диске, вычищаются — курсор
# не должен таскать мёртвые пути вечно.
for path in [p for p in files if not os.path.exists(p)]:
    del files[path]

# Множество виденных пар дедупа: общее окно + пофайловые хвосты (П-3).
seen = set(cursor["recent"])
for rec in files.values():
    if isinstance(rec, dict):
        seen.update(rec.get("seen") or [])

def usage_of(obj):
    """(usage, model, message) строки транскрипта; Claude Code кладёт их в message."""
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
    usage = msg.get("usage")
    if not isinstance(usage, dict):
        return None, None, msg
    return usage, (msg.get("model") or obj.get("model") or "unknown"), msg


def вызовов_инструментов(msg):
    """Сколько инструментов вызвано одним ответом модели.

    Цена шага — весь накопленный контекст (замер 12.08.2026: 158 535 токенов
    в среднем), поэтому два независимых вызова, разнесённые по двум шагам,
    стоят вдвое. Замер того же дня: 1081 шаг с инструментами, из них с одним
    вызовом — 1081, с двумя и более — ноль. Правило «собирай независимые
    вызовы в один шаг» есть в системном промпте и дало 0 из 1081 — значит
    держать его должен прибор, а не память.
    """
    content = msg.get("content")
    if not isinstance(content, list):
        return 0
    return sum(1 for c in content if isinstance(c, dict) and c.get("type") == "tool_use")

now_iso = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
def usage_fields(usage):
    return {"in": int(usage.get("input_tokens") or 0),
            "out": int(usage.get("output_tokens") or 0),
            "cache_w": int(usage.get("cache_creation_input_tokens") or 0),
            "cache_r": int(usage.get("cache_read_input_tokens") or 0)}

ОТВЕТ_ПИШЕТСЯ_С = 60


def недописанный_ответ(данные, seen):
    """Сколько байт читать: ответ, строки которого ещё дописываются, ждёт следующего прохода.

    Вывод растёт по строкам одного ответа. Проход, попавший между ними, записал бы частичный
    вывод, а остальные строки счёл бы дублями — и чем чаще проходы, тем больше потеря."""
    строки = данные.split(b"\n")
    for raw in reversed(строки):
        if b'"usage"' not in raw:
            continue
        try:
            obj = json.loads(raw)
            свежий = datetime.datetime.now(datetime.timezone.utc).timestamp() - ОТВЕТ_ПИШЕТСЯ_С
            когда = datetime.datetime.fromisoformat(obj["timestamp"].replace("Z", "+00:00")).timestamp()
            ключ = obj["message"]["id"]
        except (ValueError, KeyError, TypeError, AttributeError):
            return len(данные)
        if когда < свежий or not ключ or f"{ключ}|{obj.get('requestId') or ''}" in seen:
            return len(данные)
        начало = 0
        for строка in строки:
            if ключ.encode() in строка:
                return начало
            начало += len(строка) + 1
    return len(данные)


events, broken, dups = [], 0, 0
event_of_key = {}  # ключ дедупа → событие этого прохода (П-3)
finished_pairs = []  # пары дочитанных до конца файлов — уходят в общее окно

# Работа помощников лежит НЕ рядом с сессией, а на уровень глубже:
# <проект>/<сессия>/subagents/agent-*.jsonl. Прежняя маска «*/*.jsonl» их не
# видела вовсе (замер 18.10.2026: 356 файлов, 34 619 ответов помощников, из них
# 31 737 на opus-5 — ни один не попадал в расход). sessionId в их строках —
# родительская смена, поэтому привязка к шагам журнала скилов работает как есть.
for path in sorted(glob.glob(os.path.join(troot, "*", "*.jsonl"))
                   + glob.glob(os.path.join(troot, "*", "*", "subagents", "*.jsonl"))):
    size = os.path.getsize(path)
    rec = files.get(path)
    if not isinstance(rec, dict):
        rec = {"pos": 0, "seen": []}
    done = int(rec.get("pos") or 0)
    if size < done:
        print(f"{path}: файл короче курсора — усечён или пересоздан, читаю с нуля")
        done = 0
    if size > done:
        session = os.path.splitext(os.path.basename(path))[0]
        with open(path, "rb") as fh:
            fh.seek(done)
            chunk = fh.read(size - done)
        # Только целые строки: хвост без \n сейчас дописывается — оставить до
        # следующего прогона, курсор на него не двигать.
        cut = недописанный_ответ(chunk[:chunk.rfind(b"\n") + 1], seen) - 1
        if cut >= 0:
            file_seen = list(rec.get("seen") or [])
            for raw in chunk[:cut].split(b"\n"):
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    broken += 1
                    continue
                if not isinstance(obj, dict):
                    broken += 1
                    continue
                usage, model, msg = usage_of(obj)
                if usage is None:
                    continue
                # Дедуп стриминга (П-3): один ответ = несколько строк с тем же
                # message.id + requestId и тем же usage. Без message.id ключа
                # нет — строка считается как есть.
                # Usage растёт по строкам ответа (первая — частичная), поэтому
                # событие прохода берёт usage ПОСЛЕДНЕЙ строки своего ключа.
                mid = msg.get("id")
                if mid:
                    key = f"{mid}|{obj.get('requestId') or ''}"
                    if key in seen:
                        dups += 1
                        if key in event_of_key:
                            event_of_key[key].update(usage_fields(usage))
                        continue
                    seen.add(key)
                    file_seen.append(key)
                # ts — момент расхода из транскрипта, не момент прогона (П-17).
                ts = obj.get("timestamp")
                if not isinstance(ts, str) or not ts:
                    ts = now_iso
                событие = {
                    "ts": ts,
                    "session": obj.get("sessionId") or session,
                    "model": model,
                    **usage_fields(usage),
                    "tools": вызовов_инструментов(msg),
                }
                if mid:
                    event_of_key[key] = событие
                # Метки ставятся ТОЛЬКО помощнику и головной сессии: событие
                # основной сессии остаётся байт в байт прежним, а старые события
                # без меток читаются как смена. agent — id помощника (из строки,
                # запасной путь — имя файла agent-<id>.jsonl); headless — сессия
                # `claude -p` (entrypoint не cli): ей метку процесса даёт
                # диспетчер процессов по demon-spend, а не угадывает потом.
                if obj.get("isSidechain") is True:
                    событие["side"] = True
                    агент = obj.get("agentId") or os.path.basename(path)[len("agent-"):-len(".jsonl")]
                    if агент:
                        событие["agent"] = агент
                elif obj.get("entrypoint") not in (None, "cli"):
                    событие["headless"] = True
                events.append(событие)
            rec["pos"] = done + cut + 1
            rec["seen"] = file_seen
    # Окно дедупа не растёт вечно: у файла, дочитанного до конца, пофайловые
    # пары переезжают в общий хвост recent (обрезается до RECENT_MAX ниже).
    if int(rec.get("pos") or 0) >= size and rec.get("seen"):
        finished_pairs.extend(rec["seen"])
        rec["seen"] = []
    files[path] = rec

cursor["recent"] = (cursor["recent"] + finished_pairs)[-RECENT_MAX:]

def дата_события(ts):
    """Дата события в ЧАСАХ ВЛАДЕЛЬЦА (локальный пояс сервера).

    Транскрипт пишет момент в UTC («…Z»), а сутки считаются по локальной дате.
    Пока сервер стоял в UTC, сравнение строк совпадало случайно; после
    перевода сервера в пояс владельца (12.08.2026, UTC+5) окно «сегодня»
    съезжало на пять часов — ночные события уезжали во вчерашний итог.
    Неразобранный ts — первые 10 символов, как раньше: терять событие хуже.
    """
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return ts[:10]
    return (dt.astimezone() if dt.tzinfo else dt).date().isoformat()


def append_rows(events_path, events):
    # Прошлый проход оборвался посреди строки: без перевода новое событие приклеилось бы к обрывку и пропало.
    оборвано = False
    if os.path.exists(events_path) and os.path.getsize(events_path):
        with open(events_path, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            оборвано = fh.read(1) != b"\n"
    with open(events_path, "a", encoding="utf-8") as fh:
        fh.write("\n" if оборвано else "")
        for e in events:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")


# Порядок: сначала события, потом курсор — падение между ними даёт дубль,
# а не потерю; дубль виден в журнале, потеря — нет.
# Проход, закрывающий последний день месяца, идёт уже первого числа: свежее него — в журнал нового
# месяца, иначе итог первого числа этих ответов не увидит. Прочее время, и битое, имени файла не даёт.
next_month = (_сегодня().replace(day=1) + datetime.timedelta(days=32)).strftime("%Y-%m")
by_month = {}
for e in events:
    is_next = дата_события(str(e.get("ts", "")))[:7] == next_month
    by_month.setdefault(next_month if is_next else month, []).append(e)
for own_month, rows in by_month.items():
    append_rows(os.path.join(log_dir, f"tokens-{own_month}.jsonl"), rows)
write_atomic(cursor_path, json.dumps(cursor, ensure_ascii=False) + "\n")

# Символлинк tokens.jsonl → файл текущего месяца (П-4). Обычный файл со
# старым вечным журналом не затирается — честная строка вместо потери данных.
if os.path.exists(events_path):
    target = os.path.basename(events_path)
    try:
        if os.path.islink(events_link):
            if os.readlink(events_link) != target:
                os.remove(events_link)
                os.symlink(target, events_link)
        elif os.path.exists(events_link):
            print(f"tokens.jsonl — обычный файл (старый формат), символлинк не ставлю; события идут в {target}")
        else:
            os.symlink(target, events_link)
    except OSError as e:
        print(f"символлинк tokens.jsonl не обновлён ({e}) — события в {target}")


# Суточный итог: пересчёт ТОЛЬКО по файлу текущего месяца (П-4), одной строкой.
today = _сегодня().isoformat()
tot = {"in": 0, "out": 0, "cache_w": 0, "cache_r": 0}
by_model = collections.OrderedDict()
шагов = 0          # событий за сутки — за каждое плачен весь контекст
с_вызовами = 0     # шаги, где инструмент вызывался (поле tools есть)
одиночных = 0      # из них с ровно одним вызовом
вызовов_всего = 0  # сумма вызовов инструментов по шагам, где поле есть
контексты = []     # размер контекста каждого шага — для распределения
события_суток = []  # события дня целиком — для разреза «По шагам»
НАЧАЛО_СОБЫТИЯ = re.compile(r'\{"ts": "(\d{4}-\d\d-\d\d)T')
рядом = {(_сегодня() + datetime.timedelta(days=сдвиг)).isoformat() for сдвиг in (-1, 0, 1)}    # сутки запаса — на пояс
if os.path.exists(events_path):
    with open(events_path, encoding="utf-8") as fh:
        for raw in fh:
            # День виден без разбора: месяц журнала — сто с лишним тысяч строк, а проход идёт каждые минуты.
            день = НАЧАЛО_СОБЫТИЯ.match(raw)
            if день and день[1] not in рядом:
                continue
            try:
                e = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if дата_события(str(e.get("ts", ""))) != today:
                continue
            m = by_model.setdefault(str(e.get("model", "unknown")),
                                    {"in": 0, "out": 0, "cache_r": 0, "шагов": 0})
            for k in ("in", "out"):
                v = int(e.get(k) or 0)
                tot[k] += v
                m[k] += v
            tot["cache_w"] += int(e.get("cache_w") or 0)
            tot["cache_r"] += int(e.get("cache_r") or 0)
            m["cache_r"] += int(e.get("cache_r") or 0)
            m["шагов"] += 1
            события_суток.append(e)
            шагов += 1
            контексты.append(int(e.get("in") or 0) + int(e.get("cache_w") or 0)
                             + int(e.get("cache_r") or 0))
            # События до 12.08.2026 поля не несут — они не портят долю, а
            # выпадают из знаменателя: показать нечестную долю хуже, чем прочерк.
            вызовов = e.get("tools")
            if isinstance(вызовов, int) and вызовов >= 1:
                с_вызовами += 1
                одиночных += вызовов == 1
                вызовов_всего += вызовов
models_txt = "; ".join(f"{name} — вх {v['in']} · вых {v['out']}" for name, v in by_model.items()) or "—"

# Прибор шага (12.08.2026). Расход = размер контекста × число шагов, причём
# контекст растёт с каждым шагом — значит расход сессии квадратичен по её
# длине. Одна строка итога этого не показывала: она говорила, СКОЛЬКО ушло,
# и молчала, ПОЧЕМУ. Три числа ниже показывают оба множителя и то, дробятся
# ли шаги; без них не узнать, помогли ли починки.
контекст_на_шаг = (tot["in"] + tot["cache_w"] + tot["cache_r"]) // шагов if шагов else 0
доля_одиночных = f"{100 * одиночных // с_вызовами}%" if с_вызовами else "—"
шаг_txt = (f"шагов {шагов} · контекст на шаг {контекст_на_шаг} "
           f"· с одним вызовом {доля_одиночных} (из {с_вызовами})")
# Запись в кэш — такой же оплаченный вход, как и остальные, и стоит дороже
# обычного. Без неё сводка врала не цифрой, а картиной: владелец 12.08.2026
# увидел «вх 317» при 14,5 млн чтения из кэша и справедливо не поверил —
# 298 696 записанных в кэш токенов не показывал никто.
write_atomic(summary_path,
    f"токены за сутки: вх {tot['in']} · вых {tot['out']} · кэш-запись {tot['cache_w']} "
    f"· кэш-чтение {tot['cache_r']} (по моделям: {models_txt})\n"
    f"{шаг_txt}\n")


# ── подробный отчёт (13.08.2026) ────────────────────────────────────────────
# Владелец увидел «кэш-чтение 77 миллионов» и спросил, почему так много.
# Среднее на этот вопрос не отвечает: оно одинаково и у ровных шагов, и у
# десятка гигантских среди мелочи. Отчёт показывает распределение и сводит
# баланс: контекст × шаги обязан сойтись с тем, что фактически прочитано.
def кратко(n: int) -> str:
    """Число глазами владельца: 77 319 309 → «77,3M». Порог — по разряду, а не
    по вкусу: до тысячи цифры читаются как есть, дальше рябят."""
    for предел, суффикс in ((1_000_000_000, "G"), (1_000_000, "M"), (1_000, "k")):
        if abs(n) >= предел:
            return f"{n / предел:.1f}".replace(".", ",") + суффикс
    return str(n)


def процентиль(ряд: list, доля: float) -> int:
    """Значение, ниже которого лежит `доля` ряда (метод ближайшего ранга).
    Без интерполяции: ранг честнее для целых токенов и не рождает чисел,
    которых в данных не было."""
    if not ряд:
        return 0
    к = max(1, math.ceil(доля * len(ряд)))
    return sorted(ряд)[к - 1]


коммитов = int(коммитов_txt) if коммитов_txt.isdigit() and int(коммитов_txt) > 0 else 0
# Гейты за сутки: сколько раз проверки прогонялись и сколько из них поймали
# брак. Журнал пишут сами гейты; нет журнала — нет чисел, а не нули: ноль
# читался бы как «всё чисто», хотя значит «не смотрели».
гейтов = красных = 0
gates_path = os.path.join(log_dir, "gates.jsonl")
try:
    with open(gates_path, encoding="utf-8") as fh:
        for raw in fh:
            try:
                g = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if дата_события(str(g.get("ts", ""))) != today:
                continue
            гейтов += 1
            красных += str(g.get("verdict")) == "fail"
except OSError:
    гейтов = красных = 0

медиана_контекста = процентиль(контексты, 0.50)
п90_контекста = процентиль(контексты, 0.90)
п95_контекста = процентиль(контексты, 0.95)
максимум_контекста = max(контексты) if контексты else 0
контекст_всего = tot["in"] + tot["cache_w"] + tot["cache_r"]
попаданий = f"{100 * tot['cache_r'] / контекст_всего:.1f}%".replace(".", ",") if контекст_всего else "—"
на_шаг = f"{вызовов_всего / с_вызовами:.1f}".replace(".", ",") if с_вызовами else "—"
многовызовных = f"{100 * (с_вызовами - одиночных) // с_вызовами}%" if с_вызовами else "—"
выход_на_шаг = tot["out"] // шагов if шагов else 0
# Сходимость: произведение среднего на число шагов против фактического объёма.
# Разойдись они — врёт либо счётчик шагов, либо суточная выборка, и дальше
# отчёту верить нельзя. Строка стоит в отчёте именно как самопроверка.
сверка = контекст_на_шаг * шагов

# ── Чем занималась каждая модель (01.10.2026, запрос владельца) ──────────────
# Он спросил: «вот такие задачи выполнял Соннет и хайку, аналогично». Числа
# токенов разрез по моделям уже давал, а ЧЕМ модель занималась — нет.
#
# Вид работы знают ДВА журнала, и ни один из них не знает оба случая:
#   · $LOG_DIR/skills.jsonl — вызовы скилов пайплайна в смене; их пишет ХУК
#     (`источник: хук`), то есть запись машинная, а не рукописная;
#   · $LOG_DIR/модель-вызовы.jsonl — вызовы модели демонами: там есть и модель,
#     и поле «зачем».
# Поэтому блок печатает два разреза и НАЗЫВАЕТ источник каждого: сводить их в
# одно число нельзя — у смены и у демонов разные единицы работы.
#
# Привязка короткого имени демона («haiku») к полному («claude-haiku-4-5-…») —
# по ВХОЖДЕНИЮ подстроки, а не таблицей: таблица разошлась бы с первой новой
# версией модели, а подстрока живёт, пока вендор зовёт модель своим именем.
def виды_работ_смены(день: str) -> collections.Counter:
    счёт = collections.Counter()
    путь = os.path.join(log_dir, "skills.jsonl")
    if not os.path.exists(путь):
        return счёт
    with open(путь, encoding="utf-8") as fh:
        for raw in fh:
            try:
                r = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if дата_события(str(r.get("ts") or r.get("время") or "")) != день:
                continue
            счёт[str(r.get("skill") or r.get("скил") or "?")] += 1
    return счёт


def виды_работ_демонов(день: str) -> dict:
    """Короткое имя модели → счёт по полю «зачем»."""
    счёт = collections.defaultdict(collections.Counter)
    путь = os.path.join(log_dir, "модель-вызовы.jsonl")
    if not os.path.exists(путь):
        return счёт
    with open(путь, encoding="utf-8") as fh:
        for raw in fh:
            try:
                r = json.loads(raw)
            except json.JSONDecodeError:
                continue
            момент = r.get("время")
            if isinstance(момент, (int, float)):
                когда = datetime.datetime.fromtimestamp(
                    момент, datetime.timezone.utc).astimezone().date().isoformat()
            else:
                когда = дата_события(str(момент or ""))
            if когда != день:
                continue
            счёт[str(r.get("модель") or "?")][str(r.get("зачем") or "?")] += 1
    return счёт


def перечень(счёт: collections.Counter, сколько: int = 6) -> str:
    """Виды работ строкой: самые частые вперёд, остаток — числом, а не молча."""
    верх = счёт.most_common(сколько)
    текст = ", ".join(f"{имя} {число}" for имя, число in верх)
    осталось = len(счёт) - len(верх)
    return текст + (f" и ещё {осталось} вид(ов)" if осталось > 0 else "")


смена_виды = виды_работ_смены(today)
демон_виды = виды_работ_демонов(today)
# Модель смены — та, что сделала БОЛЬШЕ ВСЕГО шагов: скил зовёт её, а не демона.
# Пусто — пусто: приписать работу смены наугад хуже, чем не приписать.
модель_смены = max(by_model, key=lambda name: by_model[name]["шагов"], default=None)

# ── По шагам (18.10.2026, слово владельца) ──────────────────────────────────
# «в нём должно быть чётко написано — какие шаги на какой модели были запущены.
# основная сессия на какой модели и сколько токенов, и все остальные шаги на
# каких моделях и сколько токенов. тогда это будет прозрачно».
#
# Шаг — запись журнала скилов, написанная ХУКОМ (`источник: хук`): рукописной
# записи верить нельзя, журнал ведёт код. Шаг действует от своей записи до
# следующей записи ТОЙ ЖЕ сессии. Записи берутся только за сутки отчёта: запись
# вчерашнего дня в этой же сессии иначе присвоила бы себе ночные ответы, а
# запись ЧУЖОЙ сессии не говорит ничего о нашей. Роль (смена или помощник) —
# по метке side, которую ставит сбор из isSidechain транскрипта.
#
# Токены без шага не отбрасываются: они идут строками «основная сессия» и
# «помощник без шага», а в конце сверка «по строкам = за сутки». Расхождение
# этих чисел — дефект разреза, и молчать о нём нельзя.
def момент(ts):
    try:
        dt = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.astimezone()


def шаги_журнала(день: str) -> dict:
    """сессия → [(момент, имя шага)] по возрастанию; только машинные записи суток."""
    по_сессиям = collections.defaultdict(list)
    путь = os.path.join(log_dir, "skills.jsonl")
    if not os.path.exists(путь):
        return по_сессиям
    with open(путь, encoding="utf-8") as fh:
        for raw in fh:
            try:
                r = json.loads(raw)
            except json.JSONDecodeError:
                continue
            когда = момент(r.get("ts") or r.get("время") or "")
            сессия = r.get("сессия")
            if (когда is None or r.get("источник") != "хук"
                    or дата_события(str(r.get("ts") or "")) != день):
                continue
            по_сессиям[str(сессия)].append((когда, str(r.get("skill") or "?")))
    for ряд in по_сессиям.values():
        ряд.sort()
    return по_сессиям


def разрез_по_шагам(события: list, день: str) -> list:
    журнал = шаги_журнала(день)
    строки = collections.OrderedDict()   # (метка, роль, модель) → счётчики
    роли = {"смена": collections.OrderedDict(), "помощники": collections.OrderedDict()}
    вне = {"шагов": 0, "out": 0, "cache_r": 0}
    for e in события:
        помощник = e.get("side") is True
        роль = "помощники" if помощник else "смена"
        модель = str(e.get("model", "unknown"))
        когда = момент(e.get("ts", ""))
        имя = None
        for начало, шаг in журнал.get(str(e.get("session")), []):
            if когда is not None and начало <= когда:
                имя = шаг
            else:
                break
        if имя is None:
            метка = "помощник без шага" if помощник else "основная сессия"
            вне["шагов"] += 1
            вне["out"] += int(e.get("out") or 0)
            вне["cache_r"] += int(e.get("cache_r") or 0)
        else:
            метка = f"{имя} ({'помощник' if помощник else 'смена'})"
        for счёт in (строки.setdefault((метка, роль, модель),
                                       {"шагов": 0, "in": 0, "out": 0, "cache_w": 0, "cache_r": 0}),
                     роли[роль].setdefault(модель,
                                           {"шагов": 0, "in": 0, "out": 0, "cache_w": 0, "cache_r": 0})):
            счёт["шагов"] += 1
            for k in ("in", "out", "cache_w", "cache_r"):
                счёт[k] += int(e.get(k) or 0)
    вывод = ["По шагам"]
    for роль, подпись in (("смена", "основная сессия (смена)"), ("помощники", "помощники")):
        части = [f"{м} — шагов {v['шагов']} · вх {кратко(v['in'])} · вых {кратко(v['out'])}"
                 f" · кэш-запись {кратко(v['cache_w'])} · кэш-чтение {кратко(v['cache_r'])}"
                 for м, v in sorted(роли[роль].items(), key=lambda kv: -kv[1]["out"])]
        вывод.append(f"  {подпись}: " + ("; ".join(части) if части else "—"))
    for (метка, роль, модель), v in sorted(строки.items(), key=lambda kv: (-kv[1]["out"], kv[0])):
        вывод.append(f"  {метка}" + " " * max(1, 34 - len(метка)) + модель + " " * max(1, 26 - len(модель))
                     + f"шагов {v['шагов']} · ответов {кратко(v['out'])} · кэш-чтение {кратко(v['cache_r'])}")
    вывод.append(f"  вне шагов: шагов {вне['шагов']} · ответов {кратко(вне['out'])}"
                 f" · кэш-чтение {кратко(вне['cache_r'])}")
    итого = sum(v["шагов"] for v in строки.values())
    вывод.append(f"  по строкам шагов {итого}, за сутки {len(события)}"
                 + (" — сошлось" if итого == len(события) else " — РАСХОДИТСЯ"))
    return вывод


# Раздел стоит ПОСЛЕ «Отдача», а не рядом с «По моделям»: выжимка утренней сводки
# (tokens_vyzhimka в heartbeat-watch.sh) читает строки с двумя пробелами под
# «По моделям» как модели, и строки шагов попали бы в «По моделям:» сводки.
блок_шагов = разрез_по_шагам(события_суток, today)

блок_моделей = ["По моделям"]
for имя, v in sorted(by_model.items(), key=lambda kv: -kv[1]["out"]):
    блок_моделей.append(
        f"  {имя}" + " " * max(1, 26 - len(имя))
        + f"шагов {v['шагов']} · ответов {кратко(v['out'])} · кэш-чтение {кратко(v['cache_r'])}")
    if v["out"] == 0 and v["in"] == 0:
        блок_моделей.append("    служебные сообщения Клода — токенов не стоят")
        continue
    if имя == модель_смены and смена_виды:
        блок_моделей.append(f"    работы смены (журнал скилов): {перечень(смена_виды)}")
    for короткое, счёт in демон_виды.items():
        if короткое and короткое in имя and счёт:
            блок_моделей.append(f"    работы демонов («зачем»): {перечень(счёт)}")
if len(блок_моделей) == 1:
    блок_моделей.append("  —")


отчёт = [
    f"РАСХОД ЗА СУТКИ — {today}",
    "",
    f"Шаги (обращения к модели)   {шагов}",
    f"  с вызовом инструмента     {с_вызовами}",
    f"  вызовов на такой шаг      {на_шаг}",
    f"  ровно один вызов          {доля_одиночных}",
    f"  два и больше              {многовызовных}",
    "",
    "Контекст, который несёт шаг",
    f"  среднее                   {кратко(контекст_на_шаг)}",
    f"  медиана                   {кратко(медиана_контекста)}",
    f"  90-й процентиль           {кратко(п90_контекста)}",
    f"  95-й процентиль           {кратко(п95_контекста)}",
    f"  максимум                  {кратко(максимум_контекста)}",
    "",
    "Кэш",
    f"  прочитано                 {кратко(tot['cache_r'])}",
    f"  записано                  {кратко(tot['cache_w'])}",
    f"  свежий вход мимо кэша     {кратко(tot['in'])}",
    f"  попаданий                 {попаданий}",
    "",
    "Ответы модели",
    f"  всего                     {кратко(tot['out'])}",
    f"  на шаг                    {выход_на_шаг}",
    "",
    *блок_моделей,
    "",
    "Отдача",
    f"  коммитов за сутки         {коммитов_txt}",
    f"  шагов на коммит           {шагов // коммитов if коммитов else '—'}",
    f"  ответов на коммит         {кратко(tot['out'] // коммитов) if коммитов else '—'}",
    f"  прогонов гейтов           {гейтов}, красных {красных}",
    "",
    *блок_шагов,
    "",
    f"Сверка: {кратко(контекст_на_шаг)} × {шагов} шагов = {кратко(сверка)}; "
    f"фактически прошло {кратко(контекст_всего)}.",
    f"Кэш покрыл {попаданий} этого объёма — остальное оплачено как свежий вход.",
]
# ПОЛНЫЕ прошедшие сутки — отдельным файлом, до перезаписи текущих.
# СЛУЧАЙ 24.09.2026. Утренняя сводка уходит в 08:00 и несёт отчёт, который к
# этому часу накопил ВОСЕМЬ часов, а озаглавлен «РАСХОД ЗА СУТКИ». Владелец
# прочитал «шагов 1», хотя за те сутки модель звали четыре раза, и спросил:
# «Почему когда был простой показывает расход». Врал не счётчик — врало слово
# «сутки» над неполным днём.
#
# Копия снимается ДО перезаписи и только когда день сменился: файл на диске
# озаглавлен своей датой, и она же говорит, законченный он или текущий.
прежний = ""
try:
    прежний = open(report_path, encoding="utf-8").readline()
except OSError:
    прежний = ""
if прежний and today not in прежний:
    try:
        write_atomic(report_path + ".вчера",
                     open(report_path, encoding="utf-8").read(), mode=0o644)
    except OSError:
        pass       # копия — удобство сводки, её отказ не вправе ронять сбор
write_atomic(report_path, "\n".join(отчёт) + "\n", mode=0o644)

# Те же числа МАШИНЕ. Панель читала их из текста выше, выискивая значения по
# подписям («Шаги (обращения к модели)») и очищая их пятью .replace — правка
# подписи оставляла владельца без чисел молча (находка ревью 11.09.2026).
# Отчёт остаётся человеку, машинный файл — потребителям.
write_atomic(machine_path, json.dumps({
    "дата": today,
    "шагов": шагов,
    "с вызовом инструмента": с_вызовами,
    "вызовов на шаг": round(вызовов_всего / с_вызовами, 2) if с_вызовами else None,
    "доля одиночных шагов": round(одиночных / с_вызовами, 4) if с_вызовами else None,
    "контекст на шаг": контекст_на_шаг,
    "медиана контекста": медиана_контекста,
    "90-й процентиль": п90_контекста,
    "95-й процентиль": п95_контекста,
    "максимум контекста": максимум_контекста,
    "кэш прочитано": tot["cache_r"],
    "кэш записано": tot["cache_w"],
    "свежий вход": tot["in"],
    "контекст всего": контекст_всего,
    "доля попаданий кэша": round(tot["cache_r"] / контекст_всего, 4) if контекст_всего else None,
    "ответов всего": tot["out"],
    "ответов на шаг": выход_на_шаг,
    "коммитов": коммитов,
    "прогонов гейтов": гейтов,
    "красных гейтов": красных,
}, ensure_ascii=False, indent=1) + "\n", mode=0o644)

print(f"новых событий: {len(events)}; файлов в курсоре: {len(files)}")
if broken:
    print(f"битых строк пропущено: {broken}")
if dups:
    print(f"дублей пропущено: {dups}")
print("суточный итог пересчитан: tokens-daily.summary, tokens-daily.report")
PY

# Свод для экрана панели — после журнала и сводки: его сбой их не отменяет, но проход называет неудачным.
totals_rc=0
python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/token_totals.py" \
    "$LOG_DIR" "$TRANSCRIPTS_DIR" "${PROJECT_DIR:-.}" || totals_rc=$?

touch "$HEARTBEAT_DIR/tokens-collector"
say "метка heartbeat обновлена"
exit "$totals_rc"
