#!/usr/bin/env bash
#
# mutation-probe.sh — проверка самих проверок: портим одну строку в КОПИИ
# механизма и требуем, чтобы его самотест покраснел.
#
# Зачем. «Самотест зелёный» доказывает, что код согласован с собственным
# тестом, написанным тем же автором. Оно не доказывает, что тест ловит
# нарушение. Замечание владельца 10.09.2026 (М-2 к ревизии харнеса): ни одна
# проверка ревизии не подсовывала сломанный вход и не показывала красное.
#
# Улика, ради которой инструмент и остался: первая же проба нашла дыру —
# у sentinel пороги приходили в проверяемую функцию АРГУМЕНТАМИ, и мутация
# «WARDEN_STUCK_MIN=999999» оставила самотест зелёным. Сигнал с невозможным
# порогом не сигнал, а самотест этого не видел.
#
# Каждая строка таблицы: файл | выражение sed | команда самотеста | имя случая.
# Команда самотеста задаётся ЯВНО: у guard_bash проверка лежит в отдельном
# файле, и запуск «сам себя с --selftest» покраснел бы от синтаксической
# ошибки, а не от пойманной мутации — ложное доказательство хуже никакого.
#
# Запуск: bash scripts/mutation-probe.sh (входит в ворота --всё).
#         bash scripts/mutation-probe.sh --сверить-тексты — тексты мутаций ещё
#         стоят в коде? Прогонять после каждого круга правок на ЧИСТОМ дереве.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
# Защита от вложенности стоит ВЫШЕ загрузки конфига и журнала: отказ не должен
# ни читать боевую таблицу, ни писать в боевой мутации.log. Прибор сам ставит
# детям глубину+1 (см. `прогнать`): запись таблицы о самом приборе иначе плодила
# копию за копией (ночь 27.10: 38 уровней). Дверь HARNESS_MUTPROBE_SELFTEST_INNER
# ставит только самотест; --selftest на глубине ≥1 она всё равно не открывает,
# потому что именно этот путь и был рекурсией.
MUTPROBE_DEPTH="${HARNESS_MUTPROBE_DEPTH:-0}"
if [ "$MUTPROBE_DEPTH" -ge 2 ] 2>/dev/null \
   || { [ "$MUTPROBE_DEPTH" -ge 1 ] 2>/dev/null \
        && { [ "${HARNESS_MUTPROBE_SELFTEST_INNER:-}" != 1 ] || [ "${1:-}" = "--selftest" ]; }; }; then
    echo "mutation-probe: отказ — вложенный запуск прибора (HARNESS_MUTPROBE_DEPTH=$MUTPROBE_DEPTH)" >&2
    exit 2
