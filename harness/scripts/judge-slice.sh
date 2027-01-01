# shellcheck shell=bash
# judge-slice.sh — судья среза: один у поезда выпусков (publish.sh) и у очереди слияния (merge-queue.py).
#
# «Окружение поезда» в двух копиях расходилось: очередь судила живыми проектом и пакетом и пропускала
# то, что поезд находил красным в срезе. Здесь оно одно: проверки идут с PROJECT_DIR = дерево среза и
# HARNESS_STARTER = вид пакета, карточки агентов пересобраны под дерево.
#
#   bash scripts/judge-slice.sh --дерево <каталог> (--пакет <вид> | --пакет-sha <sha>) --журнал <файл> \
#        (--диапазон <прошлый>..<срез> | --имена "<a|b>" [--всё])
#   --диапазон — путь поезда: ядро release-train.yaml, выбор select-checks.py --поезд, повтор зелёных;
#   --имена    — путь очереди: выбор уже сделан по задетому пачкой, ядра и повтора нет;
#   --пакет-sha — вид пакета на этом sha строит сам судья (в JUDGE_VIEW_PARENT, иначе в TMPDIR; объекты
#                 — из JUDGE_PACKAGE_REPO или PACKAGE_DIR) и убирает его на выходе.
# Код: 0 зелёный, 1 красный, 2 не дошли. Вывод ворот — в stdout (и в журнал): красные — строками
# «  ПЛОХО · имя (код N)». Проверку под годной записью карантина с признаком «не_гонять_в_срезе» судья не
# гонит и называет: «карантин, не прогнана: имя, до срок»; её гонят полные ворота.
# Файл подключается publish.sh (функции) и запускается сам (режим по BASH_SOURCE).

SCRIPTS_REAL="${SCRIPTS_REAL:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")}"
TRAIN_CONFIG="${TRAIN_CONFIG:-harness/config/release-train.yaml}"
TRAIN_JOURNAL="${TRAIN_JOURNAL:-release-train.jsonl}"
TRAIN_PREV_PROJECT="${TRAIN_PREV_PROJECT:-}" TRAIN_SLICE_PROJECT="${TRAIN_SLICE_PROJECT:-}"
TRAIN_SLICE_PACKAGE="${TRAIN_SLICE_PACKAGE:-}"
TRAIN_REUSED=0 TRAIN_TO_RUN="" TRAIN_SELECTED="" TRAIN_SELECTED_NAMES="" TRAIN_RED="" TRAIN_RED_NAMES=""
TRAIN_QUARANTINED=0 TRAIN_QUARANTINED_NAMES="" TRAIN_CORE="" TRAIN_SEC_CORE="" TRAIN_SEC_SELECTION=""
TRAIN_STATE="" TRAIN_GATES="" JUDGE_GATES_RC=0 TRAIN_FLAKE_NAMES="" TRAIN_NO_RECHECK=""
JUDGE_TO_RUN="" JUDGE_MARKED="" JUDGE_SKIPPED=""
declare -p CLEANUP_DIRS > /dev/null 2>&1 || CLEANUP_DIRS=()
declare -F say > /dev/null || say() { printf '%s\n' "$*"; }

# Потолок из release-train.yaml, минуты → секунды.
train_ceiling_sec() { # $1=release-train.yaml $2=ключ [$3=вложенный ключ]
    python3 -I -c 'import sys, yaml
value = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
for key in sys.argv[2:]:
    value = value[key]
print(float(value) * 60)' "$@"
}

