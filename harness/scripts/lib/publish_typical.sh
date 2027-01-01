#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — замок 6г: типовая копия, её ключ, повтор красных и фоновый прогон.
# Только функции: доводы, замки хода и порядок стадий — в точке входа, она же подключает файл.

# Замок 6г: типовая чистая копия — прошлый выпуск обновляется до этого сборкой
# копии (не наш пользователь, не наш tmux, без HARNESS_DEV_GATES), самопроверка без
# новых красных. Копия сети 14.11.2026 откатывала 0.12.1 на двух красных, которых
# наша машина не видела. Первой публикации сравнивать не с чем. Зовётся и боем, и чек-листом:
# красная типовая не должна ждать конца ворот.
# TYPICAL_COPY_CHECK — дверь самотеста: подставной судья вместо стенда на гигабайт; загрузчик
# двери снял его из окружения, назвать его может только присваивание после загрузки.
# Та же запись о пропуске, что снимает замки 1 и 3, снимает и 6г: владелец 02.12.2026
# велел «сначала опубликуй, а потом найди ошибки», а стенд на час судит проверку, не выпуск.
typical_judge() { printf '%s\n' "${TYPICAL_COPY_CHECK:-$SCRIPTS_REAL/check-typical-copy.py}"; }

# Суд стенда. Поезд и выпуск, взявший метку, процессора стенду не уступают (HEAVY_SLOT_KEEP_CPU,
# heavy-slot.sh). Поезд говорит это сам: его чек-лист идёт до метки, а раньше её не взять
# (take_release_mark). Признак живёт только на вызове судьи: прочие прогоны хода понижаются.
# Свой выпуск узнаётся по метке, а не по HARNESS_RELEASE_PID: дверь окружению не верит.
run_typical_judge() { # доводы судьи → его вывод и код
    local keep=""
    if [ "${TRAIN:-0}" = 1 ] || [ "$(release_mark_owner)" = "$$" ]; then keep=1; fi
    HEAVY_SLOT_KEEP_CPU=$keep python3 -I "$(typical_judge)" "$@"
}

# Вид «типовая» на runner (план-6г-runner, шаги 4–5): RUNNER_KINDS — стенд обновления на runner, игрушка
# рядом здесь (typical_two_machines); RUNNER_SHADOW — судит здешний, runner
# рядом, пара кодов — в $STATE_DIR/runner/тень-6г/ для сверки перед боем.
runner_has_typical() { case " $1 " in *" типовая "*) return 0 ;; esac; return 1; }

# Вердикт 6г один на ключ за ход: фон поезда и сухой бой судят одну сборку, а у клиента runner кэша нет.
# Берётся годный вердикт (код 0 или 1); 11 — потолок runner, не вердикт. Красный между ходами не
# переносится: файлы хода умирают с ним (2ad44428d). Ключа нет — судим как обычно.
typical_verdict() { # $1=старое $2=новое → вывод и код судьи
    local key memo out rc
    key=$(typical_key "$1" "$2" 2> /dev/null) || key=""
    [ -n "$key" ] || { typical_verdict_run "$1" "$2"; return; }
    memo="$TYPICAL_RUN_DIR/$key"
    if [ -f "$memo" ]; then
        say "замок 6г · вердикт этого хода по ключу ${key:0:8} — стенд не строится"
        tail -n +2 "$memo"; return "$(head -1 "$memo")"
    fi
    out=$(typical_verdict_run "$1" "$2"); rc=$?
    printf '%s\n' "$out"
    case "$rc" in 0|1) { printf '%s\n' "$rc"; printf '%s\n' "$out"; } > "$memo" ;; esac
    return "$rc"
}