fi
PROBE_SELF="$(readlink -f "${BASH_SOURCE[0]}")"
SCRIPTS_REAL="$(dirname "$PROBE_SELF")"
# Функции прибора — частями, scripts/lib/mutation_probe_*.sh; здесь — доводы, очередь, переменные хода и итог.
# Все части читаются разом и до первого ожидания: прогон идёт часами, и прочитанная посреди него часть могла
# бы прийти уже из новой версии харнеса. set -e здесь нет, поэтому недочитанную часть ловит ERR.
trap 'echo "mutation-probe: часть из $SCRIPTS_REAL/lib не прочиталась (имя — строкой выше): раскладка не закончена" >&2; exit 2' ERR
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_remote.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_run.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_tree.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_scope.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_judge.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_texts.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_selftest.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/mutation_probe_selftest_device.sh"
trap - ERR
# Конфиг грузится ДО двери очереди: решение «звать ли runner» читает его ключи.
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/config.sh"
konf_zagruzit
# Весь прогон прибора — одним заданием на второй сервер (`remote-run.py мутации`),
# ДО двери очереди: ожидание runner не должно держать место местной очереди, занятой часами.
# Таблицы стенда (HARNESS_INVARIANTS, HARNESS_PROBE_MUTATIONS) лежат вне дерева и на runner
# не уедут, а метка MUTPROBE_REMOTE_TRIED не даёт коробке пойти на runner второй раз.
RUNNER_RC=0
if mutprobe_na_runner "$@"; then exit "$RUNNER_RC"; fi
# Тяжёлый прогон идёт под потолок среза harness-checks.slice, а не в cgroup
# сессии, и в ОДНОЙ очереди тяжёлых прогонов с мутациями задач: «занято» там значит
# «заявка подождёт», а не «тебя выкинули». Метку ставит дверь; в срезе (служба
# проверок) прибор идёт прямо. Режимы без прогона проб (сверка текстов, самотест)
# и вложенные запуски самотеста очередь не берут: они дёшевы, а очередь занята часами.
case "${1:-}" in
    --сверить-тексты|--selftest) ;;
    # Срез узнаётся и по cgroup: служба nightly-mutations стоит в нём без метки, и её
    # заявка в очередь не дожидается итога за срок ожидания, и прогон кончается без итога.
    *)  [ "$MUTPROBE_DEPTH" -ge 1 ] || [ -n "${HARNESS_IN_CHECKS_SLICE:-}" ] \
            || grep -q 'harness-checks\.slice' "${HARNESS_CHECKS_SLICE_CGROUP_FILE:-/proc/self/cgroup}" 2>/dev/null \
            || exec python3 "$PWD/scripts/lib/batch_queue.py" --подать --без-ids --дерево "$PWD" \
                   $(mutprobe_srok_s | sed 's/^/--ждать /') -- \
                   bash "$PWD/scripts/run-in-checks-slice.sh" bash "$PWD/scripts/mutation-probe.sh" "$@" ;;
esac
# След прогона — в СВОЙ журнал, а не только в вывод вызывающего: покрытие
# инвариантов ищет признак в мутации.log, и 28.09.2026 инвариант
# «проверки-ловят» стоял «БЕЗ СЛЕДА 18 дн», хотя проба гонялась воротами.
# Место журнала берётся общим загрузчиком: зашитый путь работает на одной машине.
# Механизм вне дерева проекта (установщик) в данных назван от пакета: `${STARTER_DIR}/USTANOVIT.sh`.
# Абсолютный путь в данных уезжает в публичную сборку с чужим домашним каталогом и ломает её.
MECH_STARTER="${MECH_STARTER:-$(python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import config; print(config.katalog_paketa())' \
    "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib" 2>/dev/null || true)}"
export MECH_STARTER
# Читатель таблицы мутаций один на сверку текстов и прогон; путь — рядом с прибором, а не от каталога зова.
MUTATION_LIB="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib"
export MUTATION_LIB
# Паспорт машины: от него прибор строит пробе свой паспорт с каталогом журналов (см. `прогнать`).
PASSPORT_INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
# Значения по умолчанию — ПОСЛЕ загрузчика, иначе они глушат файл конфига.
# Предел одного запуска: зависшая проба иначе съедает всю ночь.
MUTATION_RUN_TIMEOUT_S="${MUTATION_RUN_TIMEOUT_S:-180}"
# Ранний стоп мутанта на первой строке «ПЛОХО» и пробы, которым он запрещён.
MUT_BAIL="${MUT_BAIL:-0}"
MUT_BAIL_SKIP="${MUT_BAIL_SKIP:-}"
# Частично непокрытая правка — дыра только при 1: включение красит шаг у десятков старых задач, решение оркестратора.
MUT_PARTIAL_EDIT_HOLES="${MUT_PARTIAL_EDIT_HOLES:-0}"
# Крайний срок мягкой остановки (эпоха) ставит демон: прибор сам кончает за
# запас до жёсткого предела, чтобы итог напечатался, а не был убит на полпути.
# Пусто — без срока (ручной запуск).
MUTATION_DEADLINE_TS="${MUTATION_DEADLINE_TS:-}"
MUT_LOG="$LOG_DIR/мутации.log"
# Префикс harness-run-: голый mktemp проб внутри наследует TMPDIR, и уборка /tmp его опознаёт.
TMP=$(mktemp -d -t harness-run-XXXXXX); STAND=""; PROBE_PID=""
trap cleanup_run EXIT
export TMPDIR="$TMP"
# mktemp даёт 0700: проба, зовущая копию от второго пользователя группы, иначе её не откроет.
chmod 0755 "$TMP"
OK=0; BAD=0; SKIPPED=0; DROPPED=0
# Кэш включает только полный путь ниже разбора ключей: самотест и сверка
# текстов гоняют пробы по-настоящему. Флаг ставится здесь, а не берётся из
# среды, чтобы чужое окружение не включило кэш самотесту.
CACHE_ON=0; CACHE_HITS=0
declare -A CACHE_WHEN=() CACHE_HOLE=()

