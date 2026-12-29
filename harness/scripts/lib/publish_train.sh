#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — поезд выпусков: замок поезда, срез, живая выборка ворот, запись хода и стадий.
# Только функции: доводы, замки хода, самотест и порядок стадий — в точке входа, она же подключает файл.

take_train_lock() { # $1=каталог журнала → 0 взят, 1 отказ
    # BASHPID — до подстановки процесса: внутри неё он уже pid самого держателя.
    local fd answer owner=$BASHPID
    exec {fd}< <(exec python3 -I -c "$TRAIN_LOCK_HOLDER_PY" "$1/$TRAIN_LOCK_NAME" "$owner" 2>&1)
    TRAIN_LOCK_HOLDER=$!
    read -r -u "$fd" answer
    exec {fd}<&-
    [ "$answer" = взят ] && return 0
    TRAIN_LOCK_HOLDER=""
    case "$answer" in
        занято) say "ОТКАЗ: поезд уже идёт — замок $1/$TRAIN_LOCK_NAME занят другим ходом" ;;
        *) say "ОТКАЗ: замок поезда $1/$TRAIN_LOCK_NAME ${answer:-не взят}" ;;
    esac
    return 1
}

release_train_lock() {
    [ -n "$TRAIN_LOCK_HOLDER" ] || return 0
    kill "$TRAIN_LOCK_HOLDER" 2>/dev/null
    wait "$TRAIN_LOCK_HOLDER" 2>/dev/null
    TRAIN_LOCK_HOLDER=""
}

# Значения журнала поезда не охраняются, а идут в git и в bash -c ядра: годен только коммит проекта.
train_commit_ok() { # $1=значение → 0 — 40 hex и коммит проекта
    [[ "$1" =~ ^[0-9a-f]{40}$ ]] && git -C "$PROJECT_DIR" cat-file -e "$1^{commit}" 2>/dev/null
}

# Ворота судят срез в своём дереве: живое дерево проекта очередь двигает, пока они идут.
train_slice_tree() { # → TRAIN_TREE; 1 — отказ
    local where="$PROJECT_DIR/.claude/worktrees"
    if ! { mkdir -p "$where" && TRAIN_TREE=$(mktemp -d "$where/release-train-XXXXXX"); }; then
        TRAIN_TREE=""; say "ОТКАЗ: каталог дерева среза в $where не создан"; return 1
    fi
    git -C "$PROJECT_DIR" worktree add -q --detach "$TRAIN_TREE" "$TRAIN_SLICE_PROJECT" > /dev/null 2>&1 && return 0
    say "ОТКАЗ: дерево проекта на срезе ${TRAIN_SLICE_PROJECT:0:12} не создано"
    train_slice_tree_remove
    return 1
}

train_slice_tree_remove() {
    [ -n "$TRAIN_TREE" ] || return 0
    git -C "$PROJECT_DIR" worktree remove --force "$TRAIN_TREE" > /dev/null 2>&1 \
        || rmdir "$TRAIN_TREE" 2> /dev/null
    TRAIN_TREE=""
}

# Ход, убитый KILL, ловушку выхода не исполняет, и его дерево среза остаётся. Под замком поезда
# другого живого хода нет, поэтому каждое release-train-* — сирота: снять его и регистрации без каталога.
train_sweep_trees() {
    local tree
    for tree in "$PROJECT_DIR/.claude/worktrees"/release-train-*; do
        [ -e "$tree" ] || continue
        git -C "$PROJECT_DIR" worktree remove --force "$tree" > /dev/null 2>&1 || rmdir "$tree" 2> /dev/null
    done
    git -C "$PROJECT_DIR" worktree prune > /dev/null 2>&1
}

# Наибольшая длина хода (секунды.всего) среди последних пяти ходов поезда этого скрипта: чем
# мерить, переживёт ли запись пропуска следующий поезд. Нет журнала или записей — 0.
train_journal_longest_sec() { # $1=журнал → секунды
    python3 -I - "$1" <<'PY'
import json, sys
наибольшее, ходы = 0, []
try:
    строки = open(sys.argv[1], encoding="utf-8").read().splitlines()
except OSError:
    строки = []
for строка in строки:
    try:
        з = json.loads(строка)
        if з["event"] == "train.step" and з["src"] == "scripts/publish.sh":
            ходы.append(з["data"]["секунды"]["всего"])
    except (ValueError, KeyError, TypeError):
        continue
for секунд in ходы[-5:]:
    if isinstance(секунд, (int, float)):
        наибольшее = max(наибольшее, секунд)
print(int(наибольшее))
PY
}