# Две половины одного суда разом: стенд обновления — на runner, продукт-игрушка — здесь (docker есть только
# тут). Код 10 — runner недоступен, 2 — стенд там не собрался (беда коробки, а не выпуска): обновление
# судим здесь, игрушка уже идёт. 11 — потолок runner: перегон здесь удвоил бы стену. Вердикт обеих
# половин — в кэш судьи: «6г-бой» идёт другим процессом и без кэша строил бы стенд второй раз.
typical_two_machines() { # $1=старое $2=новое → вывод и код судьи
    local pair=(--старое "$1" --новое "$2") toy_out toy_pid toy_rc out rc
    run_typical_judge --из-кэша "${pair[@]}" && return 0
    toy_out=$(mktemp -t publish-typical-toy-XXXXXX) || return 2
    run_typical_judge --игрушка только "${pair[@]}" > "$toy_out" 2>&1 & toy_pid=$!
    out=$(python3 -I "$SCRIPTS_REAL/remote-run.py" типовая "${pair[@]}"); rc=$?
    if [ "$rc" = 11 ]; then
        kill $(process_tree "$toy_pid") 2> /dev/null; wait "$toy_pid" 2> /dev/null; rm -f "$toy_out"
        echo "типовая копия: потолок runner вышел — здесь не перегоняется"; return 11
    fi
    case "$rc" in 0|1) ;; *) out=$(run_typical_judge "${pair[@]}" --игрушка нет 2>&1); rc=$? ;; esac
    wait "$toy_pid"; toy_rc=$?
    out="$(cat "$toy_out")"$'\n'"$out"; rm -f "$toy_out"
    [ "$rc" != 0 ] || rc=$toy_rc
    printf '%s\n' "$out"
    case "$rc" in 0|1|2) printf '%s\n' "$out" | run_typical_judge --запомнить "$rc" "${pair[@]}" ;; esac
    return "$rc"
}

typical_verdict_run() { # $1=старое $2=новое → вывод и код судьи
    local rc runner_pid runner_rc
    runner_has_typical "${RUNNER_KINDS:-}" && { typical_two_machines "$1" "$2"; return; }
    runner_has_typical "${RUNNER_SHADOW:-}" || { run_typical_judge --старое "$1" --новое "$2"; return; }
    python3 -I "$SCRIPTS_REAL/remote-run.py" типовая --старое "$1" --новое "$2" > /dev/null 2>&1 & runner_pid=$!
    run_typical_judge --старое "$1" --новое "$2"; rc=$?
    wait "$runner_pid"; runner_rc=$?
    mkdir -p "$STATE_DIR/runner/тень-6г" && printf '{"время": "%s", "сборка": "%s", "здесь": %s, "runner": %s}\n' \
        "$(date -Is)" "$(git -C "$2" rev-parse HEAD 2>/dev/null)" "$rc" "$runner_rc" \
        > "$STATE_DIR/runner/тень-6г/$(date +%Y%m%d-%H%M%S)-$$.json"
    return "$rc"
}

# Итог 6г из постоянного прогона (демон master-gates.sh пишет его в строку журнала): годен, если
# строка о том же пакете и прошлом выпуске, а ключ судьи 6г — тот же (версии копий, карантин, судья,
# оба дерева, кроме файлов, которые пишет только поезд). Ключ считает сам судья: второй копии нет.
typical_key() { python3 -I "$(typical_judge)" --ключ --старое "$1" --новое "$2"; } # $1=прошлое $2=сборка
typical_previous_tag() { # → тег прошлого выпуска; 1 — прошлого выпуска нет
    local found
    found=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" previous "${LOG_DIR:-}/$TRAIN_JOURNAL" "$PROJECT_DIR" \
        "${PUBLIC_BUILD_DIR:-}" "${PUBLIC_REMOTE:-}" "${PUBLIC_BRANCH:-}") || return 1
    printf '%s\n' "${found%%|*}"
}

typical_taken() { # $1=прошлое $2=сборка → 0 итог взят (6г не гонять), 1 годной строки нет
    local pkg tag key found
    [ "${TRAIN_TAKE_MASTER_GATES:-0}" = 1 ] || return 1
    pkg=$(sed -n 's/^пакет: //p' "$2/.публичная-сборка" 2> /dev/null | head -1)
    tag=$(typical_previous_tag) && key=$(typical_key "$1" "$2" 2> /dev/null) || return 1
    found=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" typical-take "${LOG_DIR:-}/постоянный-прогон.jsonl" \
        "$PROJECT_DIR/$TRAIN_CONFIG" "$pkg" "$tag" "$key") || return 1
    say "замок 6г · взят итог постоянного прогона ${found:0:8} от ${found#*|}"
}

