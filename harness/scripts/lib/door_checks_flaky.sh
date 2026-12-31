# shellcheck shell=bash
# door_checks_flaky.sh — часть тестового этапа двери (door_checks.sh): установка набора, повтор упавших тестов и счёт флейков, отключение сети.
# Сама не запускается: её подключает door_checks.sh.

# Установка идёт С сетью (ей нужны пакеты) и исполняет install из ветки — поэтому
# только здесь, внутри этапа проверки, под потолком процессов контейнера.
dchk_install() {  # $1 = JSON набора, $2 = лог
    local rc=0 before
    before=$(stat -c %s "$2")
    dchk_exec . "$(jq -r .install <<<"$1")" "$2" || rc=$?
    ! dchk_denied "$2" "$before" || return 1
    [ "$rc" = 0 ] || { dchk_denied_hint "$2" "$before" установка; DCHK_REASON="${DCHK_REASON:-установка не прошла (код $rc)}"; }
    return "$rc"
}

# Плагин повтора и каталог записей — одна временная папка (монтирует dchk_box_args). Порога нет (0) — плагин не подключается, шаг идёт без него.
dchk_retry_setup() {  # $1 = JSON набора
    DCHK_RETRY_MAX=$(jq -r ".retry_failed // ${STACK_CHECK_RETRY_FAILED:-0}" <<<"$1")
    DCHK_RETRY_HOST=""
    [ "$DCHK_RETRY_MAX" -gt 0 ] || return 0
    DCHK_RETRY_HOST=$(mktemp -d "${TMPDIR:-/tmp}/dchk-retry.XXXXXX") || { DCHK_RETRY_MAX=0; DCHK_RETRY_HOST=""; return 0; }
    mkdir "$DCHK_RETRY_HOST/rec"
    cp "$DCHK_DIR/door_checks_retry.py" "$DCHK_RETRY_HOST/"
    chmod 755 "$DCHK_RETRY_HOST"
    chmod 777 "$DCHK_RETRY_HOST/rec"  # не-уязвимость: пишет пользователь контейнера, хосту чужой; чтение записей ссылкам не верит
}

# Окружение шага для плагина; значения из env шага дополняются, не теряются. Но
# PYTHONPATH/PYTEST_ADDOPTS из ENV образа перезаписываются, а шаг, ставящий
# PYTHONPATH внутри cmd (`PYTHONPATH=x pytest`), теряет плагин: повтора тогда нет,
# а `-p door_checks_retry` в таком cmd надо подключать вручную.
dchk_retry_env() {  # $1 = JSON шага → строки KEY=VAL
    [ -n "$DCHK_RETRY_HOST" ] || return 0
    printf '%s\n' "PYTHONPATH=/dchk$(jq -r '.env.PYTHONPATH // empty | ":" + .' <<<"$1")" \
        "PYTEST_ADDOPTS=-p door_checks_retry $(jq -r '.env.PYTEST_ADDOPTS // empty' <<<"$1")" \
        "DCHK_RETRY_DIR=/dchk/rec" "DCHK_RETRY_MAX=$DCHK_RETRY_MAX"
}

# Записи повтора после шага: флейк — в записку набора, в лог выката и в карантин
# $DCHK_LOG_ROOT/flaky.jsonl для разбора. Только recovered: не прошедший повтор
# остаётся обычным красным шагом. Каталог пишет код ветки, поэтому читает и снимает записи только
# разборщик — через дескриптор каталога, без перехода по ссылкам; непринятая запись названа.
dchk_collect_flaky() {  # $1 = набор, $2 = номер шага
    local record names skipped
    [ -n "$DCHK_RETRY_HOST" ] || return 0
    while IFS= read -r record; do
        skipped=$(jq -r '.skipped // empty' <<<"$record")
        [ -z "$skipped" ] || say "запись повтора не принята (набор $1, шаг $2): $skipped"
        names=$(jq -r '[.tests[]?.name] | join(", ")' <<<"$record")
        [ -n "$names" ] || continue
        say "флейк: $names, повтор зелёный (набор $1, шаг $2)"
        DCHK_FLAKY=$(printf '%s\n' "$DCHK_FLAKY" "$record" \
            | jq -cs --argjson n "$2" '.[0] + [{step: $n, tests: [.[1].tests[] | {name, seconds}]}]')
        # Журналы флейков лежат рядом с логами проверки (door-checks), а не в LOG_DIR.
        HARNESS_TASK=- HARNESS_LOG_DIR="$DCHK_LOG_ROOT" harness_event flaky scripts/lib/door_checks.sh dchk.flaky ok \
            --json "$(jq -c --arg s "$1" --argjson n "$2" --arg sha "${DCHK_SHA:-}" \
            '{suite: $s, step: $n, sha: $sha, tests: .tests}' <<<"$record")"
    done < <(python3 "$DOOR_CHECKS_PY" записи-повтора "$DCHK_RETRY_HOST/rec" 2>&1 \
        | jq -Rc 'fromjson? // {skipped: .}')
}

