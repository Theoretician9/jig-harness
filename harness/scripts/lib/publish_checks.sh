#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — чек-лист выпуска: быстрые замки одним списком до ворот.
# Только функции: доводы, замки хода и порядок стадий — в точке входа, она же подключает файл.

checklist_add() { # $1=метка замка $2=вывод отказа: первая строка — суть, остальное — подробности
    local first rest
    # Суть — первая строка «ОТКАЗ…»: перед ней судья мог напечатать справку (номер выпуска).
    first=$(printf '%s\n' "$2" | grep -m1 '^ОТКАЗ') || first=$(printf '%s\n' "$2" | head -1)
    rest=$(printf '%s\n' "$2" | grep -vxF -- "$first" | sed '/^$/d')
    first="${first#ОТКАЗ: }"; first="${first#"$1" · }"
    CHECKLIST_FINDINGS+=("$1 — $first${rest:+$'\n'$rest}")
}

checklist_run() { # $1=метка замка $2…=команда: зелёный вывод — строкой, красный — находкой
    local label="$1" out
    shift
    if out=$("$@" 2>&1); then [ -z "$out" ] || printf '%s\n' "$out"; else checklist_add "$label" "$out"; fi
}

checklist_sborka_locks() { # $1=сборка $2=пакет $3=паспорт
    CHECKLIST_BUILD="$1"
    checklist_run "замок 5" lock_secrets "$1"
    checklist_run "замок 6" anonymize_changelog "$1"
    local before=${#CHECKLIST_FINDINGS[@]}
    # История публичной ветки судится только предупреждением и ищется минуты: чек-листу — дерево.
    checklist_run "замок 6" lock_clean "$1" "$2" "$3" "сборке" --без-истории
    local trace_found=$(( ${#CHECKLIST_FINDINGS[@]} - before ))
    checklist_run "замок 6в" judge_release_notes "$1" "$2"
    checklist_run "замок 6д" lock_release_rights "$1"
    if git -C "$1" diff --cached --quiet; then
        say "замок 6б · в сборке нового нет — заметки релиза не судятся"
        return 0
    fi
    checklist_run "замок 6б" release_version_write "$1" "$2"
    # След в дереве сборки красит и второй суд чистоты: та же причина — не вторая находка.
    if [ "$trace_found" != 0 ]; then
        say "замок 6б · не судится: след в сборке уже назван замком 6"
        return 0
    fi
    checklist_run "замок 6б" lock_clean "$1" "$2" "$3" "заметках релиза" --без-истории
}

checklist_train_consent() { # → 0 допуск поезда есть, 1 нет по существу, 2 вызов упал; ответ — в CHECKLIST_CONSENT_OUT
    local try rc slice=()
    [ -z "$TRAIN_SLICE_PACKAGE" ] || slice=(--срез "$TRAIN_SLICE_PACKAGE")
    for try in $(seq "$CHECKLIST_CONSENT_TRIES"); do
        [ "$try" = 1 ] || sleep "$CHECKLIST_CONSENT_PAUSE_SEC"
        CHECKLIST_CONSENT_OUT=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие публикация \
              --только-согласие --публикация "$PACKAGE_DIR" --поезд-итог "${slice[@]}" 2>&1); rc=$?
        if [ "$rc" = 0 ] && printf '%s\n' "$CHECKLIST_CONSENT_OUT" | grep -qxF 'основание: согласие поезда'; then
            return 0
        fi
        if [ "$rc" -le 1 ] && ! printf '%s\n' "$CHECKLIST_CONSENT_OUT" | grep -qE '^Traceback|срез не посчитан'; then
            return 1
        fi
    done
    return 2
}

# Непроверенные одной строкой «N: id, id»: первую строку находки несут train.step и сообщение
# владельцу «Поезд не ушёл», а список ниже неё туда не доходит.
pending_brief() { # $1=строки непроверенных «id (статус …)»
    printf '%s: %s' "$(printf '%s\n' "$1" | grep -c .)" "$(printf '%s\n' "$1" | awk 'NF {print $1}' | paste -sd, - | sed 's/,/, /g')"
}

# Замок 3 поезда: поезд едет сам, без слова владельца на выпуск и без срока согласия (ORDERS
# 03.12–04.12), поэтому запись пропуска ему не основание. Непроверенное он оглашает при согласии
# поезда (бой — спека поезда §5.2); без него замок 3 боя откажет после ворот — находка сейчас.
checklist_train_status() { # $1=непроверенные
    local why
    checklist_train_consent
    case $? in
        0) say "замок 3 · поезд: непроверенных $(printf '%s\n' "$1" | grep -c .) — огласятся по согласию поезда; done не ставится"
           return ;;
        1) why=$(printf '%s\n' "$CHECKLIST_CONSENT_OUT" | sed -n 's/^(поезд не допущен: \(.*\) — дальше как обычная публикация)$/\1/p' | head -1)
           [ -n "$why" ] || why=$(printf '%s\n' "$CHECKLIST_CONSENT_OUT" | grep -v '^[[:space:]]*$' | grep -v '^предмет: ' | tail -1)
           checklist_add "замок 3" "поезд без согласия поезда (${why:-судья причины не назвал}) — замок 3 откажет после ворот; задачи без проверки владельца $(pending_brief "$1")
$(printf '%s\n' "$1" | sed 's/^/  • /')" ;;
        *) checklist_add "замок 3" "вызов согласия поезда упал (попыток $CHECKLIST_CONSENT_TRIES): $(printf '%s' "$CHECKLIST_CONSENT_OUT" | tail -c 300 | tr '\n' ' ') — задачи без проверки владельца $(pending_brief "$1")
$(printf '%s\n' "$1" | sed 's/^/  • /')" ;;
    esac
}