# Прошлый выпуск — последний тег публичной ветки; коммит проекта, из которого он собран, —
# по записи поезда, а выпуски до поезда пары не записали: тогда последний master проекта до
# времени тега. Судья один на publish.sh и release-train.py (lib/train_journal.py), копии нет.
train_previous_release() { # $1=каталог журнала → TRAIN_PREV_*; 1 — прошлого выпуска нет
    local found
    found=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" previous "$1/$TRAIN_JOURNAL" "$PROJECT_DIR" \
        "${PUBLIC_BUILD_DIR:-}" "${PUBLIC_REMOTE:-}" "${PUBLIC_BRANCH:-}") || return 1
    IFS='|' read -r TRAIN_PREV_TAG TRAIN_PREV_PROJECT _ TRAIN_PREV_LINK <<< "$found"
    [ -n "$TRAIN_PREV_TAG" ] && [ -n "$TRAIN_PREV_PROJECT" ]
}

# Журнал поезда даёт срез проекта для названного среза пакета: замок очереди слияния не нужен.
train_pair_in_journal() { # $1=каталог журнала $2=sha пакета из довода → 0 пара есть
    [ -n "$2" ] || return 1
    local sha
    sha=$(git -C "$PACKAGE_DIR" rev-parse --verify -q "$2^{commit}") || return 1
    timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" pair "$1/$TRAIN_JOURNAL" "$sha" > /dev/null
}

# Срез пакета — довод (после кнопки) или HEAD; срез проекта — из записи хода, резавшего этот
# срез, иначе HEAD master (выбор один на двоих: train_journal.cut_slice). Влитое после среза
# едет следующим поездом.
train_cut_slice() { # $1=каталог журнала $2=sha пакета из довода (пусто — HEAD) → 0, 1 отказ
    local head after cut
    head=$(git -C "$PACKAGE_DIR" rev-parse --verify -q HEAD) || { say "ОТКАЗ: HEAD пакета $PACKAGE_DIR не прочитан"; return 1; }
    cut=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" cut "$1/$TRAIN_JOURNAL" \
        "$PROJECT_DIR" "$PACKAGE_DIR" ${2:+"$2"}) || { say "${cut:-ОТКАЗ: срез поезда не выбран}"; return 1; }
    IFS='|' read -r TRAIN_SLICE_PROJECT TRAIN_SLICE_PACKAGE <<< "$cut"
    say "срез: проект $TRAIN_SLICE_PROJECT, пакет $TRAIN_SLICE_PACKAGE"
    after=$(git -C "$PACKAGE_DIR" rev-list --count "$TRAIN_SLICE_PACKAGE..$head")
    [ "$after" = 0 ] || say "после среза влито $after коммит(ов) в пакет — следующий поезд"
}