# Сборщик, номер выпуска и судья чистоты читают пакет как каталог с HEAD. Срез — не HEAD,
# поэтому им дан вид пакета на срезе: свой .git на объектах пакета (alternates) и с теми же
# удалёнными — их адреса судья ищет в сборке. Сам пакет не трогается.
train_package_view() { # $1=sha среза → PACKAGE_VIEW; 1 — отказ
    local view objects remote
    view=$(mktemp -d -p "${JUDGE_VIEW_PARENT:-${TMPDIR:-/tmp}}" publish-train-package-XXXXXX) || { say "ОТКАЗ: каталог вида пакета не создан"; return 1; }
    CLEANUP_DIRS+=("$view")
    objects="$(git -C "$PACKAGE_DIR" rev-parse --path-format=absolute --git-common-dir)/objects"
    if ! { git init -q "$view" && printf '%s\n' "$objects" > "$view/.git/objects/info/alternates" \
           && git -C "$view" -c advice.detachedHead=false checkout -q --detach "$1"; }; then
        say "ОТКАЗ: вид пакета на срезе ${1:0:12} не собран"; return 1
    fi
    for remote in $(git -C "$PACKAGE_DIR" remote); do
        git -C "$view" remote add "$remote" "$(git -C "$PACKAGE_DIR" remote get-url "$remote")" || return 1
    done
    PACKAGE_VIEW="$view"
}

# Ядро — стоп-список release-train.yaml: любой красный — срез не едет.
train_core() { # $1=корень (release-train.yaml, scripts/) $2=журнал ворот → 0 зелёное, 1 красное, 2 не дошло
    local spisok imya komanda ceiling rc
    if ! ceiling=$(train_ceiling_sec "$1/$TRAIN_CONFIG" ядро_потолок_мин 2>&1); then
        TRAIN_CORE="не прочитано"; say "ОТКАЗ: потолок ядра не прочитан из $TRAIN_CONFIG: ${ceiling:0:200}"; return 1
    fi
    if ! spisok=$(python3 -I - "$1/$TRAIN_CONFIG" "$TRAIN_PREV_PROJECT" "$TRAIN_SLICE_PROJECT" 2>&1 <<'PY'
import sys, yaml
данные, прошлый, срез = sys.argv[1:4]
for пункт in (yaml.safe_load(open(данные, encoding="utf-8")) or {}).get("ядро") or []:
    команда = str(пункт["команда"]).replace("{прошлый}", прошлый).replace("{срез}", срез)
    print(f"{пункт['имя']}\t{команда}")
PY
    ) || [ -z "$spisok" ]; then
        TRAIN_CORE="не прочитано"; say "ОТКАЗ: ядро поезда не прочитано из $TRAIN_CONFIG: ${spisok:0:200}"; return 1
    fi
    while IFS=$'\t' read -r imya komanda; do
        (cd "$1" && timeout --kill-after=30 "$ceiling" bash -c "$komanda") >> "$2" 2>&1 < /dev/null; rc=$?
        case "$rc" in
            0) ;;
            124|137) TRAIN_CORE="не дошло: $imya"; return 2 ;;
            *) TRAIN_CORE="красное: $imya"; say "ОТКАЗ: красное ядро — «$imya». Хвост:"; tail -5 "$2"; return 1 ;;
        esac
    done <<< "$spisok"
    TRAIN_CORE="зелёное"
}

judge_names_minus() { # $1, $2=имена через | → имена $1, которых нет в $2
    printf '%s' "$1" | tr '|' '\n' | grep -vxFf <(printf '%s' "$2" | tr '|' '\n') | paste -sd'|' -
}