# Есть ли у шага n поле parts. Строки «@@exec1 part|flaky» у прочих шагов — просто их вывод.
dchk_has_parts() {  # $1 = JSON набора, $2 = номер шага
    jq -e --argjson n "$2" '.steps[$n - 1].parts' <<<"$1" >/dev/null
}

# Флейки шага (плагина повтора и частей) в записку; хронический флейк красит шаг до записи в память:
# зелёное по нему не помнится.
dchk_step_flaky() {  # $1 = набор, $2 = номер шага, $3 = JSON набора, $4 = журнал набора
    dchk_collect_flaky "$1" "$2"
    ! dchk_has_parts "$3" "$2" || dchk_parts_flaky "$1" "$2" "$4"
    [ "$DCHK_RESULT" = passed ] && dchk_chronic_check "$1" "$3" || return 0
    say "набор $1: $DCHK_REASON"
    DCHK_RESULT=failed
}

# Хронический флейк: имена текущего запуска набора (DCHK_FLAKY) против последних
# запусков этого набора в flaky-runs.jsonl. Причина — в DCHK_REASON, итог набора failed.
dchk_chronic_check() {  # $1 = набор, $2 = JSON набора
    local n names runs=$DCHK_LOG_ROOT/flaky-runs.jsonl hit
    n=$(jq -r ".flaky_runs // $DOOR_CHECKS_FLAKY_RUNS" <<<"$2")
    [ "$n" -gt 0 ] && [ -f "$runs" ] || return 1
    names=$(jq -c '[.[].tests[].name] | unique' <<<"$DCHK_FLAKY")
    # Оборванная строка журнала пропускается: иначе она одна выключила бы суд.
    hit=$(jq -Rrn --arg s "$1" --argjson n "$n" --argjson cur "$names" \
        '[inputs | fromjson? | objects | (.data // .) | select(.suite == $s)] as $h
         | (if $n > 1 then $h[-($n - 1):] else [] end) as $prev
         | if ($prev | length) < ($n - 1) then empty
           else $cur | map(select(. as $x | all($prev[]; any(.names[]; . == $x)))) | .[0] // empty end' \
        "$runs" 2>/dev/null)
    [ -n "$hit" ] || return 1
    DCHK_REASON="хронический флейк $hit — разобрать (в $n запусках набора подряд)"
}

# Запуск набора — одна строка независимо от флейков: «подряд» судится по запускам,
# а не только по запускам с флейком. Набор из памяти (без запуска) сюда не попадает.
dchk_flaky_run_put() {  # $1 = набор
    [ -n "$DCHK_RETRY_HOST" ] || [ "$DCHK_SUITE_EXTRA" != "{}" ] || return 0
    HARNESS_TASK=- HARNESS_LOG_DIR="$DCHK_LOG_ROOT" harness_event flaky-runs scripts/lib/door_checks.sh dchk.flaky-runs ok \
        --json "$(jq -cn --arg s "$1" --arg run "$DCHK_ID" --argjson f "$DCHK_FLAKY" \
        '{run: $run, suite: $s, names: [$f[].tests[].name] | unique}')"
}

# Итог выката: сколько тестов прошло повтором и какие — владельцу видно, что зелёное не чистое.
dchk_flaky_summary() {
    local list count
    list=$(jq -r '[.[].flaky[]?.tests[].name] | unique | join(", ")' <<<"$DCHK_RESULTS")
    [ -n "$list" ] || return 0
    count=$(jq -r '[.[].flaky[]?.tests[].name] | unique | length' <<<"$DCHK_RESULTS")
    say "флейк $count: $list"
}

# Шаги идут без сети: сначала отключаем bridge, при стенде подключаем его сеть.
dchk_switch_net() {  # $1 = лог
    docker network disconnect bridge "$DCHK_CONT" >>"$1" 2>&1 </dev/null 6>&- \
        || { DCHK_REASON="сеть установки не отключена"; return 1; }
    [ -z "$DCHK_STAND_NET" ] || docker network connect "$DCHK_STAND_NET" "$DCHK_CONT" >>"$1" 2>&1 </dev/null 6>&- \
        || { DCHK_REASON="стенд не подключён к контейнеру набора"; return 1; }
}

DOOR_PARTS_READ+=" checks_flaky"   # последняя строка части: её ждёт door_parts_whole