# Оценка длины поезда: наибольший из недавних ходов (не меньше пола) плюс ожидание замка очереди слияния.
# → CHECKLIST_TRAIN_EST_SEC; части — в TRAIN_LENGTH_*_SEC, чтобы находка называла ожидание очереди.
checklist_train_estimate() {
    TRAIN_LENGTH_HISTORY_SEC=$(train_journal_longest_sec "$LOG_DIR/$TRAIN_JOURNAL")
    TRAIN_LENGTH_QUEUE_SEC=$(( ${MERGE_QUEUE_WAIT_MIN:-30} * 60 ))
    [[ "$TRAIN_LENGTH_HISTORY_SEC" =~ ^[0-9]+$ ]] || TRAIN_LENGTH_HISTORY_SEC=0
    [ "$TRAIN_LENGTH_HISTORY_SEC" -ge "$CHECKLIST_WAIVER_MARGIN_SEC" ] || TRAIN_LENGTH_HISTORY_SEC=$CHECKLIST_WAIVER_MARGIN_SEC
    CHECKLIST_TRAIN_EST_SEC=$(( TRAIN_LENGTH_HISTORY_SEC + TRAIN_LENGTH_QUEUE_SEC ))
}

# Замок 3: непроверенные задачи диапазона. Поезд судит checklist_train_status; прочим ходам пропуск
# по записи слова владельца годен, если переживёт ворота поезда. Не пишет в канал и журнал
# публикации: пропуск здесь не тратится.
checklist_status_lock() { # $1=ход: поезд | проверка | список
    local pending until_epoch slovo left
    public_cutoff_point
    if [ -z "$SINCE" ]; then
        checklist_add "замок 3" "публичной ветки «$PUBLIC_BRANCH» ещё нет — точку отсечки называет владелец"; return
    fi
    pending=$(непроверенные_с "$SINCE" | sed '/^[[:space:]]*$/d')
    if printf '%s' "$pending" | grep -q "ОТКАЗ-ИСТОРИИ"; then
        checklist_add "замок 3" "историю проекта прочитать не удалось — судить не по чему"; return
    fi
    if printf '%s' "$pending" | grep -q "НЕТ-PyYAML"; then
        checklist_add "замок 3" "нет PyYAML — статусы задач проверить нечем"; return
    fi
    if [ -z "$pending" ]; then say "замок 3 · все задачи диапазона проверены владельцем"; return; fi
    if [ "$1" = "поезд" ]; then checklist_train_status "$pending"; return; fi
    checklist_train_estimate
    if slovo=$(proverit_zapis_propuska "$LOG_DIR" 2>/dev/null); then
        until_epoch=$(python3 -I -c 'import json,sys; print(int(json.load(open(sys.argv[1], encoding="utf-8"))["до"]))' \
                      "$LOG_DIR/publish-gates-waiver.json")
        left=$(( until_epoch - $(date +%s) ))
        if [ "$left" -ge "$CHECKLIST_TRAIN_EST_SEC" ]; then
            say "замок 3 · статусы пропущены по слову владельца «$slovo», запись годна до $(date -d "@$until_epoch" +%H:%M); непроверенных: $(printf '%s\n' "$pending" | grep -c .)"
            return
        fi
        checklist_add "замок 3" "запись о пропуске ворот истекает в $(date -d "@$until_epoch" +%H:%M) — раньше конца поезда (оценка $(( CHECKLIST_TRAIN_EST_SEC / 60 )) мин, из них ожидание очереди слияния $(( TRAIN_LENGTH_QUEUE_SEC / 60 )) мин); задачи без проверки владельца $(pending_brief "$pending")
$(printf '%s\n' "$pending" | sed 's/^/  • /')"
        return
    fi
    checklist_add "замок 3" "в публичную ветку попали бы задачи, которых владелец не проверял: $(pending_brief "$pending")
$(printf '%s\n' "$pending" | sed 's/^/  • /')"
}