# Красную под карантином суд всё равно простит, а место она держит (26.12 — 4–19 мин на круг): с
# признаком в записи она не гонится. Судит запись gates-quarantine.py; не рассудил — гонится всё.
# Кладёт JUDGE_TO_RUN (что гнать), JUDGE_MARKED (имена с признаком, и негодным), JUDGE_SKIPPED (строка).
judge_skip_quarantined() { # $1=дерево среза $2=журнал ворот $3=имена через |
    local plan skipped
    JUDGE_TO_RUN=$3 JUDGE_MARKED="" JUDGE_SKIPPED=""
    grep -qs 'не_гонять_в_срезе:' "$1/harness/config/gates-quarantine.yaml" || return 0
    if ! plan=$(python3 -I "$SCRIPTS_REAL/gates-quarantine.py" --срез "$1" --имена "$3" 2>&1); then
        printf 'карантин среза не рассужен — гонится весь выбор: %s\n' "${plan:0:300}" >> "$2"
        JUDGE_MARKED=$3
        return 0
    fi
    [ -n "$plan" ] || return 0
    JUDGE_MARKED=$(cut -f2 <<< "$plan" | paste -sd'|' -)
    skipped=$(awk -F'\t' '$1 == "пропуск" { print $2 }' <<< "$plan" | paste -sd'|' -)
    JUDGE_TO_RUN=$(judge_names_minus "$3" "$skipped")
    JUDGE_SKIPPED=$(awk -F'\t' '$1 == "пропуск" { print "карантин, не прогнана: " $2 ", до " $3 }' <<< "$plan")
    [ -z "$JUDGE_SKIPPED" ] || printf '%s\n' "$JUDGE_SKIPPED" >> "$2"
    awk -F'\t' '$1 == "судить" { print "карантин среза не действует, гонится: " $2 " — " $3 }' <<< "$plan" >> "$2"
    JUDGE_SKIPPED=${JUDGE_SKIPPED//$'\n'/; }
    [ -n "$JUDGE_TO_RUN" ] \
        || echo "весь выбор под карантином: проверено 0 из $(printf '%s' "$3" | tr '|' '\n' | grep -c .)" >> "$2"
}

# Повтор поезда не гоняет заново то, что зелёно в прошлых ходах того же выпуска и не задето сдвигом
# (правила зачёта — train_journal.py reuse). Кладёт выбор МИНУС зачтённое в TRAIN_TO_RUN, число
# зачтённых — в TRAIN_REUSED; без подстановки вывода: переменные нужны этой же оболочке.
train_reuse_hours() { # $1=корень среза → часы повтор_зелёных_ч или пусто
    python3 -I -c 'import sys, yaml
v = (yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("повтор_зелёных_ч")
print(float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else "")' \
        "$1/$TRAIN_CONFIG" 2>/dev/null
}

train_reuse_green() { # $1=каталог скриптов среза $2=журнал ворот $3=выбор через |
    local root hours found credited reusable pkg=()
    root=$(dirname "$1"); TRAIN_REUSED=0 TRAIN_TO_RUN=$3
    hours=$(train_reuse_hours "$root")
    # Имя под карантином среза судит его запись, а негодна она — прогон, не прошлое зелёное.
    reusable=$(judge_names_minus "$3" "$JUDGE_MARKED")
    # «Здесь» судит живую машину: вчерашнее зелёное за её сегодняшнее состояние не ручается.
    reusable=$(runner_split_names "$root/harness/config/runner.yaml" "$reusable" | sed -n 2p)
    [ -z "$TRAIN_SLICE_PACKAGE" ] || pkg=("${PACKAGE_DIR:-}" "$TRAIN_SLICE_PACKAGE")
    # Разбор входов на занятой машине шёл полчаса: не уложился — зачёта нет, гонится весь выбор.
    [ -n "$hours" ] && [ -n "$reusable" ] && found=$(timeout --kill-after=10 "${TRAIN_REUSE_LIMIT_SEC:-300}" python3 -I "$SCRIPTS_REAL/lib/train_journal.py" reuse "$(dirname "$2")/$TRAIN_JOURNAL" \
        "$root" "$TRAIN_PREV_PROJECT" "$TRAIN_SLICE_PROJECT" "$hours" "$reusable" ${pkg[@]+"${pkg[@]}"} 2>>"$2")
    [ -n "${found:-}" ] || return 0
    credited=${found#* }
    TRAIN_REUSED=$(printf '%s' "$credited" | tr '|' '\n' | grep -c .)
    say "зачтено $TRAIN_REUSED зелёных среза ${found:0:8}"
    TRAIN_TO_RUN=$(judge_names_minus "$3" "$credited")
}

# Красная и соло в прошлом ходе того же выпуска соло не повторяет: её соло на runner шло ~1000 с
# после общего прогона и каждый ход называло ту же красную (21.12, «обновление 1/3, 2/3»).
# Окно — тот же повтор_зелёных_ч, что у зачёта зелёных. Кладёт имена в TRAIN_NO_RECHECK.
train_known_reds() { # $1=каталог скриптов среза $2=журнал ворот $3=имена через |
    local hours
    TRAIN_NO_RECHECK=""
    hours=$(train_reuse_hours "$(dirname "$1")")
    [ -n "$hours" ] || return 0
    TRAIN_NO_RECHECK=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" known-reds "$(dirname "$2")/$TRAIN_JOURNAL" \
        "$TRAIN_PREV_PROJECT" "$hours" "$3" 2>>"$2")
    [ -z "$TRAIN_NO_RECHECK" ] || say "без соло: ${TRAIN_NO_RECHECK//|/, } — красны и соло в прошлом ходе того же выпуска"
}

# Выбор — проверки gates.sh, задетые диапазоном (select-checks.py --поезд). Дольше потолка —
# «не дошли»: молчание ворот не читается успехом. Код ворот не судья: карантин гасит его для
# старой поломки в дереве, а поезд везёт срез к копиям — красная в диапазоне стоит и в карантине.
# $3 — ключ выбора: --поезд (срез, без «живого») или --живое (только оно, см. train_live).
train_selection() { # $1=каталог скриптов $2=журнал ворот [$3=ключ выбора] → 0 зелёный, 1 красный, 2 не дошли
    local imena potolok
    TRAIN_RED=0 TRAIN_NO_RECHECK=""
    imena=$(python3 -I "$1/select-checks.py" --корень "$(dirname "$1")" "${3:---поезд}" --имена \
                    --диапазон "$TRAIN_PREV_PROJECT..$TRAIN_SLICE_PROJECT" 2>>"$2") || return 2
    [ "${3:---поезд}" = --поезд ] && [ -n "$imena" ] \
        && { judge_skip_quarantined "$(dirname "$1")" "$2" "$imena"; imena=$JUDGE_TO_RUN; }
    TRAIN_SELECTED=$(printf '%s' "$imena" | tr '|' '\n' | grep -c .)
    TRAIN_SELECTED_NAMES=$(printf '%s' "$imena" | sed 's/|/, /g')
    [ -n "$imena" ] || return 0
    [ "${3:---поезд}" = --поезд ] && { train_reuse_green "$1" "$2" "$imena"; imena=$TRAIN_TO_RUN; [ -n "$imena" ] || return 0; }
    [ "${3:---поезд}" = --поезд ] && train_known_reds "$1" "$2" "$imena"
    # Среда, а не довод: её читают gates.sh здесь и клиент runner (белый список HARNESS_*).
    local -x HARNESS_GATES_NO_RECHECK=$TRAIN_NO_RECHECK
    potolok=$(train_ceiling_sec "$(dirname "$1")/$TRAIN_CONFIG" выбор потолок_мин 2>>"$2") || return 2
    [ "${3:---поезд}" = --поезд ] && runner_has_gates && { train_selection_on_runner "$1" "$2" "$imena" "$potolok"; return; }
    # --всё: тяжёлую пробу, названную во входы_проб, выбор берёт, а без флага gates.sh её не гонит.
    [ "${JUDGE_CEILING_SIGNAL:-}" = 1 ] || { judge_run_named "$1" "$2" "$imena" --всё "$potolok"; return; }
    # Слово владельца 15.12: превышение срока — сигнал с разбивкой, обрыв — только зависание. Ключ ставит
    # вызывающий со своим пределом зависания (master-gates.sh): под nice 19 при load 22–26 выбор шёл
    # дольше 120 мин и обрывался работающим (20.12, два «не дошёл» подряд).
    local rc t0=$SECONDS
    judge_run_named "$1" "$2" "$imena" --всё ""; rc=$?
    [ $(( SECONDS - t0 )) -le "${potolok%.*}" ] \
        || say "превышение срока: выбор $(( SECONDS - t0 )) с при сроке ${potolok%.*} с; ядро ${TRAIN_SEC_CORE:-?} с — сигнал, не обрыв"
    return "$rc"
}

# Тот же признак, что у очереди (merge-queue.py): RUNNER_KINDS — виды работ, которые уходят на runner.
runner_has_gates() { case " ${RUNNER_KINDS:-} " in *" ворота "*) return 0 ;; esac; return 1; }

# Делит выбор по runner.yaml «здесь» (проверки, которые на runner не идут — читают живое дерево; список
# тот же, что у очереди): строка 1 — гонять здесь, строка 2 — слать на runner. Имена через |.
runner_split_names() { # $1=файл runner.yaml $2=имена через |
    python3 -I -c 'import sys, yaml
try:
    here = set((yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}).get("здесь") or [])
except OSError:
    here = set()
names = sys.argv[2].split("|")
print("|".join(n for n in names if n in here))
print("|".join(n for n in names if n not in here))' "$1" "$2"
}

# Выбор среза поезда — на runner клиентом remote-run.py ворота (тот же, что у очереди). Недоступен (10) —
# выбор здесь, вслух; любой другой код — «не дошли» без перегона здесь: предел (11) удвоил бы потолок,
# а убитый клиент (143 — красная 6г гасит ворота хода) — это отказ хода, не недоступный runner
# (21.12: такой выбор шёл здесь 2 ч при load 11–16, поезд ждал его ради уже решённого отказа).
train_selection_on_runner() { # $1=каталог скриптов $2=журнал $3=имена через | $4=потолок, с → 0/1/2
    local split here there out answer code stage_rc=0 here_rc=0 here_pid="" nachalo stages pkg=()
    split=$(runner_split_names "$(dirname "$1")/harness/config/runner.yaml" "$3") || return 2
    here=$(printf '%s\n' "$split" | sed -n 1p) there=$(printf '%s\n' "$split" | sed -n 2p)
    [ -n "$there" ] || { judge_run_named "$1" "$2" "$3" --всё "$4"; return; }
    nachalo=$(( $(wc -l < "$2") + 1 ))
    out=$(mktemp -d) || return 2
    CLEANUP_DIRS+=("$out")
    stages=$(python3 -I -c 'import json, sys
print(json.dumps([{"имя": "выбор", "имена": sys.argv[1].split("|"), "потолок_с": int(float(sys.argv[2]))}], ensure_ascii=False))' "$there" "$4")
    [ -z "$TRAIN_SLICE_PACKAGE" ] || pkg=(--пакет "$TRAIN_SLICE_PACKAGE")
    # «Здесь» — рядом с runner, а не после него. Автовходы выключены: ключ кэша по ним разбирает всё дерево
    # минутами, дольше самих проверок, а состояния машины, которое они судят, в нём нет.
    if [ -n "$here" ]; then
        GATES_AUTO_INPUTS=0 timeout --kill-after=30 "$4" bash "$1/gates.sh" --только "$here" --всё \
            > "$out/здесь.log" 2>&1 < /dev/null & here_pid=$!
    fi
    answer=$(python3 -I "$SCRIPTS_REAL/remote-run.py" ворота --основа "$TRAIN_SLICE_PROJECT" \
             --предмет "$TRAIN_SLICE_PROJECT" --база "$TRAIN_PREV_PROJECT" --ступени "$stages" \
             --итог-в "$out" ${pkg[@]+"${pkg[@]}"} 2>>"$2"); code=$?
    # Без итога runner «здесь» ничего не решает: timeout передаёт сигнал всей своей группе.
    [ "$code" = 0 ] || [ -z "$here_pid" ] || { kill "$here_pid"; wait "$here_pid"; } 2>/dev/null
    case "$code" in
        0) stage_rc=$(printf '%s' "$answer" | python3 -I -c 'import json, sys
steps = [s for s in json.load(sys.stdin).get("ступени", []) if s.get("имя") == "выбор"]
print(steps[0].get("код", 1) if steps else 1)')
           cat "$out/вывод-выбор.log" >> "$2" 2>/dev/null ;;
        10) say "$(grep -h 'runner недоступен' "$2" | tail -1)"
            say "выбор среза — здесь"
            judge_run_named "$1" "$2" "$3" --всё "$4"; return ;;
        *) say "клиент runner вышел с кодом $code — выбор среза здесь не перегоняется"; return 2 ;;
    esac
    if [ -n "$here_pid" ]; then
        wait "$here_pid"; here_rc=$?
        cat "$out/здесь.log" >> "$2"
        case "$here_rc" in 124|137) return 2 ;; esac
    fi
    judge_parse_output "$2" "$nachalo" "$(( stage_rc != 0 ? stage_rc : here_rc ))"
}