# «Живое» (gates-live.yaml) судит машину: журналы, процессы, индекс. В дереве среза оно краснело
# бы голосом, пришедшим после среза, поэтому срез его не судит, а здесь оно идёт ОТДЕЛЬНОЙ выборкой
# в живом дереве проекта (PROJECT_DIR и HARNESS_STARTER — живые). Счёт среза выборка не затирает:
# его пишет журнал поезда. Красное живое держит поезд.
train_live() { # $1=журнал ворот → 0 зелёное или пусто, 1 красное, 2 не дошли
    local rc red names count quarantined_names quarantined=0
    TRAIN_LIVE_QUARANTINED_NAMES=""
    # Живой проект — в среду ворот явно: без экспорта gates.sh судил бы проект по умолчанию.
    local -x PROJECT_DIR="$PROJECT_DIR"
    # Мимо пула тяжёлых прогонов (с ним — и мимо понижения): выборка идёт секунды, а чек-лист зовёт
    # её до метки выпуска, когда доли мест у поезда нет, — она ждала бы проб помощников полчаса.
    # Раньше метку не взять: см. take_release_mark. Ключ кэша по автовходам разбирает всё дерево
    # минутами, дольше самой проверки, а состояния машины (cron, юниты) в нём нет.
    local -x HEAVY_SLOT_HELD=1 GATES_AUTO_INPUTS=0
    local saved=("$TRAIN_SELECTED" "$TRAIN_SELECTED_NAMES" "$TRAIN_RED" "$TRAIN_RED_NAMES" "$TRAIN_QUARANTINED" "$TRAIN_QUARANTINED_NAMES")
    train_selection "$PROJECT_DIR/scripts" "$1" --живое; rc=$?
    count=$TRAIN_SELECTED names=$TRAIN_SELECTED_NAMES red=$TRAIN_RED
    TRAIN_LIVE_RED_NAMES=$TRAIN_RED_NAMES
    quarantined=$TRAIN_QUARANTINED quarantined_names=$TRAIN_QUARANTINED_NAMES
    TRAIN_LIVE_QUARANTINED_NAMES=$quarantined_names
    TRAIN_SELECTED=${saved[0]} TRAIN_SELECTED_NAMES=${saved[1]} TRAIN_RED=${saved[2]}
    TRAIN_RED_NAMES=${saved[3]} TRAIN_QUARANTINED=${saved[4]} TRAIN_QUARANTINED_NAMES=${saved[5]}
    if [ "${count:-0}" = 0 ]; then
        say "замок 1 · живое судится на машине: 0"
    else
        local tail_q=""
        [ "$quarantined" -gt 0 ] && tail_q=", в карантине $quarantined ($quarantined_names)"
        say "замок 1 · живое судится на машине: $count ($names), красных ${red:-?}$tail_q"
    fi
    return "$rc"
}

# Ключи двери согласия для поезда: срез и — чтобы владелец видел это на кнопке — карантинные красные выбора.
train_guard_args() {
    TRAIN_GUARD_ARGS=(--срез "$TRAIN_SLICE_PACKAGE")
    [ "$TRAIN_QUARANTINED" -gt 0 ] && TRAIN_GUARD_ARGS+=(--в-карантине "$TRAIN_QUARANTINED_NAMES")
    # Живая красная под карантином идёт тем же ключом: у двери один список карантинных.
    if [ -n "$TRAIN_LIVE_QUARANTINED_NAMES" ]; then
        if [ "$TRAIN_QUARANTINED" -gt 0 ]; then
            TRAIN_GUARD_ARGS[-1]+=", $TRAIN_LIVE_QUARANTINED_NAMES"
        else
            TRAIN_GUARD_ARGS+=(--в-карантине "$TRAIN_LIVE_QUARANTINED_NAMES")
        fi
    fi
    return 0
}

train_live_refusal() { # $1=код живой выборки $2=журнал ворот
    case "$1" in
        2) TRAIN_STATE="не дошли"
           say "ОТКАЗ: живая выборка не дошла (предел выбора или сбой выбора); журнал: $2" ;;
        *) TRAIN_STATE="красное живое"
           say "ОТКАЗ: красное живое: ${TRAIN_LIVE_RED_NAMES:-код ворот без имён, см. $2}" ;;
    esac
    TRAIN_GATES="$TRAIN_STATE"
}

# Итог постоянного прогона (демон master-gates.sh) вместо своего выбора среза. Только по ключу
# паспорта TRAIN_TAKE_MASTER_GATES=1 и только о ТОЧНОЙ паре среза хода (разбор выкатов 12.12 §4 П1):
# строка о предке не о том дереве, что едет, — срез не переносится, поезд судит его сам.
train_take_master_gates() { # $1=каталог журнала; срез уже снят → TRAIN_TAKEN_*; 1 — годной нет
    local found judge
    TRAIN_TAKEN_TS="" TRAIN_TAKEN_SELECTED="" TRAIN_TAKEN_QUARANTINED=""
    [ "${TRAIN_TAKE_MASTER_GATES:-0}" = 1 ] || return 1
    judge=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" judge-id "$SCRIPTS_REAL") || return 1
    found=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" master-gates "$1/постоянный-прогон.jsonl" \
        "$PROJECT_DIR" "$PACKAGE_DIR" "$PROJECT_DIR/$TRAIN_CONFIG" "$TRAIN_PREV_PROJECT" "$judge" \
        "$TRAIN_SLICE_PROJECT" "$TRAIN_SLICE_PACKAGE" 2> /dev/null)
    [ -n "$found" ] || return 1
    IFS='|' read -r _ _ TRAIN_TAKEN_TS TRAIN_TAKEN_SELECTED TRAIN_TAKEN_QUARANTINED <<< "$found"
    say "замок 1 · взят итог постоянного прогона ${TRAIN_SLICE_PROJECT:0:8} от $TRAIN_TAKEN_TS, ворота не гоняю"
}