typical_refusal() { # $1=код судьи $2=вывод → строка «код N: причина», затем хвост вывода ≤ TYPICAL_TAIL_BYTES
    local reason
    reason=$(printf '%s\n' "$2" | grep -E '^ *типовая копия: (стенд не собрался|update.py --поставить не поставил|новая красная|канал копии после обновления|итог самопроверки не прочитан)' | head -1)
    [ -n "$reason" ] || reason=$(printf '%s\n' "$2" | grep -v '^[[:space:]]*$' | tail -1)
    reason="${reason#"${reason%%[![:space:]]*}"}"
    printf 'код %s: %s\n' "$1" "${reason:-судья 6г кончился без вывода}" | cut -c1-300
    printf '%s' "$2" | tail -c "$TYPICAL_TAIL_BYTES"
}

# Строки шагов судьи (секунды, превышение срока) — наружу при любом исходе: срок — сигнал поезду.
typical_step_lines() { printf '%s\n' "$1" | grep -E '^типовая копия: (шаг «|превышение срока: )' | sed 's/^/замок 6г · /'; }

# Коммит прошлого выпуска сборки (release_tags.last_release): старое дерево 6г — то, что вышло, а не
# вершина публичной ветки с правками руками. Выпуска нет — код 1.
release_commit() { # $1=сборка
    local found
    found=$(python3 -I "$SCRIPTS_REAL/lib/release_tags.py" last "$1" "${PUBLIC_REMOTE:-}" "${PUBLIC_BRANCH:-}") || return 1
    found="${found#*|}"; printf '%s\n' "${found%%|*}"
}

lock_typical_copy() { # $1=сборка → 0 годится, 1 отказ
    local sborka="$1" vyvod proshloe slovo rc live release
    if slovo=$(proverit_zapis_propuska "${LOG_DIR:-}" 2>/dev/null); then
        printf '%s типовая копия (6г) пропущена по слову владельца «%s»\n' \
            "$(date -Is)" "$slovo" >> "$LOG_DIR/publish.log"
        say "замок 6г · пропущен по слову владельца «$slovo»"
    elif release=$(release_commit "$sborka"); then
        proshloe=$(mktemp -d -t proba-typical-release-XXXXXX)
        git -C "$sborka" archive "$release" | tar -x -C "$proshloe"
        typical_taken "$proshloe" "$sborka" && { rm -rf "$proshloe"; return 0; }
        # Живой вывод судьи — в журнал поезда по мере хода: поезд судит зависание по росту журналов, а
        # вывод отказа остаётся на диске (pipefail отдаёт код судьи, а не tee).
        live=/dev/null; [ -d "${LOG_DIR:-}" ] && live="$LOG_DIR/release-train-typical.log"
        vyvod=$(set -o pipefail; typical_verdict "$proshloe" "$sborka" 2>&1 | tee "$live"); rc=$?
        rm -rf "$proshloe"
        typical_step_lines "$vyvod"
        if [ "$rc" != 0 ]; then
            say "ОТКАЗ: типовая чистая копия не обновилась без новых красных — публикация отменена; причина 6г: $(typical_refusal "$rc" "$vyvod" | head -1)"
            printf '%s\n' "$vyvod" | sed 's/^/  /'
            return 1
        fi
        say "замок 6г · $(printf '%s\n' "$vyvod" | grep -vE '^типовая копия: (шаг «|превышение срока: )' | tail -1)"
    else
        say "замок 6г · прошлого выпуска нет — типовой копии обновляться не с чего"
    fi
}

# 6г для постоянного прогона (демон master-gates.sh): сборка тем же кодом, что у поезда, ключ — строкой
# вывода, затем судья (код 11 — потолок runner, не вердикт). Слово владельца о пропуске демона не касается: итог пишется в журнал для поезда.
typical_for_master() { # $1=sha пакета → код судьи 6г; 1 — сборка или прошлый выпуск не готовы
    local proshloe key rc release
    train_package_view "$1" || return 1
    build_in_scratch --чек-лист > /dev/null || { say "ОТКАЗ: сборка для 6г не собрана"; return 1; }
    [ -d "$CHECKLIST_BUILD" ] || { say "ОТКАЗ: сборка для 6г не осталась"; return 1; }
    release=$(release_commit "$CHECKLIST_BUILD") \
        || { say "ОТКАЗ: прошлого выпуска нет — 6г судить не с чем"; return 1; }
    proshloe=$(mktemp -d -t proba-typical-release-XXXXXX) || return 1
    git -C "$CHECKLIST_BUILD" archive "$release" | tar -x -C "$proshloe"
    key=$(typical_key "$proshloe" "$CHECKLIST_BUILD") || { rm -rf "$proshloe" "$CHECKLIST_BUILD"; say "ОТКАЗ: ключ 6г не посчитан"; return 1; }
    say "замок 6г · ключ $key"
    typical_verdict "$proshloe" "$CHECKLIST_BUILD"; rc=$?
    rm -rf "$proshloe" "$CHECKLIST_BUILD"
    return "$rc"
}