# Живое на машине (журналы, процессы, индекс) по разнице «прошлый выпуск..master проекта» — та же
# выборка, что train_live после ворот. Красное живое держит поезд после 80 минут ворот; здесь оно
# видно за минуты. Прошлого выпуска нет — судить не по чему, находки нет.
checklist_live() {
    local saved_slice="$TRAIN_SLICE_PROJECT" saved_package="$TRAIN_SLICE_PACKAGE" saved_tag="$TRAIN_PREV_TAG" saved_prev="$TRAIN_PREV_PROJECT" \
          saved_link="$TRAIN_PREV_LINK" saved_red="$TRAIN_LIVE_RED_NAMES" saved_quar="$TRAIN_LIVE_QUARANTINED_NAMES" rc log
    if ! train_previous_release "$LOG_DIR"; then
        say "живое · прошлого выпуска нет — разницу судить не с чем"
    elif ! train_cut_slice "$LOG_DIR" > /dev/null; then
        checklist_add "живое" "срез поезда не выбран — разницу «прошлый выпуск..срез» судить не с чем"
    else
        log="$LOG_DIR/release-checklist-live-$(date +%Y%m%d-%H%M%S)-$BASHPID.log"
        train_live "$log"; rc=$?
        case "$rc" in
            0) ;;
            2) checklist_add "живое" "живая выборка на машине не дошла (предел выбора или сбой выбора); журнал: $log" ;;
            *) checklist_add "живое" "красное живое на машине: ${TRAIN_LIVE_RED_NAMES:-код ворот без имён}; журнал: $log" ;;
        esac
    fi
    TRAIN_SLICE_PROJECT="$saved_slice" TRAIN_SLICE_PACKAGE="$saved_package" TRAIN_PREV_TAG="$saved_tag" TRAIN_PREV_PROJECT="$saved_prev"
    TRAIN_PREV_LINK="$saved_link" TRAIN_LIVE_RED_NAMES="$saved_red" TRAIN_LIVE_QUARANTINED_NAMES="$saved_quar"
}

# Замок 2: для поезда кнопка просится после ворот, на срез, — до них согласие лишь сведение;
# проверка без поезда судит согласие на HEAD пакета сразу.
checklist_consent_lock() { # $1=ход: поезд | проверка | список
    local out
    if out=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие публикация \
             --только-согласие --публикация "$PACKAGE_DIR" 2>&1); then
        say "замок 2 · согласие владельца на публикацию есть"
    elif [ "$1" = "проверка" ]; then
        checklist_add "замок 2" "$out"
    else
        # Причина судьи — в строку: без неё «согласия нет» на стенде нельзя было отличить от сбоя носителя.
        say "замок 2 · согласия пока нет — поезд просит кнопку после ворот, на срез ($(printf '%s' "$out" | tail -1))"
    fi
}