# Взятая строка: срез уже судил демон тем же судьёй; ядро (стоп-список, секунды) идёт всё равно.
train_gates_taken() { # $1=журнал ворот → 0 пустить, 1 стоп
    local rc t0
    local -x PROJECT_DIR="$TRAIN_TREE" HARNESS_STARTER="$PACKAGE_VIEW"
    judge_cards "$TRAIN_TREE" "$1"
    t0=$(date +%s)
    train_core "$TRAIN_TREE" "$1"; rc=$?
    TRAIN_SEC_CORE=$(( $(date +%s) - t0 ))
    case "$rc" in
        1) TRAIN_STATE="красное ядро" ;;
        2) TRAIN_STATE="не дошли"; say "ОТКАЗ: ядро поезда не дошло за потолок — «${TRAIN_CORE#не дошло: }»; журнал: $1" ;;
        *) TRAIN_GATES="зелёные" TRAIN_SEC_SELECTION=0 TRAIN_SELECTED=$TRAIN_TAKEN_SELECTED TRAIN_RED=0
           TRAIN_QUARANTINED_NAMES=$(sed 's/;/, /g' <<< "$TRAIN_TAKEN_QUARANTINED")
           TRAIN_QUARANTINED=$(printf '%s' "$TRAIN_TAKEN_QUARANTINED" | tr ';' '\n' | grep -c .)
           return 0 ;;
    esac
    TRAIN_GATES="$TRAIN_STATE"
    return 1
}