# Прогон названных проверок gates.sh и разбор итога — общий для поезда и очереди: красные, карантин,
# не прогнанное. JUDGE_GATES_RC — код самих ворот (очередь судит им, поезд — разобранным счётом).
judge_run_named() { # $1=каталог скриптов $2=журнал ворот $3=имена через | $4=«--всё» или пусто $5=потолок, с (пусто — без своего) → 0 зелёный, 1 красный, 2 не дошли
    local rc nachalo runner=()
    [ -z "${5:-}" ] || runner=(timeout --kill-after=30 "$5")
    TRAIN_RED=0 TRAIN_FLAKE_NAMES=""
    nachalo=$(( $(wc -l < "$2") + 1 ))
    "${runner[@]}" bash "$1/gates.sh" --только "$3" ${4:+"$4"} >> "$2" 2>&1 < /dev/null; rc=$?
    case "$rc" in 124|137) JUDGE_GATES_RC=$rc; return 2 ;; esac
    judge_parse_output "$2" "$nachalo" "$rc"
}

# Разбор итога ворот из журнала: красные, карантин, не прогнанное. Ставит JUDGE_GATES_RC — код ворот.
judge_parse_output() { # $1=журнал $2=первая строка итога $3=код ворот → 0 зелёный, 1 красный
    local rc=$3 itog krasnye karantin neprognano imya held=() fresh=()
    JUDGE_GATES_RC=$rc
    itog=$(tail -n +"$2" "$1")
    # Выбор, расщеплённый runner.yaml, пишет два итога (runner и здесь): красные складываются, не последний.
    TRAIN_RED=$(printf '%s\n' "$itog" | sed -n 's/^=== итог: зелёных [0-9]*, красных \([0-9]*\).*/\1/p' \
        | awk '{ s += $1; n++ } END { if (n) print s }')
    krasnye=$(printf '%s\n' "$itog" | sed -n 's/^  ПЛОХО · \(.*\) (код [0-9]*).*/\1/p' | sort -u)
    karantin=$(printf '%s\n' "$itog" | sed -n 's/^  карантин · \(.*\) — красный, .*/\1/p' | sort -u)
    # Повтор красной — у обёртки ворот (gates_recheck_reds, один соло): зелёная при повторе — флейк,
    # ход не держит, но идёт именем в запись хода и в «замок 1» — чинить пробу, а не прощать молча.
    TRAIN_FLAKE_NAMES=$(printf '%s\n' "$itog" | sed -n 's/^  флейк · \(.*\) — красная в общем прогоне.*/\1/p' \
        | sort -u | paste -sd, - | sed 's/,/, /g')
    # Выбранное, но не прогнанное, судится красным кодом выхода без строки «ПЛОХО ·»: имя берём из
    # «выбрано, не прогнано» — отказ называет его, а не «код ворот без имён».
    neprognano=$(printf '%s\n' "$itog" | sed -n 's/^  выбрано, не прогнано: [0-9]* (\(.*\))$/\1/p' | tail -1 | sed 's/, /\n/g')
    # Красная под годной карточкой карантина срез не держит (просроченная карточка строки «карантин ·»
    # не получает — красная считается новой), но ходит именем в замок 1, запись хода и просьбу кнопки.
    while IFS= read -r imya; do
        [ -n "$imya" ] || continue
        # Карантин назван по проверке, а ворота гонят её шардами «имя i/N» (как base_name в gates-quarantine.py).
        if grep -qxF -- "$(sed -E 's# [0-9]+/[0-9]+$##' <<< "$imya")" <<< "$karantin"; then held+=("$imya"); else fresh+=("$imya"); fi
    done <<< "$krasnye"
    while IFS= read -r imya; do
        [ -n "$imya" ] && fresh+=("$imya (не прогнано)")
    done <<< "$neprognano"
    TRAIN_QUARANTINED=${#held[@]}
    TRAIN_QUARANTINED_NAMES=$(printf '%s\n' "${held[@]}" | paste -sd, - | sed 's/,/, /g')
    TRAIN_RED_NAMES=$(printf '%s\n' "${fresh[@]}" | paste -sd, - | sed 's/,/, /g')
    # Счёт итога — до вычета: красная без разобранного имени остаётся новой и стоит.
    [[ "$TRAIN_RED" =~ ^[0-9]+$ ]] && TRAIN_RED=$(( TRAIN_RED - TRAIN_QUARANTINED ))
    [ "$rc" = 0 ] && [ "$TRAIN_RED" = 0 ] && return 0
    return 1
}

train_judge_slice() { # $1=дерево проекта на срезе $2=журнал ворот → 0 пустить, 1 стоп
    local t0 rc quarantined=""
    # Проверки берут проект по паспорту (PROJECT_DIR), а пакет — через katalog_paketa()
    # (HARNESS_STARTER): без этих двух они судили бы живые проект и пакет, которые очередь
    # двигает во время ворот, а не срез.
    local -x PROJECT_DIR="$1" HARNESS_STARTER="$PACKAGE_VIEW"
    judge_cards "$1" "$2"
    t0=$(date +%s)
    train_core "$1" "$2"; rc=$?
    TRAIN_SEC_CORE=$(( $(date +%s) - t0 ))
    case "$rc" in
        1) TRAIN_STATE="красное ядро"; TRAIN_GATES="$TRAIN_STATE"; return 1 ;;
        2) TRAIN_STATE="не дошли"; TRAIN_GATES="$TRAIN_STATE"
           say "ОТКАЗ: ядро поезда не дошло за потолок — «${TRAIN_CORE#не дошло: }»; журнал: $2"; return 1 ;;
    esac
    t0=$(date +%s) JUDGE_SKIPPED=""
    train_selection "$1/scripts" "$2"; rc=$?
    TRAIN_SEC_SELECTION=$(( $(date +%s) - t0 ))
    [ "$TRAIN_QUARANTINED" -gt 0 ] && quarantined=", в карантине $TRAIN_QUARANTINED: $TRAIN_QUARANTINED_NAMES"
    [ -n "$JUDGE_SKIPPED" ] && quarantined+=", $JUDGE_SKIPPED"
    [ -n "$TRAIN_FLAKE_NAMES" ] && quarantined+=", флейки (зелёные при повторе): $TRAIN_FLAKE_NAMES"
    say "замок 1 · ворота поезда: диапазон ${TRAIN_PREV_PROJECT:0:8}..${TRAIN_SLICE_PROJECT:0:8}, выбрано ${TRAIN_SELECTED:-?}, красных ${TRAIN_RED:-?}$quarantined, ядро $TRAIN_CORE, секунд $((TRAIN_SEC_CORE + TRAIN_SEC_SELECTION))"
    case "$rc" in
        0) TRAIN_GATES="зелёные"; return 0 ;;
        2) TRAIN_STATE="не дошли"
           say "ОТКАЗ: ворота поезда не дошли (предел выбора или сбой выбора) — срез не судим; журнал: $2" ;;
        *) TRAIN_STATE="красный выбор"
           say "ОТКАЗ: красные в выборе: ${TRAIN_RED_NAMES:-код ворот без имён, см. $2} — срез не едет" ;;
    esac
    TRAIN_GATES="$TRAIN_STATE"
    return 1
}