# Сборка с дешёвыми замками (4, 5, 6, 6в, 6б); отказ сборки — находка. → 1, если файла вывода нет.
checklist_build() {
    local out rc
    out=$(mktemp -t publish-checklist-XXXXXX) || { say "ОТКАЗ: временный файл чек-листа не создан"; return 1; }
    CLEANUP_DIRS+=("$out")
    # Без подоболочки: находки копит та же оболочка, что печатает итог.
    build_in_scratch --чек-лист > "$out"; rc=$?
    if [ "$rc" != 0 ]; then checklist_add "замок 4 (сборка)" "$(cat "$out")"; else cat "$out"; fi
    rm -f "$out"
}

# → 0 находок нет, 1 есть; печатает пройденные пункты, итог и ПОД итогом нумерованные находки.
release_checklist() { # $1=ход: поезд | проверка | список
    local t0 rc n=0 f out
    t0=$(date +%s)
    CHECKLIST_FINDINGS=()
    say "=== чек-лист выпуска: быстрые замки до ворот ==="
    train_stage чек-лист начало
    checklist_build || return 1
    # Пакет ушёл вперёд за ход сборки — сборка устарела, а не грязна: пересобрать и судить свежую.
    if printf '%s\n' "${CHECKLIST_FINDINGS[@]}" | grep -q 'остатки прошлой сборки'; then
        say "сборка устарела: пакет ушёл вперёд — пересобираю и сужу свежую"
        rm -rf "$CHECKLIST_BUILD"
        CHECKLIST_FINDINGS=()
        checklist_build || return 1
    fi
    # Срок карантина держит очередь (П2б): здесь только тревога смене, находкой не бывает.
    python3 -I "$SCRIPTS_REAL/gates-quarantine.py" --сроки \
        --карантин "$PROJECT_DIR/harness/config/gates-quarantine.yaml" --карта "$PROJECT_DIR/dev-map.yaml" \
        || say "  тревога · сроки карантина: суд вернул $? — поезд не держит, срок держит очередь"
    checklist_status_lock "$1"
    checklist_consent_lock "$1"
    # Тяжёлое — последним и только при чистых дешёвых: находка 6в не ждёт часа типовой копии.
    if [ "${#CHECKLIST_FINDINGS[@]}" = 0 ] && [ -d "$CHECKLIST_BUILD" ]; then
        checklist_run "замок 6г" lock_typical_reds "$CHECKLIST_BUILD"
    fi
    if [ "${#CHECKLIST_FINDINGS[@]}" = 0 ]; then checklist_live
    else say "живое · отложено: есть находки дешёвых замков — сначала их"; fi
    # Полный стенд 6г поезда — уже не чек-лист, а своя стадия рядом с воротами: конец чек-листа — здесь.
    train_stage чек-лист конец "$(( ${#CHECKLIST_FINDINGS[@]} > 0 ))" находок "${#CHECKLIST_FINDINGS[@]}"
    [ "$1" != поезд ] || [ "${#CHECKLIST_FINDINGS[@]}" != 0 ] || train_await_pack "${LOG_DIR:-}"
    if [ "${#CHECKLIST_FINDINGS[@]}" != 0 ]; then
        say "замок 6г · отложен: есть находки дешёвых замков — сначала их"
    elif [ -d "$CHECKLIST_BUILD" ] && [ "$1" = поезд ]; then
        typical_background_start "$CHECKLIST_BUILD"; CHECKLIST_BUILD=""
    elif [ -d "$CHECKLIST_BUILD" ]; then
        checklist_run "замок 6г" lock_typical_copy "$CHECKLIST_BUILD"
    fi
    rm -rf "$CHECKLIST_BUILD"
    say "=== чек-лист выпуска: находок ${#CHECKLIST_FINDINGS[@]}, секунд $(( $(date +%s) - t0 )) ==="
    for f in "${CHECKLIST_FINDINGS[@]}"; do
        n=$((n + 1))
        printf '%s. %s\n' "$n" "$(printf '%s' "$f" | sed '2,$s/^/   /')"
    done
    [ "${#CHECKLIST_FINDINGS[@]}" = 0 ]
}