# Тень моста: при выключенном ключе поезд судит свои ворота и ВДОБАВОК пишет одну запись о том, что
# решил бы мост для ТОЧНО этой пары. Итог хода — только от своих ворот; сбой тени ход не роняет.
train_bridge_shadow() { # $1=каталог журнала; $2=миг решения моста (ISO); свои ворота уже отыграли
    [ "${TRAIN_TAKE_MASTER_GATES:-0}" = 1 ] && return 0
    local judge found="" bridge="" row_ts="" kind own pola
    judge=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" judge-id "$SCRIPTS_REAL" 2> /dev/null) || judge=""
    [ -n "$judge" ] && found=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" bridge-shadow-row \
        "$1/постоянный-прогон.jsonl" "$PROJECT_DIR" "$PACKAGE_DIR" "$PROJECT_DIR/$TRAIN_CONFIG" \
        "$TRAIN_PREV_PROJECT" "$judge" "$TRAIN_SLICE_PROJECT" "$TRAIN_SLICE_PACKAGE" "$2" 2> /dev/null)
    bridge=${found%%|*} row_ts=${found#*|}
    [ -n "$found" ] || { bridge="" row_ts=""; }
    kind="мост_неприменим"
    if [ -n "$bridge" ]; then
        own=красные; [ "$TRAIN_GATES" = "зелёные" ] && own=зелёные
        kind="мост_разошёлся"; [ "$bridge" = "$own" ] && kind="мост_совпал"
    fi
    pola=$(python3 -I - "$kind" "$bridge" "$TRAIN_GATES" "$TRAIN_SLICE_PROJECT" "$TRAIN_SLICE_PACKAGE" "$row_ts" \
        <<'PY' 2> /dev/null
import json, sys
п = sys.argv[1:]
print(json.dumps(dict(zip(("тень", "мост", "ворота", "срез_проекта", "срез_пакета", "строка_ts"), п)),
                 ensure_ascii=False))
PY
    ) || return 0
    HARNESS_LOG_DIR="$1" harness_event release-train scripts/publish.sh train.bridge_shadow ok --json "$pola" || true
}

train_gates() { # $1=каталог журнала → 0 пустить, 1 стоп
    local rc moment
    moment=$(date -Iseconds) # мост решает до своих ворот: строки позже этого мига ему не видны
    train_gates_own "$1"; rc=$?
    train_bridge_shadow "$1" "$moment"
    return "$rc"
}

train_gates_own() { # $1=каталог журнала → 0 пустить, 1 стоп
    local rc
    if ! train_commit_ok "$TRAIN_SLICE_PROJECT" || ! train_commit_ok "$TRAIN_PREV_PROJECT"; then
        TRAIN_GATES="отказ"
        say "ОТКАЗ: срез «${TRAIN_SLICE_PROJECT:0:48}» или прошлый выпуск «${TRAIN_PREV_PROJECT:0:48}» — не коммит проекта; журнал поезда $1/$TRAIN_JOURNAL не годен"
        return 1
    fi
    train_slice_tree || return 1
    TRAIN_GATES_LOG="$1/release-train-gates-$(date +%Y%m%d-%H%M%S)-$BASHPID.log"
    if [ -n "$TRAIN_TAKEN_TS" ]; then train_gates_taken "$TRAIN_GATES_LOG"; rc=$?
    else train_judge_slice "$TRAIN_TREE" "$TRAIN_GATES_LOG"; rc=$?; fi
    [ "$rc" = 0 ] && { train_live "$TRAIN_GATES_LOG"; rc=$?; [ "$rc" = 0 ] || train_live_refusal "$rc" "$TRAIN_GATES_LOG"; [ "$rc" = 0 ] || rc=1; }
    train_slice_tree_remove
    return "$rc"
}

# Посадка поезда: срез, прошлый выпуск, вид пакета на срезе и ворота по разнице.
# Замок очереди — только на чтение пары HEAD проекта/пакета: очередь коммитит их парой, и срез
# между ними разорвал бы пару. Дальше он не нужен: ворота идут в своём дереве проекта на срезе,
# сборка и номер читают вид пакета на срезе, предмет согласия и сверка перед пушем называют срез,
# а слияния лишь дописывают историю обоих. Держи поезд замок на воротах — очередь ждала бы их и
# падала кодом 8. Зелёные ворота записываются сразу: дверь согласия этого же хода ищет их в журнале.
# Метка — только ПОСЛЕ замка очереди: слиятель, держа замок, ждёт место пула для своих ворот,
# а метка мест не даёт — выпуск, ждущий замок с меткой, стоял бы с очередью взаимно (30.11, 1,5 ч).
take_release_mark() {
    release_mark_take \
        || say "внимание: метка выпуска не поставлена — ворота делят пул тяжёлых прогонов на общих правах"
}

train_board() { # $1=каталог журнала $2=sha пакета из довода $3=предел ожидания замка, с → 0 ехать, 1 стоп
    local rc
    TRAIN_STARTED=$(date +%s)
    take_train_lock "$1" || return 1
    train_sweep_trees
    # Пара среза в журнале поезда (её записал ход по метке очереди) читается без замка: master и
    # HEAD пакета заново не читаются. Нет пары — срез проекта снимается под замком очереди.
    if train_pair_in_journal "$1" "$2"; then
        say "замок очереди не нужен: пара среза из журнала поезда"
        take_release_mark
        train_cut_slice "$1" "$2" || return 1
    else
        train_timed очередь take_merge_queue_lock "$1" "$3" || return 1
        take_release_mark
        train_cut_slice "$1" "$2"; rc=$?
        release_merge_queue_lock
        [ "$rc" = 0 ] || return 1
        say "замок очереди слияния отпущен: срез снят, слияния идут, пока судятся ворота"
    fi
    if ! train_previous_release "$1"; then
        say "ОТКАЗ: прошлого выпуска нет — поезд не идёт; первая публикация — bash scripts/publish.sh --первая"
        return 1
    fi
    say "прошлый выпуск: $TRAIN_PREV_TAG, проект $TRAIN_PREV_PROJECT ($TRAIN_PREV_LINK)"
    train_take_master_gates "$1"
    PAKET_SHA="$TRAIN_SLICE_PACKAGE"
    train_package_view "$PAKET_SHA" || return 1
    train_timed ворота train_gates "$1" || return 1
    TRAIN_STATE="ворота зелёные"
    train_record "$1" ""
    TRAIN_STATE=""
}

# Одна строка на ход поезда; зовётся из обработчика выхода, поэтому пишет и оборванный ход.
# Через общую дверь событий: журнал судим реестром, а писатель не дописывает его в обход.
train_record() { # $1=каталог журнала $2=код хода
    local seichas pola ishod=refused; seichas=$(date +%s)
    case "$2" in ""|0) ishod=ok ;; esac
    # Живая красная под карантином — в том же списке имён: по нему поезд не гасит её тревогу.
    local quarantined="$TRAIN_QUARANTINED_NAMES${TRAIN_QUARANTINED_NAMES:+${TRAIN_LIVE_QUARANTINED_NAMES:+, }}$TRAIN_LIVE_QUARANTINED_NAMES"
    pola=$(python3 -I - "${TRAIN_STATE:-отказ}" "$2" "$TRAIN_SLICE_PROJECT" \
        "$TRAIN_SLICE_PACKAGE" "$TRAIN_PREV_TAG" "$TRAIN_PREV_PROJECT" "$TRAIN_PREV_LINK" "$RELEASE_TAG" \
        "$TRAIN_SELECTED" "$TRAIN_RED" "$TRAIN_CORE" "$TRAIN_SEC_CORE" "$TRAIN_SEC_SELECTION" \
        "$(( TRAIN_STARTED > 0 ? seichas - TRAIN_STARTED : 0 ))" "$TRAIN_GATES" "$TRAIN_RED_NAMES" "$TRAIN_QUARANTINED" "$TRAIN_GATES_LOG" "$quarantined" "${TRAIN_REUSED:-0}" "${TRAIN_FINDINGS:-}" "${TRAIN_FLAKE_NAMES:-}" \
        <<'PY'
import json, sys
п = sys.argv[1:]
число = lambda x: int(x) if x.isdigit() else None  # noqa: E731
print(json.dumps({"состояние": п[0], "код": число(п[1]), "срез_проекта": п[2], "срез_пакета": п[3],
                  "прошлый_тег": п[4], "прошлый_sha_проекта": п[5], "связь": п[6], "тег": п[7],
                  "выбрано": число(п[8]), "красных": число(п[9]), "ядро": п[10],
                  "секунды": {"ядро": число(п[11]), "выбор": число(п[12]), "всего": число(п[13])},
                  "ворота": п[14], "красные": п[15], "в_карантине": число(п[16]),
                  "журнал_ворот": п[17], "в_карантине_имена": п[18], "зачтено": число(п[19]),
                  "находки": [x for x in п[20].split("\n") if x],
                  "флейки": [x for x in п[21].split(", ") if x]}, ensure_ascii=False))
PY
    ) || { say "ВНИМАНИЕ: строка хода поезда не собрана"; return 0; }
    HARNESS_LOG_DIR="$1" harness_event release-train scripts/publish.sh train.step "$ishod" --json "$pola"
}

