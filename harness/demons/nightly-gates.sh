#!/usr/bin/env bash
#
# nightly-gates.sh — ночной ПОЛНЫЙ прогон ворот (`gates.sh --всё`).
#
# Что держит. Обычные ворота гоняются на каждом коммите, а самотесты демонов
# живут за флагом `--всё`, который по расписанию не звал никто. Улика
# 21.09.2026: самотест ревизии был красным СЕМЬЮ путями из десяти восемь суток
# подряд, и никто этого не видел — сам гейт в обычный прогон не входил, а флаг
# «--всё» вспоминался руками. Механизм, который держится тем, что кто-то
# вспомнит его запустить, мёртв ([[a-mechanism-that-needs-a-human-is-dead]]).
#
# Что делает: гонит полный прогон, кладёт итог в журнал, ставит метку свежести
# и говорит владельцу ТОЛЬКО о красном. Зелёный молчит: пульс виден по метке,
# а ночное «всё хорошо» в канале — шум (владелец 11.09: «не надо вываливать
# кучу своих рассуждений»).
#
# Что судит. Прежний путь (NIGHTLY_GATES_SNAPSHOT=0) — `gates.sh --всё` по живому
# дереву. Путь по снимку (=1) — `gates-snapshot.sh --ждать --кроме <живое> --всё`:
# весь набор идёт по снимку коммита, а проверки, которым нужна живая машина
# (harness/config/gates-live.yaml), отдельной выборкой `gates.sh --только <живое>`
# по живому дереву, своим журналом. sha стоп-линии — из строки журнала снимка
# «снимок <40 hex> в …»; чисто или нет, говорит строка журнала ворот-итог.jsonl
# с этим sha, режимом «всё» и временем не раньше старта прогона. Писатель
# scripts/stop-line.py получает и журнал живой выборки. Сводная тревога в этом
# режиме идёт без своей карточки: красное несёт стоп-линия.
#
# Чем доказывается: `--selftest` — подставной прогон: красный доходит до владельца,
# зелёный не дёргает, оборванный не считается чистым, идущее обновление пережидается.
#
# Предел: прогон полного набора вырос до ~15 ч, и без предела он наложился бы
# на следующий cron; ключ NIGHTLY_GATES_MAX_MIN (минуты), по пределу — отказ с
# именем последнего гейта.
#
# Запуск: cron, ночью. Метка присмотра: nightly-gates (её срок — ключ
# HEARTBEAT_PERIODS в harness.conf; без срока сторож меток демона не ждёт).
#
# Весь скрипт — одна группа { … }: bash разбирает группу ЦЕЛИКОМ до исполнения,
# и правка файла во время многочасового прогона идущий прогон не задевает
# (оболочка читает скрипт по байтовому смещению —
# [[editing-a-running-bash-script]]). Последняя строка группы — exit: после
# неё оболочка к файлу не возвращается.
{ # весь скрипт в памяти до запуска
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
# shellcheck disable=SC1091
source "$HERE/../../scripts/lib/config.sh"
source "$HERE/../../scripts/lib/say.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
konf_zagruzit

NIGHTLY_GATES_MAX_MIN="${NIGHTLY_GATES_MAX_MIN:-1200}"
NIGHTLY_GATES_UPDATE_WAIT_S="${NIGHTLY_GATES_UPDATE_WAIT_S:-7200}"
PROJECT_DIR="${PROJECT_DIR:-}"
NIGHTLY_GATES_SNAPSHOT="${NIGHTLY_GATES_SNAPSHOT:-0}"
# Снимок коммита папки версии не несёт: ссылки снимка ведут в живую, и ворота судили бы не его.
[ ! -e "$PROJECT_DIR/.harness/current" ] || NIGHTLY_GATES_SNAPSHOT=0
LIVE_NAMES=""
if [ "$NIGHTLY_GATES_SNAPSHOT" = 1 ]; then
    [ -f "$PROJECT_DIR/harness/config/gates-live.yaml" ] && LIVE_NAMES="$(python3 -c 'import sys, yaml
print("|".join(x["проверка"] for x in yaml.safe_load(open(sys.argv[1]))["живое"]))' "$PROJECT_DIR/harness/config/gates-live.yaml")"
    DEFAULT_CMD="bash $PROJECT_DIR/scripts/gates-snapshot.sh --ждать${LIVE_NAMES:+ --кроме \"$LIVE_NAMES\"} --всё"
    # Карточки снимка заводит стоп-линия, и не на всяком прогоне: без своей карточки весть — авария.
    RED_TASK=()
    RED_KIND=авария
else
    DEFAULT_CMD="bash $PROJECT_DIR/scripts/gates.sh --всё"
    RED_TASK=(--task nightly-gates:red)
    RED_KIND=служебное
fi
GATES_CMD="${NIGHTLY_GATES_CMD:-$DEFAULT_CMD}"

# Зелёное гасит задачу модели. Писателя может не быть (раскладка неполна) —
# сторож от этого не падает, а гасит ли карточка, видно по её журналу.
alert_task() {  # $@ = доводы писателя: --resolve <ключ>
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1 || true
}

kanal() {  # $1 = текст владельцу, дальше --task <ключ задачи модели>; молчание канала не роняет прогон
    # Исход отправки ПИШЕТСЯ в журнал. Улика 21.09.2026: первый живой прогон
    # нашёл три красных гейта, а в журнале после итоговой строки не было
    # НИЧЕГО — отправил демон владельцу или промолчал, узнать было нечем.
    # Молчание неотличимо от отправки, а для канала это и есть главный вопрос.
    if [ ! -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
        say "канал: отправителя нет ($PROJECT_DIR/scripts/tg_send.sh) — владелец НЕ извещён"
        return 1
    fi
    if HARNESS_SENDER=harness/demons/nightly-gates.sh bash "$PROJECT_DIR/scripts/tg_send.sh" "$@" >/dev/null 2>&1; then
        say "канал: дверь приняла весть"
        return 0
    fi
    say "канал: ОТКАЗ отправки — владелец НЕ извещён (причина в $LOG_DIR/tg_failures.log)"
    return 1
}

itog_stroka() {  # $1 = журнал прогона; печатает строку итога или пустую
    grep -E '^=== итог' "$1" 2>/dev/null | tail -1
}

krasnyh_v() {  # $1 = строка итога; печатает число красных (пусто, если не разобрал)
    printf '%s' "$1" | sed -n 's/.*красных \([0-9]\+\).*/\1/p' | head -1
}

# Любой выход боевого пути без вердикта — сигнал «прогон закончился без итога»:
# оборванный прогон, падение самого демона (unbound variable, чужая строка) —
# всё сюда, в одно место. «Не смог проверить» и «чисто» — разные ответы
# ([[unreadable-source-turns-check-green]]).
VERDICT=""

snapshot_clean() {  # $1 = sha, $2 = эпоха старта; печатает true|false
    python3 - "$LOG_DIR/ворота-итог.jsonl" "$1" "$2" <<'PYC'
import datetime, json, sys
clean = "false"
try:
    for line in open(sys.argv[1], encoding="utf-8"):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("режим") == "всё" and row.get("sha") == sys.argv[2] \
           and datetime.datetime.fromisoformat(row["ts"]).timestamp() >= int(sys.argv[3]):
            clean = "true" if row.get("чисто") is True else "false"
except OSError:
    pass
print(clean)
PYC
}

update_since() {  # $1 = эпоха; код 0 — после неё началась постановка обновления
    python3 - "$LOG_DIR/обновления.jsonl" "$1" <<'PYU'
import datetime, json, sys
for line in open(sys.argv[1], encoding="utf-8"):
    if '"update.start"' in line and (row := json.loads(line))["data"].get("действие") == "постановка" \
       and datetime.datetime.fromisoformat(row["ts"]).timestamp() >= int(sys.argv[2]):
        sys.exit(0)
sys.exit(1)
PYU
}

report_no_summary() {  # $1 = код выхода демона
    [ -n "$VERDICT" ] && return 0
    say "ОТКАЗ: прогон закончился без итога (код демона $1), журнал $ZHURNAL"
    kanal "Ночной прогон ворот оборвался — итоговой строки нет. Журнал: $(basename "$ZHURNAL")" --вид служебное --task nightly-gates:broken
}

# ── самотест ────────────────────────────────────────────────────────────────
if [ "${1:-}" = "--selftest" ]; then
    T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
    ok=1
    proba() {  # $1 = имя, $2 = ждём, $3 = вышло
        if [ "$2" = "$3" ]; then printf '  ок    %s\n' "$1"
        else printf '  ПЛОХО %s: ждали «%s», вышло «%s»\n' "$1" "$2" "$3"; ok=0; fi
    }
    printf '=== итог: зелёных 105, красных 0 ===\n' > "$T/zelenyj.log"
    printf '=== итог: зелёных 99, красных 6 ===\n' > "$T/krasnyj.log"
    : > "$T/pustoj.log"

    # БОЛЬНОЙ СЛУЧАЙ: прогон КРАСНЫЙ — владелец обязан узнать.
    proba "красный прогон разобран" "6" "$(krasnyh_v "$(itog_stroka "$T/krasnyj.log")")"
    proba "зелёный прогон разобран" "0" "$(krasnyh_v "$(itog_stroka "$T/zelenyj.log")")"
    # БОЛЬНОЙ СЛУЧАЙ: прогон оборвался и итога нет — это НЕ «зелёно».
    proba "оборванный прогон: итога нет" "" "$(itog_stroka "$T/pustoj.log")"

    # Живой путь: подставной прогон, своя метка, свой канал.
    mkdir -p "$T/hb" "$T/proekt/scripts"
    cat > "$T/proekt/scripts/tg_send.sh" <<'TG'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$TG_LOG"
TG
    chmod +x "$T/proekt/scripts/tg_send.sh"
    progon() {  # $1 = что печатает подставной прогон
        : > "$T/tg.log"
        env HEARTBEAT_DIR="$T/hb" LOG_DIR="$T" PROJECT_DIR="$T/proekt" \
            TG_LOG="$T/tg.log" NIGHTLY_GATES_CMD="printf '$1\n'" \
            HARNESS_INSTALL_CONF=/dev/null HARNESS_CONF=/dev/null \
            bash "$(readlink -f "${BASH_SOURCE[0]}")" > "$T/progon.log" 2>&1
    }
    progon '=== итог: зелёных 105, красных 0 ==='
    proba "БОЛЬНОЙ: зелёный прогон владельца НЕ дёргает" "" "$(cat "$T/tg.log")"
    proba "зелёный прогон ставит метку" "есть" \
          "$([ -s "$T/hb/nightly-gates" ] && echo есть || echo нет)"
    rm -f "$T/hb/nightly-gates"
    progon '=== итог: зелёных 99, красных 6 ==='
    proba "БОЛЬНОЙ: красный прогон доходит до владельца" "да" \
          "$(grep -q 'красных 6' "$T/tg.log" && echo да || echo нет)"
    # Метка ставится и на красном: демон ОТРАБОТАЛ, а красное — состояние ворот,
    # а не молчание демона. Иначе сторож меток закричал бы про мёртвый демон
    # поверх настоящей беды и увёл бы от неё.
    proba "красный прогон тоже ставит метку" "есть" \
          "$([ -s "$T/hb/nightly-gates" ] && echo есть || echo нет)"
    proba "исход отправки виден в журнале" "да" \
          "$(grep -q 'канал: дверь приняла весть' "$T/progon.log" && echo да || echo нет)"
    # БОЛЬНОЙ СЛУЧАЙ: отправитель отказал — журнал обязан сказать, что владелец
    # НЕ извещён. Иначе молчание журнала читается как «сказано».
    cat > "$T/proekt/scripts/tg_send.sh" <<'TGBAD'
#!/usr/bin/env bash
exit 1
TGBAD
    chmod +x "$T/proekt/scripts/tg_send.sh"
    progon '=== итог: зелёных 99, красных 6 ==='
    proba "БОЛЬНОЙ: отказ отправки назван, а не проглочен" "да" \
          "$(grep -q 'ОТКАЗ отправки' "$T/progon.log" && echo да || echo нет)"

    # Ночной прогон идёт без кэша: ложный зелёный из кэша живёт не дольше суток.
    : > "$T/tg.log"
    env HEARTBEAT_DIR="$T/hb" LOG_DIR="$T" PROJECT_DIR="$T/proekt" TG_LOG="$T/tg.log" \
        NIGHTLY_GATES_CMD='echo "кэш-ночью=${GATES_NO_CACHE:-нет}"' \
        HARNESS_INSTALL_CONF=/dev/null HARNESS_CONF=/dev/null \
        bash "$(readlink -f "${BASH_SOURCE[0]}")" > "$T/progon.log" 2>&1
    proba "ночной прогон получает GATES_NO_CACHE=1" "да" \
          "$(grep -q 'кэш-ночью=1' "$T"/nightly-gates-*.log && echo да || echo нет)"

    # Постановка обновления: снимок, снятый посреди неё, держит прежний код против нового
    # пакета и эталона. Замок держит самотест, начало прогона и конец постановки — в общем следе.
    s_postanovkoj() {  # $1 = сколько секунд идёт постановка (0 — замок лежит свободным), $2 = предел ожидания
        : > "$T/sled"; : > "$T/tg.log"; : > "$T/vzjat"
        mkdir -p "$T/locks"; : >> "$T/locks/update.lock"
        if [ "$1" != 0 ]; then
            flock "$T/locks/update.lock" bash -c "echo да > '$T/vzjat'; sleep $1; echo постановка >> '$T/sled'" &
            until [ -s "$T/vzjat" ]; do sleep 0.05; done
        fi
        env HEARTBEAT_DIR="$T/hb" LOG_DIR="$T" PROJECT_DIR="$T/proekt" TG_LOG="$T/tg.log" \
            NIGHTLY_GATES_UPDATE_WAIT_S="$2" HARNESS_INSTALL_CONF=/dev/null HARNESS_CONF=/dev/null \
            NIGHTLY_GATES_CMD="echo ворота >> $T/sled; echo '=== итог: зелёных 1, красных 0 ==='" \
            bash "$(readlink -f "${BASH_SOURCE[0]}")" > "$T/progon.log" 2>&1
        KOD=$?
        wait
        SLED="$KOD $(paste -sd' ' "$T/sled")"
    }
    cat > "$T/proekt/scripts/tg_send.sh" <<'TG'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$TG_LOG"
TG
    s_postanovkoj 0 60
    proba "замок обновления свободен: прогон сразу, без ожидания" "0 ворота 0" \
          "$SLED $(grep -c 'жду до' "$T/progon.log")"
    s_postanovkoj 2 60
    proba "БОЛЬНОЙ: идёт обновление — прогон начат после его конца" "0 постановка ворота" "$SLED"
    s_postanovkoj 5 1
    proba "БОЛЬНОЙ: обновления не дождались — прогона нет, весть ушла" "1 постановка 1" \
          "$SLED $(grep -c 'Ночного прогона ворот не было' "$T/tg.log")"

    # Обновление, начатое после снимка: замок к началу прогона был свободен, виден только журнал.
    s_obnovleniem() {  # $1 = сдвиг начала постановки от начала прогона, с
        : > "$T/tg.log"
        printf '{"ts": "%s", "event": "update.start", "data": {"действие": "постановка"}}\n' \
            "$(date -d "$1 seconds" -Iseconds)" > "$T/обновления.jsonl"
        progon '=== итог: зелёных 99, красных 6 ==='
        grep -c 'ставилось обновление' "$T/tg.log"
    }
    proba "БОЛЬНОЙ: обновление начато посреди прогона — весть о красных это называет" "1" "$(s_obnovleniem 30)"
    proba "обновление было до прогона — весть о нём молчит" "0" "$(s_obnovleniem -3600)"

    [ "$ok" = 1 ] && { echo "САМОТЕСТ ПРОЙДЕН: 15 путей, из них 7 больных"; exit 0; }
    echo "САМОТЕСТ ПРОВАЛЕН"; exit 1
fi

# Установщик гоняет демон в env -i только затем, чтобы увидеть, что он запускается.
# Подмена команды прогона (`true`) давала пустой итог и тревогу «прогон оборвался»
# владельцу; флаг выходит ДО боевого пути: ни итога, ни тревог, ни --resolve.
if [ "${NIGHTLY_GATES_PROBE_ONLY:-}" = 1 ]; then
    say "проверка запускаемости"
    exit 0
fi

# Недельный прогон (scripts/weekly-gates.py) гонит тот же набор; таймер суточного снимает только root,
# поэтому уступает сам демон. Метка — чтобы сторож меток не звал его мёртвым.
if [ "${WEEKLY_GATES_ENABLED:-}" = 1 ]; then
    mkdir -p "$HEARTBEAT_DIR"
    date -Is > "$HEARTBEAT_DIR/nightly-gates"
    say "полный прогон ведёт недельный (WEEKLY_GATES_ENABLED=1) — суточного нет"
    exit 0
fi

# ── боевой путь ─────────────────────────────────────────────────────────────
: "${PROJECT_DIR:?пуст PROJECT_DIR}"
# Пробный прогон с LOG_DIR из окружения не кладёт журналы ВНУТРЬ боевого: ворота,
# что обходят LOG_DIR рекурсивно («журналы: диск» и соседи), судили бы чужие
# .jsonl и краснели — так уже было с пробным прогоном. Боевой — то, что
# назвали конфиги без окружения; равенство ему — обычный ночной.
LIVE_LOG_DIR="$(unset LOG_DIR; konf_zagruzit; printf '%s' "$LOG_DIR")"
case "$(readlink -m "$LOG_DIR")" in
    "$(readlink -m "$LIVE_LOG_DIR")"/*)
        echo "nightly-gates: LOG_DIR $LOG_DIR под боевым LOG_DIR $LIVE_LOG_DIR — ворота, что обходят журналы, судили бы пробный прогон; отказ" >&2
        exit 2 ;;
esac
# Постановка обновления меняет пакет и эталон личности, а снимок держит прежний код: ворота,
# снятые посреди неё, краснеют ложно. Замок не удерживаем: многочасовой прогон запер бы обновление.
UPDATE_LOCK="$LOG_DIR/locks/update.lock"
if [ -e "$UPDATE_LOCK" ] && ! flock -n "$UPDATE_LOCK" true; then
    say "идёт постановка обновления — жду до $NIGHTLY_GATES_UPDATE_WAIT_S с"
    if ! flock -w "$NIGHTLY_GATES_UPDATE_WAIT_S" "$UPDATE_LOCK" true; then
        say "ОТКАЗ: постановка обновления не кончилась за $NIGHTLY_GATES_UPDATE_WAIT_S с, прогона нет"
        kanal "Ночного прогона ворот не было: постановка обновления идёт дольше $((NIGHTLY_GATES_UPDATE_WAIT_S / 60)) мин" --вид служебное --task nightly-gates:broken
        exit 1
    fi
fi
ZHURNAL="$LOG_DIR/nightly-gates-$(date +%Y%m%d).log"
say "полный прогон ворот: $GATES_CMD"
START_TS=$(date +%s)
# Раз в сутки полный прогон без запомненного: гасит ложный зелёный кэша дневных прогонов.
export GATES_NO_CACHE=1
# Место пула прогон держит не дольше предела пула: без этого ночь гасла бы по дневному сроку проб.
# Пул считает целые минуты, а предел ночи бывает дробным: округление вверх.
HEAVY_SLOT_MAX_MIN="$(LC_ALL=C awk -v m="$NIGHTLY_GATES_MAX_MIN" 'BEGIN { print int(m) + (m > int(m)) }')"
export HEAVY_SLOT_MAX_MIN
trap 'report_no_summary $?' EXIT
timeout -k 60 "${NIGHTLY_GATES_MAX_MIN}m" bash -c "cd '$PROJECT_DIR' && $GATES_CMD" > "$ZHURNAL" 2>&1
RC=$?

ITOG="$(itog_stroka "$ZHURNAL")"
mkdir -p "$HEARTBEAT_DIR"
date -Is > "$HEARTBEAT_DIR/nightly-gates"

if [ -z "$ITOG" ] && { [ "$RC" = 124 ] || [ "$RC" = 137 ]; }; then
    LAST_GATE="$(grep -E '^  (ок|ПЛОХО|жёлтый) · ' "$ZHURNAL" | tail -1 | sed -E 's/^  (ок|ПЛОХО|жёлтый) · //; s/ (—|\(код).*//')"
    VERDICT=limit
    # Код 124 даёт и предел внутри прогона — места пула или самих ворот: назван тот, что сработал.
    INNER_S="$(sed -nE 's/^=== ворота превысили общий предел ([0-9]+) с .*/\1/p; s/^heavy-slot: прогон держал место .* дольше ([0-9]+) с .*/\1/p' "$ZHURNAL" | tail -1)"
    LIMIT_WORDS="${NIGHTLY_GATES_MAX_MIN} мин"
    [ -z "$INNER_S" ] || LIMIT_WORDS="$((INNER_S / 60)) мин"
    say "ОТКАЗ: прогон упёрся в предел $LIMIT_WORDS, последний гейт: ${LAST_GATE:-нет}"
    kanal "Ночной прогон ворот упёрся в предел $LIMIT_WORDS и остановлен. Последний гейт: ${LAST_GATE:-нет}. Журнал: $(basename "$ZHURNAL")" --вид служебное --task nightly-gates:broken
    exit 1
fi

# Итога нет — выход без вердикта, сигнал даёт report_no_summary.
[ -n "$ITOG" ] || exit 1

VERDICT=summary
say "$ITOG за $(( ($(date +%s) - START_TS) / 60 )) мин"
# broken = «прогон оборван»: итог получен, значит оборван не был, при любом числе красных;
# red — отдельная тревога, её снимает только прогон без красных.
alert_task --resolve nightly-gates:broken
LIVE_ZHURNAL="$LOG_DIR/nightly-gates-live-$(date +%Y%m%d).log"
LIVE_ARGS=()
LIVE_LOGS=()
if [ -n "$LIVE_NAMES" ]; then
    LIVE_LIMIT="${NIGHTLY_GATES_MAX_MIN}m"  # тот же предел; отдельное имя — чтобы строка предела основного прогона была в файле одна
    timeout -k 60 "$LIVE_LIMIT" bash -c "cd '$PROJECT_DIR' && bash scripts/gates.sh --только \"$LIVE_NAMES\" --всё" > "$LIVE_ZHURNAL" 2>&1
    LIVE_ARGS=(--живой-журнал "$LIVE_ZHURNAL")
    LIVE_LOGS=("$LIVE_ZHURNAL")
    if [ -z "$(itog_stroka "$LIVE_ZHURNAL")" ]; then
        kanal "Живая выборка ночных ворот без итога. Журнал: $(basename "$LIVE_ZHURNAL")" --вид служебное --task nightly-gates:broken
    fi
fi
[ "$NIGHTLY_GATES_SNAPSHOT" = 1 ] && alert_task --resolve nightly-gates:red
KRASNYH="$(krasnyh_v "$ITOG")"
SVODKA="$ITOG"
KARANTIN_IMENA=""
KARANTIN_STROKA=""
# Строка суда карантина (scripts/gates-quarantine.py) — тревогу судит она:
# известные поломки под годной записью владельца не будят, а «ПЛОХО ·» ворота
# печатают и для них, поэтому имена карантинных вычитаются из вести.
QUAR="$(grep -E '^=== карантин' "$ZHURNAL" | tail -1)"
if [ -n "$QUAR" ]; then
    q_chislo() { printf '%s' "$QUAR" | sed -n "s/.*$1 \([0-9]\+\).*/\1/p"; }
    NOVYH="$(q_chislo 'новых красных')"; BED="$(q_chislo 'бед карантина')"
    # Не разобрал строку суда — это не «чисто»: тревога.
    KRASNYH=$(( ${NOVYH:-1} + ${BED:-0} ))
    SVODKA="новых красных ${NOVYH:-не разобрал}, бед карантина ${BED:-не разобрал} (всего красных $(q_chislo 'красных всего'))"
    KARANTIN_STROKA="
В карантине $(q_chislo 'в карантине')"
    KARANTIN_IMENA="$(grep -E '^  карантин · .* — красный' "$ZHURNAL" | sed 's/^  карантин · //; s/ — красный.*//')"
elif [ "$RC" != 0 ] && [ "${KRASNYH:-0}" = 0 ]; then
    # Ворота кончаются кодом суда карантина; ненулевой код без его строки при
    # «красных 0» — значит, упал сам суд, и тишина спрятала бы поломку.
    KRASNYH=1
    SVODKA="$ITOG, но код ворот $RC и нет строки суда карантина"
fi
if [ "$NIGHTLY_GATES_SNAPSHOT" = 1 ]; then
    SNAP_SHA="$(sed -n 's/^снимок \([0-9a-f]\{40\}\) в .*/\1/p' "$ZHURNAL" | head -1)"
    if [ ! -f "$PROJECT_DIR/scripts/stop-line.py" ]; then
        say "стоп-линия: писателя нет ($PROJECT_DIR/scripts/stop-line.py)"
    elif [ -z "$SNAP_SHA" ]; then
        say "стоп-линия: sha снимка нет — писатель не позван"
    else
        CLEAN="$(snapshot_clean "$SNAP_SHA" "$START_TS")"
        say "$(python3 "$PROJECT_DIR/scripts/stop-line.py" --источник ночной --sha "$SNAP_SHA" --чисто "$CLEAN" --журнал "$ZHURNAL" "${LIVE_ARGS[@]}" 2>&1 | tail -1)"
    fi
fi
# Десятки имён перерастают потолок правил переписки, и дверь отвергает всю весть;
# полный список — в журнале, который она называет.
NAMES_IN_MESSAGE=10
LIVE_RED=0
[ "${#LIVE_LOGS[@]}" -gt 0 ] && LIVE_RED="$(grep -cE '^  ПЛОХО ·' "${LIVE_LOGS[@]}")"
KRASNYH=$(( ${KRASNYH:-0} + LIVE_RED ))
if [ "${KRASNYH:-0}" -gt 0 ]; then
    IMENA="$(grep -hE '^  ПЛОХО ·' "$ZHURNAL" "${LIVE_LOGS[@]}" | sed 's/^  ПЛОХО · //; s/ (код.*//' \
        | awk -v skip="$KARANTIN_IMENA" 'BEGIN { n = split(skip, a, "\n"); for (i = 1; i <= n; i++) s[a[i]] = 1 } !($0 in s)')"
    MORE=$(( $(wc -l <<< "$IMENA") - NAMES_IN_MESSAGE ))
    IMENA="$(head -n "$NAMES_IN_MESSAGE" <<< "$IMENA" | paste -sd, -)"
    [ "$MORE" -le 0 ] || IMENA="$IMENA и ещё $MORE"
    # Снимок держит прежний код, а пакет и эталон личности обновление сменило под ним.
    UPDATE_NOTE=""
    if update_since "$START_TS" 2>/dev/null; then
        UPDATE_NOTE="
Во время прогона ставилось обновление: часть красных может быть ложной"
        say "во время прогона ставилось обновление — часть красных может быть ложной"
    fi
    kanal "Ночной прогон ворот: $SVODKA
Красные: ${IMENA:-не разобрал}$KARANTIN_STROKA$UPDATE_NOTE
Журнал: $(basename "$ZHURNAL")" --вид "$RED_KIND" "${RED_TASK[@]}"
else
    say "красных нет — владельца не беспокою"
    alert_task --resolve nightly-gates:red
fi
exit 0
}