# Окружение, общее для обоих путей: карточки агентов несут путь проекта — собранные под живое дерево,
# они не равны сборке под PROJECT_DIR среза, и сторож запуска помощников отказывает каждой пробе.
judge_cards() { # $1=дерево проекта $2=журнал ворот
    (cd "$1" && python3 -I scripts/self-prompt.py --карточки --в "$1/.claude/agents") >> "$2" 2>&1 \
        || say "карточки агентов в дереве среза не пересобраны — пробы сторожа запуска покраснеют; журнал: $2"
}

# Путь очереди: названные проверки в дереве ветки, без ядра и без своего выбора. Потолок — у очереди
# (она гасит прогон сама). Код судят сами ворота: карантин гасит его для старой поломки в дереве.
judge_names() { # $1=дерево проекта $2=журнал ворот $3=имена через | $4=«--всё» или пусто → 0 зелёный, 1 красный
    local -x PROJECT_DIR="$1" HARNESS_STARTER="$PACKAGE_VIEW"
    local potolok names
    judge_skip_quarantined "$1" "$2" "$3"; names=$JUDGE_TO_RUN
    [ -n "$names" ] || return 0
    judge_cards "$1" "$2"
    # Названные проверки с диапазоном — ступень прогона master: на runner, как выбор среза.
    if [ -n "$TRAIN_SLICE_PROJECT" ] && runner_has_gates; then
        potolok=$(train_ceiling_sec "$1/$TRAIN_CONFIG" выбор потолок_мин 2>>"$2") || return 2
        train_selection_on_runner "$1/scripts" "$2" "$names" "$potolok"; return
    fi
    judge_run_named "$1/scripts" "$2" "$names" "$4" ""
    [ "$JUDGE_GATES_RC" = 0 ]
}