# Второй сервер — по очереди: идущая пачка доводится или уступает, ворота и 6г поезда ждут её. Предел вышел или
# судья хода не ответил — поезд едет рядом с пачкой: держать выпуск ожидание не вправе.
train_await_pack() { # $1=каталог журнала → всегда 0
    local together=0
    train_stage "ждёт пачку" начало
    python3 -I "$SCRIPTS_REAL/lib/server_turn.py" await-pack "$1" || together=1
    train_stage "ждёт пачку" конец 0 вместе "$together"
    [ "$together" = 0 ] || say "внимание: идущая пачка не кончилась за предел — ворота идут рядом с ней"
}

train_stage() { # $1=стадия $2=начало|конец [$3=код] [ключ число]… → всегда 0
    [ "${TRAIN:-0}" = 1 ] || return 0
    local stage="$1" phase="$2" code="${3:-0}" ishod=ok now data
    now=$(date +%s)
    data="{\"стадия\": \"$stage\", \"фаза\": \"$phase\""
    if [ "$phase" = начало ]; then
        TRAIN_STAGE_T0[$stage]=$now
    else
        [ "$code" = 0 ] || ishod=refused
        data+=", \"код\": $code, \"секунды\": $(( now - ${TRAIN_STAGE_T0[$stage]:-$now} ))"
        shift 3
        while [ "$#" -ge 2 ]; do data+=", \"$1\": $2"; shift 2; done
    fi
    HARNESS_LOG_DIR="${LOG_DIR:-}" harness_event release-train scripts/publish.sh train.stage "$ishod" --json "$data}"
}

# Стадия вокруг команды: начало, команда, конец с её кодом; код команды возвращается как есть.
train_timed() { # $1=стадия $2…=команда → код команды
    local stage="$1" rc; shift
    train_stage "$stage" начало; "$@"; rc=$?; train_stage "$stage" конец "$rc"; return "$rc"
}