if [ "${1:-}" = "--сверить-тексты" ]; then
    check_texts
    exit $?
fi

if [ "${1:-}" = "--selftest" ]; then
    selftest_all
fi

# --механизм <путь>: только записи, чей механизм (файл) назван; весь набор
# тянет двадцать минут. Пустой отбор — отказ ниже, из читателя данных.
MECH_FILTER=""
if [ "${1:-}" = "--механизм" ]; then
    MECH_FILTER="${2:-}"
    [ -n "$MECH_FILTER" ] || { echo "mutation-probe: --механизм без пути" >&2; exit 2; }
    shift 2
fi
if [ -n "${1:-}" ]; then
    printf 'mutation-probe: неизвестный ключ «%s». Есть: --selftest, --сверить-тексты, --механизм <путь>, без ключа — полный прогон\n' "$1" >&2
    exit 2
fi
export MECH_FILTER

# Кэш — в LOG_DIR рядом с мутации.log: это состояние прибора, а не код; в
# дереве его снесла бы уборка и увидел бы git. Строка: ключ, время, имя,
# причина дыры (пусто или нет поля в старых строках — зелёный прогон).
MUT_CACHE_DAYS="${MUT_CACHE_DAYS:-7}"
CACHE_FILE="$LOG_DIR/mutations-cache.tsv"
NOW=$(date +%s)
SELF_SHA=$(cat "${BASH_SOURCE[0]}" "$MUTATION_LIB/mutation_records.py" "$MUTATION_LIB"/mutation_probe_*.sh | sha256sum | cut -c1-64)
if [ "$MUT_CACHE_DAYS" -gt 0 ] 2>/dev/null; then
    CACHE_ON=1
    CACHE_MIN=$((NOW - MUT_CACHE_DAYS * 86400))
    if [ -r "$CACHE_FILE" ]; then
        while IFS=$'\t' read -r ckey cwhen _ chole; do
            [[ "$cwhen" =~ ^[0-9]+$ ]] && [ "$cwhen" -ge "$CACHE_MIN" ] || continue
            [ "$chole" != "$CLEAN_RED" ] || continue
            [ "$cwhen" -gt "${CACHE_WHEN[$ckey]:-0}" ] || continue
            CACHE_WHEN[$ckey]=$cwhen; CACHE_HOLE[$ckey]=$chole
        done < "$CACHE_FILE"
    fi
fi

TABLE="$TMP/table.tsv"
mutation_table > "$TABLE"
READER_RC=$?
while IFS=$'\t' read -r src expr proof subst probe name; do
    [ -n "$src" ] || continue
    if [ "$src" = "#ВЫПАЛА" ]; then
        printf '  ПЛОХО запись не разобрана, выпало мутаций %s: %s\n' "$expr" "$name"
        DROPPED=$((DROPPED+expr)); continue
    fi
    # Первой строкой идут КОРНИ всех проверяемых файлов: копия механизма
    # должна видеть не только своих соседей, но и чужие каталоги — демон
    # harness/demons/*.sh сорсит ../../scripts/lib/config.sh, и без второго
    # корня копия падает на строке source (12.09.2026).
    if [ "$src" = "#ПУСТО" ]; then
        echo "mutation-probe: записей для механизма нет: $expr" >&2
        exit 2
    fi
    if [ "$src" = "#КОРНИ" ]; then
        for koren in $expr; do корень_в_копию "$koren"; done
        continue
    fi
    проба "$src" "$expr" "$proof" "$subst" "$name" "$probe"