judge_main() {
    local tree="" view="" sha="" log="" range="" names="" all="" have_names=0 rc
    while [ $# -gt 0 ]; do
        case "$1" in
            --дерево) tree=${2:-}; shift 2 ;;
            --пакет) view=${2:-}; shift 2 ;;
            --пакет-sha) sha=${2:-}; TRAIN_SLICE_PACKAGE=$sha; shift 2 ;;
            --журнал) log=${2:-}; shift 2 ;;
            --диапазон) range=${2:-}; shift 2 ;;
            --имена) names=${2:-}; have_names=1; shift 2 ;;
            --всё) all=--всё; shift ;;
            *) say "judge-slice: неизвестный ключ «$1»"; return 2 ;;
        esac
    done
    if [ ! -d "$tree" ] || [ -z "$log" ] || { [ -z "$view" ] && [ -z "$sha" ]; } \
       || { [ -z "$range" ] && [ "$have_names" = 0 ]; }; then
        say "judge-slice: нужны --дерево, --журнал, --пакет или --пакет-sha, --диапазон или --имена"; return 2
    fi
    tree=$(cd "$tree" && pwd)
    if [ -n "$sha" ]; then
        PACKAGE_DIR="${JUDGE_PACKAGE_REPO:-${PACKAGE_DIR:-${HARNESS_STARTER:-}}}"
        trap 'rm -rf "${CLEANUP_DIRS[@]}"' EXIT
        train_package_view "$sha" || return 2
        view=$PACKAGE_VIEW
    fi
    PACKAGE_VIEW=$view
    : >> "$log"
    local before; before=$(wc -l < "$log")
    [ -z "$range" ] || TRAIN_PREV_PROJECT=${range%%..*} TRAIN_SLICE_PROJECT=${range##*..}
    if [ "$have_names" = 1 ]; then
        judge_names "$tree" "$log" "$names" "$all"; rc=$?
        rc=$(( rc == 0 || rc == 2 ? rc : 1 ))
    else
        train_judge_slice "$tree" "$log"; rc=$?
        [ "$rc" = 0 ] || { [ "$TRAIN_STATE" = "не дошли" ] && rc=2 || rc=1; }
    fi
    tail -n +"$((before + 1))" "$log"
    return "$rc"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    set -uo pipefail
    judge_main "$@"
    exit $?
fi