# Повтор после отказа 6г (слово владельца 03.12 17:08: «повтор поезда — не с нуля, а с красных»):
# красные прошлого вердикта стенда судятся на этой сборке за минуты. Ещё красная — находка, и живое
# с полным стендом (10 и 40 мин) откладываются, как при любой находке. Пропуск 6г снимает и его.
lock_typical_reds() { # $1=сборка → 0 повторять нечего или позеленели, 1 ещё красная
    local vyvod
    proverit_zapis_propuska "${LOG_DIR:-}" >/dev/null 2>&1 && return 0
    git -C "$1" rev-parse --verify --quiet "$PUBLIC_REMOTE/$PUBLIC_BRANCH^{commit}" >/dev/null || return 0
    if ! vyvod=$(run_typical_judge --повтор-красных --новое "$1" 2>&1); then
        say "ОТКАЗ: красные прошлого отказа 6г ещё красны — полный стенд не строится"
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
    say "замок 6г · ${vyvod##*$'\n'}"
}

typical_background_start() { # $1=сборка
    TYPICAL_BG_OUT=$(mktemp -t publish-typical-XXXXXX); CLEANUP_DIRS+=("$TYPICAL_BG_OUT")
    say "замок 6г · старт $(date -Is)"
    train_stage 6г начало
    # Стенд идёт здесь мимо пула: пока жив этот процесс, пул держит долю выпуска. Нет метки — стенд идёт и так.
    { release_local release_mark_take "$BASHPID" 2>/dev/null || true
      lock_typical_copy "$1" > "$TYPICAL_BG_OUT" 2>&1; bg_rc=$?
      # Секунды шагов стенда — в строку конца стадии: журнал поезда видит, где ушло время.
      mapfile -t stage_fields < <(sed -n 's/^замок 6г · типовая копия: шаг «\([^»"]*\)» — \([0-9]*\) с$/шаг \1\n\2/p' "$TYPICAL_BG_OUT")
      train_stage 6г конец "$bg_rc" "${stage_fields[@]}"
      [ "$bg_rc" = 0 ] || typical_red_stops_gates
      exit "$bg_rc"; } &
    TYPICAL_BG_PID=$!
}

# Красная 6г гасит ворота поезда: иначе отказ ждал их конца на 14–18 мин (17.12 00:35→00:49,
# 23:26→23:44). Ворота — прочие потомки хода ($$), гаснут деревом, как 6г в typical_background_stop.
typical_red_stops_gates() {
    local c
    for c in $(pgrep -P "$$"); do
        [ "$c" = "$BASHPID" ] || kill $(process_tree "$c") 2>/dev/null
    done
}

typical_background_join() { # → 0 годится или не запускался, 1 отказ
    local rc
    [ -n "$TYPICAL_BG_PID" ] || return 0
    wait "$TYPICAL_BG_PID"; rc=$?; TYPICAL_BG_PID=""
    say "замок 6г · конец $(date -Is)"
    cat "$TYPICAL_BG_OUT"
    # Находки хода — причина и хвост вывода судьи: журнал поезда помнит, почему 6г отказал.
    [ "$rc" = 0 ] || TRAIN_FINDINGS="замок 6г: $(typical_refusal "$rc" "$(cat "$TYPICAL_BG_OUT")")"
    return "$rc"
}

# Ход оборван (сигнал или выход между стартом и ожиданием): 6г гаснет со всеми потомками, иначе
# клиент runner живёт сиротой, а обработчик выхода стирает сборку у него из-под ног.
process_tree() { local c; echo "$1"; for c in $(pgrep -P "$1"); do process_tree "$c"; done; }

typical_background_stop() {
    kill $(process_tree "$TYPICAL_BG_PID") 2>/dev/null
    wait "$TYPICAL_BG_PID" 2>/dev/null; TYPICAL_BG_PID=""
}