done < "$TABLE"

# Упавший читатель — потеря неизвестного размера: считаем её за одну, чтобы
# итог не мог быть зелёным (его код — отказ, а не «ничего не нашлось»).
if [ "$READER_RC" != 0 ]; then
    printf '  ПЛОХО читатель данных упал (код %s): записи после сбоя не прогнаны\n' "$READER_RC"
    DROPPED=$((DROPPED+1))
fi
# Ноль прогнанных мутаций — не успех, а отказ: так выглядит и пустая таблица,
# и сорванное чтение данных (10.09.2026 кириллица в именах read сорвала цикл,
# и проба отчиталась зелёным, не проверив ни одного механизма). Пропущенные по
# сроку к «прогнанным» не относятся, но и не пустота: их добьёт следующий запуск.
if [ "$((OK + BAD + SKIPPED + DROPPED + SCOPED))" -eq 0 ]; then
    ITOG="$(date '+%Y-%m-%d %H:%M:%S')  === мутационная проба: НИ ОДНОЙ мутации не прогнано — таблица пуста или данные не прочитались ==="
    echo "$ITOG"; printf '%s\n' "$ITOG" >> "$MUT_LOG" 2>/dev/null || true
    exit 1
fi
# Сужение не смеет превратить «нечем проверить» в «всё поймано»: каждый диапазон
# правок механизма, которого не задевает ни одна мутация, — дыра, даже если
# соседний покрыт. Реестры harness/config/ — данные, а не механизмы: их ключи
# проверяют пробы читающих механизмов.
UNCOVERED=""
[ -n "${MUT_ONLY_LINES:-}" ] && UNCOVERED=$(uncovered_edits)
if [ -n "$UNCOVERED" ] && [ "${MECH_FILTER:-}" = "${MECH_FILTER#harness/config/}" ]; then
    printf '  ПЛОХО правка без мутаций: %s строки %s\n' "${MECH_FILTER:-?}" "$UNCOVERED"
    BAD=$((BAD+1))
fi
ITOG="$(date '+%Y-%m-%d %H:%M:%S')  === мутационная проба: покраснели как надо $OK, дыр $BAD, из кэша $CACHE_HITS ==="
echo "$ITOG"; printf '%s\n' "$ITOG" >> "$MUT_LOG" 2>/dev/null || true
[ "$SCOPED" -gt 0 ] && echo "  вне правок задачи (в шаг не вошло): $SCOPED"
# Отдельная строка без «мутационная проба:» после «===»: демон берёт вердикт
# по дырам из первой, а недогон — из этой, и одна не затирает другую.
NOT_RUN=$((SKIPPED + DROPPED))
if [ "$NOT_RUN" -gt 0 ]; then
    ITOG2="$(date '+%Y-%m-%d %H:%M:%S')  === мутационная проба НЕДОГНАНА: не прогнано $NOT_RUN из $((OK + BAD + NOT_RUN)) (по сроку $SKIPPED, выпало $DROPPED) ==="
    echo "$ITOG2"; printf '%s\n' "$ITOG2" >> "$MUT_LOG" 2>/dev/null || true
fi
# Прополка кэша после полного набора: по ключу — свежайшая строка, просроченные
# уходят. Файл перечитывается здесь, так что строки параллельного --механизм
# не теряются.
if [ "$CACHE_ON" = 1 ] && [ -z "$MECH_FILTER" ] && [ -r "$CACHE_FILE" ]; then
    awk -F'\t' -v min="$CACHE_MIN" '$2 >= min && $2 > w[$1] { w[$1] = $2; l[$1] = $0 }
        END { for (k in l) print l[k] }' "$CACHE_FILE" > "$CACHE_FILE.new" \
        && mv "$CACHE_FILE.new" "$CACHE_FILE"
fi
# Выпавшие — отказ, пропущенные по сроку — нет: код прибора остаётся числом дыр.
exit "$((BAD + DROPPED))"
