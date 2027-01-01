#!/usr/bin/env bash
# Проба: повторный ход поезда гоняет только красные прошлого хода и задетое сдвигом.
#
# Почему. Поезда 25.11–01.12: ворота отказали красными 6 раз, и каждый повтор заново гонял весь
# выбор из 205–240 проверок, хотя красных было 1–6 (2019–6390 с на повтор). Проверка, зелёная на
# прошлом срезе и не задетая сдвигом «прошлый срез..срез», судится прошлым результатом — на том же
# допущении стоит сам выбор поезда (план повтора поезда 01.12).
#
# Контракт, который судится:
#   * scripts/lib/train_journal.py reuse <журнал> <корень среза> <прошлый> <срез> <часы> <имена>
#       <журнал> — release-train.jsonl; <корень среза> — дерево проекта на срезе (его
#       harness/config/release-train.yaml и scripts/select-checks.py); <прошлый> — sha проекта
#       прошлого выпуска; <срез> — sha среза; <часы> — повтор_зелёных_ч; <имена> — выбор, через «|».
#     Берёт ПОСЛЕДНЮЮ строку журнала от src scripts/publish.sh с data.прошлый_sha_проекта =
#     <прошлый>, если её ts не старше <часы>; её data.журнал_ворот лежит в каталоге журнала и
#     зовётся release-train-gates-*.log, иначе зачёта нет. Прошлый срез — её data.срез_проекта.
#     Сдвиг «прошлый срез..срез» задел шаблон `выбор_входы:` (fnmatch, как rules_moved в
#     merge-queue.py) — зачёта нет; данные mechanisms.yaml и release-train.yaml зачёт не снимают, но
#     все их читатели гонятся; gates.sh, правленый одними объявлениями и комментариями, — тоже не
#     снимает. Иначе зачтены имена из <имена> со строкой верхнего уровня
#     «  ок · <имя> — » в журнале ворот, не задетые `select-checks.py --поезд --имена
#     --диапазон <прошлый срез>..<срез>`.
#     Источник зелёного — ещё и каждая пачка очереди, слитая между прошлым выпуском и срезом, по тем же
#     правилам сдвига, но сдвиг считается от дерева, которое ворота судили (судили_дерево), а зелёное — от
#     имён, которые они назвали (зелёные): итог без этих полей не зачитывается. Проверка, читающая диапазон
#     из среды, зачитывается только при равном диапазоне.
#     Гонится и то, чего выбор поезда не называет: читатели файла сверх потолка, проверка с названным в коде
#     сдвинутым файлом, сверка, обходящая дерево. Доводы <пакет> <sha пакета>: пакет ушёл от судимого не вслед
#     за проектом — зачёта нет.
#     В stderr — строка «зачёт: …» на каждую запись: кто ручается и за какие имена.
#     Вывод: одна строка «<sha прошлого среза> <зачтённые через |>» в порядке <имена>, код 0;
#     зачесть нечего — пустой вывод, код 0.
#   * publish.sh, train_selection, только ключ --поезд: `gates.sh --только` получает выбор минус
#     зачтённые; TRAIN_SELECTED остаётся полным (замок 1: «выбрано N» — весь выбор); при N>0 вывод
#     несёт «зачтено N зелёных среза <первые 8 знаков прошлого среза>»; train_record пишет в журнал
#     хода поле `зачтено` — число (0, когда зачёта нет).
#   * часы — ключ `повтор_зелёных_ч` release-train.yaml дерева среза (в живом файле — 24); ключа
#     нет — зачёта нет, гонится весь выбор.
#   * красная, прогнанная заново, держит срез, как прежде: «ОТКАЗ: красные в выборе: <имя>».
#
# Функции publish.sh проба берёт РАЗБОРОМ исходника, как test_publish_live_on_machine.sh; пустое
# извлечение — провал. Двор свой: git-проект S0..S4 с подставным gates.sh (пишет вызов, печатает
# «  ок · <имя> — » и «  ПЛОХО · <имя> (код 1)»), НАСТОЯЩИЙ select-checks.py — ссылкой; журнал
# поезда и журнал ворот прошлого хода проба пишет сама. Живые журналы не читаются и не пишутся.
# Судья среза (train_judge_slice, train_selection, train_core) живёт в judge-slice.sh, который
# publish.sh подключает: разбор берёт оба файла.
# Двери мутаций: PUBLISH_SH — путь publish.sh, JUDGE_SLICE_SH — путь judge-slice.sh,
# TRAIN_JOURNAL_PY — путь train_journal.py (мутировать
# КОПИЮ; вторая дверь подменяет и вызов из publish.sh через SCRIPTS_REAL — копия кладётся рядом).
set -uo pipefail
export LC_ALL=C.UTF-8
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${PUBLISH_SH:-$HERE/publish.sh}"
JUDGE="${JUDGE_SLICE_SH:-$HERE/judge-slice.sh}"
TJ="${TRAIN_JOURNAL_PY:-$HERE/lib/train_journal.py}"
# shellcheck disable=SC1091
source "$HERE/lib/selftest_cases.sh"
# Функции двери лежат частями в lib/publish_*.sh: текст берётся вместе с ними (копия дерева — со своими).
# shellcheck disable=SC1091
source "$HERE/lib/test_helpers.sh"
# shellcheck disable=SC1091
source "$HERE/lib/events.sh"
T=$(mktemp -d -t proba-publish-rerun-XXXXXX)
trap 'rm -rf "$T"' EXIT

shell_library <(demon_text "$SRC") "$JUDGE" > "$T/lib.sh"
for f in train_gates train_judge_slice train_selection train_core train_record say; do
    grep -q "^$f() *{" "$T/lib.sh" || { echo "FAIL: функция $f не найдена в $SRC и $JUDGE"; exit 1; }
done
# publish.sh зовёт $SCRIPTS_REAL/lib/train_journal.py: свой каталог скриптов со ссылками на
# настоящие и копией train_journal.py из двери.
SCRIPTS_REAL="$T/скрипты"
mkdir -p "$SCRIPTS_REAL/lib"
for f in "$HERE"/*; do [ -e "$SCRIPTS_REAL/$(basename "$f")" ] || ln -s "$f" "$SCRIPTS_REAL/"; done
for f in "$HERE"/lib/*; do ln -s "$f" "$SCRIPTS_REAL/lib/" 2>/dev/null; done
rm -f "$SCRIPTS_REAL/lib/train_journal.py"; cp "$TJ" "$SCRIPTS_REAL/lib/train_journal.py"
# shellcheck disable=SC1091
source "$T/lib.sh"
SCRIPTS_REAL="$T/скрипты"

CONF_KEYS='повтор_зелёных_ч: 24
выбор_входы:
  - scripts/gates.sh
  - scripts/select-checks.py
  - harness/config/release-train.yaml
'
# Двор: «альфа» (a.sh), «бета» (b.sh), «гамма» (c.sh). S0 — прошлый выпуск; S1 — правка всех трёх
# (прошлый ход поезда судил S1); S2 — правка a.sh; S3 — правка c.sh; S4 — правка gates.sh (правило
# выбора). Красная — по метке двора «красная-<имя>».
yard() {  # $1=двор $2=ключи release-train.yaml → проект с S0..S4
    local d="$1" p="$1/проект" c
    mkdir -p "$p/scripts" "$p/harness/config" "$d/лог" "$d/пакет"
    { printf 'D="%s"\n' "$d"; cat <<'SH'
echo "gates $*" >> "$D/звали"
ONLY="${2:-}"; GREEN=0; RED=0
cd "$(dirname "$0")/.." || exit 2
проверка() {
    local n="$1"; shift
    case "|$ONLY|" in *"|$n|"*) ;; *) return ;; esac
    if [ ! -e "$D/красная-$n" ] && "$@" > /dev/null 2>&1; then
        GREEN=$((GREEN + 1)); printf '  ок · %s — стенд\n' "$n"
    else RED=$((RED + 1)); printf '  ПЛОХО · %s (код 1)\n' "$n"; fi
}
проверка "альфа" bash scripts/a.sh
проверка "бета" bash scripts/b.sh
проверка "гамма" bash scripts/c.sh
echo "=== итог: зелёных $GREEN, красных $RED ==="
[ "$RED" = 0 ]
SH
    } > "$p/scripts/gates.sh"
    for c in a b c; do printf 'exit 0\n' > "$p/scripts/$c.sh"; done
    printf 'exit 0\n' > "$p/scripts/core.sh"
    { printf 'ядро:\n  - имя: ядро стенда\n    команда: "bash scripts/core.sh"\nядро_потолок_мин: 0.5\nвыбор: { потолок_мин: 0.5 }\n'
      printf '%s' "$2"; } > "$p/harness/config/release-train.yaml"
    printf 'механизмы: []\n' > "$p/harness/config/mechanisms.yaml"
    printf 'print("карточки стенда")\n' > "$p/scripts/self-prompt.py"
    ln -s "$HERE/select-checks.py" "$p/scripts/select-checks.py"
    git -C "$p" init -q -b master
    printf '.claude/\n' > "$p/.gitignore"
    git -C "$p" add -A && git -C "$p" -c user.name=t -c user.email=t@t commit -qm S0
    step() { for c in "${@:2}"; do printf '# правка\n' >> "$p/scripts/$c"; done
             git -C "$p" -c user.name=t -c user.email=t@t commit -qam "$1"; }
    git -C "$d/пакет" init -q -b master
    printf 'x\n' > "$d/пакет/README.md"; package_step "$d" P0
    step S1 a.sh b.sh c.sh; step S2 a.sh; step S3 c.sh
    printf 'set -u\n' >> "$p/scripts/gates.sh"; step S4
}
package_step() {  # $1=двор $2=сообщение → коммит всего, что лежит в пакете
    git -C "$1/пакет" add -A && git -C "$1/пакет" -c user.name=t -c user.email=t@t commit -qm "$2"; }
package_head() { git -C "$1/пакет" rev-parse HEAD; }
sha() { git -C "$1/проект" rev-parse "master~$((4 - ${2#S}))"; }  # $1=двор $2=S0..S4

# Журнал поезда с одной строкой прошлого хода и его журнал ворот (бета и гамма зелёные, альфа красна).
past_run() {  # $1=двор $2=прошлый sha $3=срез прошлого хода [$4=ts] [$5=журнал ворот] [$6=src]
    local d="$1" gl="${5:-$1/лог/release-train-gates-20261201-000000-1.log}"
    printf '  ок · бета — стенд\n  ок · гамма — стенд\n  ПЛОХО · альфа (код 1)\n=== итог: зелёных 2, красных 1 ===\n' > "$gl"
    python3 -I - "$d/лог/release-train.jsonl" "$2" "$3" "${4:-$(date -Iseconds)}" "$gl" \
        "${6:-scripts/publish.sh}" "$(package_head "$d")" <<'PY'
import json, sys
journal, prev, cut, ts, gates_log, src, package = sys.argv[1:]
row = {"v": 1, "ts": ts, "src": src, "event": "train.step", "outcome": "refused",
       "data": {"состояние": "красный выбор", "код": 1, "срез_проекта": cut, "срез_пакета": package,
                "прошлый_sha_проекта": prev, "выбрано": 3, "красных": 1, "ворота": "красный выбор",
                "красные": "альфа", "журнал_ворот": gates_log}}
open(journal, "w", encoding="utf-8").write(json.dumps(row, ensure_ascii=False) + "\n")
PY
}
reuse() {  # $1=двор $2=срез S… [$3=часы] [$4=имена] → вывод и код reuse
    local out rc
    out=$(python3 -I "$TJ" reuse "$1/лог/release-train.jsonl" "$1/проект" "$(sha "$1" S0)" \
          "$(sha "$1" "$2")" "${3:-24}" "${4:-альфа|бета|гамма}" 2>/dev/null); rc=$?
    echo "$out|код $rc"
}
select_names() {  # $1=двор $2=от $3=до → имена выбора поезда
    python3 -I "$HERE/select-checks.py" --корень "$1/проект" --поезд --имена \
        --диапазон "$(sha "$1" "$2")..$(sha "$1" "$3")"
}

OUT=""
train() {  # $1=двор $2=срез S… → OUT: вывод train_gates, итог и поле «зачтено» записи хода
    local d="$1"; rm -f "$d/звали"
    OUT=$( TRAIN_STATE=""; TRAIN_GATES=""; TRAIN_SELECTED=""; TRAIN_RED=""; TRAIN_STARTED=0
           PROJECT_DIR="$d/проект"; HARNESS_STARTER="$d/пакет"; export HARNESS_STARTER
           PACKAGE_VIEW="$d/пакет"
           TRAIN_PREV_PROJECT=$(sha "$d" S0); TRAIN_SLICE_PROJECT=$(sha "$d" "$2")
           PACKAGE_DIR="$d/пакет"; TRAIN_SLICE_PACKAGE=$(package_head "$d")
           train_gates "$d/лог" 2>&1; rc=$?
           echo "rc=$rc состояние=${TRAIN_STATE:-} ворота=${TRAIN_GATES:-} выбрано=${TRAIN_SELECTED:-} красных=${TRAIN_RED:-}"
           cp "$d/лог/release-train.jsonl" "$d/журнал-до-записи" 2>/dev/null
           train_record "$d/лог" "$rc" > /dev/null 2>&1
           python3 -I -c 'import json,sys
d = json.loads(open(sys.argv[1], encoding="utf-8").read().splitlines()[-1])["data"]
print("запись: зачтено=%s выбрано=%s" % (d.get("зачтено", "нет поля"), d.get("выбрано")))' \
               "$d/лог/release-train.jsonl" 2>&1
           cp "$d/журнал-до-записи" "$d/лог/release-train.jsonl" 2>/dev/null )
}
# Текст — через <<<: ранний выход grep -q под pipefail давал printf SIGPIPE (141) и ложное «нет».
has() { grep -qF -- "$1" <<< "$OUT" && echo есть || echo нет; }
calls() { grep "^gates " "$1/звали" 2>/dev/null | tr '\n' ';'; }

PD="$T/поезд"
yard "$PD" "$CONF_KEYS"
S0=$(sha "$PD" S0) S1=$(sha "$PD" S1)

echo "── 0. двор: выбор стенда судит то, что думает ──"
case_check "0: S0..S2 задевает все три" "альфа|бета|гамма" "$(select_names "$PD" S0 S2)"
case_check "0: сдвиг S1..S2 задевает только альфу" "альфа" "$(select_names "$PD" S1 S2)"
case_check "0: сдвиг S1..S3 — альфу и гамму" "альфа|гамма" "$(select_names "$PD" S1 S3)"
FULL4=$(select_names "$PD" S0 S4)
case_check "0: S0..S4 непуст (полный выбор при сдвиге правил)" "да" "$([ -n "$FULL4" ] && echo да || echo нет)"

echo "── 1. reuse: зачёт зелёных прошлого хода ──"
past_run "$PD" "$S0" "$S1"
case_check "1: срез S2 — зачтены бета и гамма" "$S1 бета|гамма|код 0" "$(reuse "$PD" S2)"
case_check "1: срез S3 — гамма задета сдвигом, зачтена только бета" "$S1 бета|код 0" "$(reuse "$PD" S3)"
case_check "1: зачёт только из названного выбора" "$S1 гамма|код 0" "$(reuse "$PD" S2 24 'альфа|гамма')"
case_check "1: срез S4 — сдвиг задел выбор_входы, зачёта нет" "|код 0" "$(reuse "$PD" S4)"

echo "── 2. reuse: чужая или старая запись — зачёта нет ──"
past_run "$PD" "$S1" "$S1"
case_check "2: прошлый выпуск записи — другой" "|код 0" "$(reuse "$PD" S2)"
past_run "$PD" "$S0" "$S1" "$(date -Iseconds -d '-25 hours')"
case_check "2: записи 25 ч при сроке 24 — зачёта нет" "|код 0" "$(reuse "$PD" S2 24)"
case_check "2: та же запись при сроке 48 — зачёт (судит срок, а не что-то ещё)" "$S1 бета|гамма|код 0" "$(reuse "$PD" S2 48)"
mkdir -p "$PD/чужой"
past_run "$PD" "$S0" "$S1" "" "$PD/чужой/release-train-gates-20261201-000000-1.log"
case_check "2: журнал ворот вне каталога журнала — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
past_run "$PD" "$S0" "$S1" "" "$PD/лог/gates-20261201.log"
case_check "2: журнал ворот не release-train-gates-*.log — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
past_run "$PD" "$S0" "$S1" "" "" scripts/release-train.py
case_check "2: строка не от scripts/publish.sh — зачёта нет" "|код 0" "$(reuse "$PD" S2)"

echo "── 3. БОЛЬНОЙ: повтор поезда гоняет только красные ──"
past_run "$PD" "$S0" "$S1"
train "$PD" S2
case_check "3: gates.sh позван раз — «--только альфа --всё»" "gates --только альфа --всё;" "$(calls "$PD")"
case_check "3: «зачтено 2 зелёных среза ${S1:0:8}»" "есть" "$(has "зачтено 2 зелёных среза ${S1:0:8}")"
case_check "3: поезд зелёный, TRAIN_SELECTED полный (3)" "есть" "$(has 'rc=0 состояние= ворота=зелёные выбрано=3 красных=0')"
case_check "3: замок 1 называет весь выбор: «выбрано 3»" "есть" "$(has ', выбрано 3, красных 0')"
case_check "3: запись хода: зачтено=2 выбрано=3" "есть" "$(has 'запись: зачтено=2 выбрано=3')"

TRAIN_REUSE_LIMIT_SEC=0.01; train "$PD" S2; unset TRAIN_REUSE_LIMIT_SEC
case_check "3: зачёт не уложился в срок — весь выбор" "gates --только альфа|бета|гамма --всё;" "$(calls "$PD")"

echo "── 4. зелёная, задетая сдвигом, гонится ──"
past_run "$PD" "$S0" "$S1"
train "$PD" S3
case_check "4: «--только альфа|гамма --всё»" "gates --только альфа|гамма --всё;" "$(calls "$PD")"
case_check "4: «зачтено 1 зелёных среза ${S1:0:8}»" "есть" "$(has "зачтено 1 зелёных среза ${S1:0:8}")"
case_check "4: запись хода: зачтено=1 выбрано=3" "есть" "$(has 'запись: зачтено=1 выбрано=3')"

echo "── 5. сдвиг правил выбора — полный прогон ──"
past_run "$PD" "$S0" "$S1"
train "$PD" S4
case_check "5: gates.sh гонит весь выбор" "gates --только $FULL4 --всё;" "$(calls "$PD")"
case_check "5: строки «зачтено» нет" "нет" "$(has 'зачтено ')"
case_check "5: запись хода: зачтено=0" "есть" "$(has 'запись: зачтено=0 ')"

echo "── 6. чужой прошлый выпуск или старая запись — полный прогон ──"
past_run "$PD" "$S1" "$S1"
train "$PD" S2
case_check "6: чужой прошлый выпуск — весь выбор" "gates --только альфа|бета|гамма --всё;" "$(calls "$PD")"
case_check "6: чужой прошлый выпуск — запись хода: зачтено=0" "есть" "$(has 'запись: зачтено=0 ')"
past_run "$PD" "$S0" "$S1" "$(date -Iseconds -d '-25 hours')"
train "$PD" S2
case_check "6: запись старше повтор_зелёных_ч — весь выбор" "gates --только альфа|бета|гамма --всё;" "$(calls "$PD")"

echo "── 7. красная по-прежнему держит срез ──"
past_run "$PD" "$S0" "$S1"
touch "$PD/красная-альфа"
train "$PD" S2
rm -f "$PD/красная-альфа"
case_check "7: гонится только она" "gates --только альфа --всё;" "$(calls "$PD")"
case_check "7: поезд стоит красным выбором" "есть" "$(has 'rc=1 состояние=красный выбор')"
case_check "7: «ОТКАЗ: красные в выборе: альфа — срез не едет»" "есть" "$(has 'ОТКАЗ: красные в выборе: альфа — срез не едет')"
case_check "7: запись хода: зачтено=2 выбрано=3" "есть" "$(has 'запись: зачтено=2 выбрано=3')"

echo "── 8. ключ повтор_зелёных_ч ──"
PK="$T/без-ключа"
yard "$PK" "${CONF_KEYS#повтор_зелёных_ч: 24
}"
past_run "$PK" "$(sha "$PK" S0)" "$(sha "$PK" S1)"
train "$PK" S2
case_check "8: без ключа в release-train.yaml среза — весь выбор" "gates --только альфа|бета|гамма --всё;" "$(calls "$PK")"
case_check "8: живой release-train.yaml несёт «повтор_зелёных_ч: 24»" "есть" \
    "$(grep -qxF 'повтор_зелёных_ч: 24' "$HERE/../harness/config/release-train.yaml" && echo есть || echo нет)"

echo "── 9. БОЛЬНОЙ 05.12: повтор на ТОМ ЖЕ срезе гоняет только красные ──"
# Живой случай: 6 красных ходов 10:54–13:22 05.12 на одном срезе eeb513a9a922 — «зачтено: 0»,
# «выбрано: 56» при одной красной. Сдвиг «прошлый срез..срез» пуст, а пустой diff читался как
# «правила выбора задеты». Последний случай — оборотная сторона: срез, которого git не знает,
# не зачитывается (выбор по этому диапазону не получен).
past_run "$PD" "$S0" "$S1"
case_check "9: reuse на срезе прошлого хода — зачтены бета и гамма" "$S1 бета|гамма|код 0" "$(reuse "$PD" S1)"
train "$PD" S1
case_check "9: gates.sh позван раз — «--только альфа --всё»" "gates --только альфа --всё;" "$(calls "$PD")"
case_check "9: запись хода: зачтено=2 выбрано=3" "есть" "$(has 'запись: зачтено=2 выбрано=3')"
past_run "$PD" "$S0" "0123456789abcdef0123456789abcdef01234567"
case_check "9: срез прошлого хода git не знает — зачёта нет" "|код 0" "$(reuse "$PD" S1)"

echo "── 10. БОЛЬНОЙ 05.12: прерванный ход не судит — его «красные» не свежие ──"
# Живой случай: ход 13:41 05.12 оборван TERM на выключении поезда — в журнале ворот 42 строки
# «ПЛОХО · <имя> (код 2)» (нет скриптов в снесённом дереве среза), а строка хода — состояние
# «отказ», ворота "" (суда не было). Повтор брал эти «красные» как новейший итог имени и не
# зачитывал зелёные прошлого досуженного хода: 14 из 56 вместо 55.
interrupted_run() {  # $1=двор $2=прошлый sha $3=срез → дописывает оборванный ход поверх past_run
    local gl="$1/лог/release-train-gates-20261205-132947-2.log"
    printf '  ПЛОХО · бета (код 2) — красная и соло\n  ПЛОХО · гамма (код 2) — красная и соло\n=== итог: зелёных 0, красных 2 ===\n' > "$gl"
    python3 -I - "$1/лог/release-train.jsonl" "$2" "$3" "$gl" <<'PY'
import json, sys
from datetime import datetime
journal, prev, cut, gates_log = sys.argv[1:]
row = {"v": 1, "ts": datetime.now().astimezone().isoformat(timespec="seconds"), "src": "scripts/publish.sh",
       "event": "train.step", "outcome": "ok",
       "data": {"состояние": "отказ", "код": 0, "срез_проекта": cut, "срез_пакета": "",
                "прошлый_sha_проекта": prev, "выбрано": 3, "красных": 0, "ядро": "зелёное",
                "секунды": {"ядро": 8, "выбор": None, "всего": 777}, "ворота": "", "красные": "",
                "журнал_ворот": gates_log, "зачтено": 0}}
open(journal, "a", encoding="utf-8").write(json.dumps(row, ensure_ascii=False) + "\n")
PY
}
past_run "$PD" "$S0" "$S1"
interrupted_run "$PD" "$S0" "$S1"
case_check "10: оборванный ход поверх досуженного — зачтены бета и гамма прошлого суда" "$S1 бета|гамма|код 0" "$(reuse "$PD" S1)"
past_run "$PD" "$S0" "$S1"
case_check "10: контроль — досуженный ход зачитывается как прежде" "$S1 бета|гамма|код 0" "$(reuse "$PD" S1)"

echo "── 11. БОЛЬНОЙ 19.12: зелёное очереди на ТОМ ЖЕ дереве и диапазоне не перегоняется ──"
# Живой случай: поезд 02:00 19.12 (v0.21.35) судил 5fef7970..2514eda6 на runner 2000 с, а очередь
# в 01:19–01:56 уже судила ровно этот диапазон на том же дереве 6867982c — 85 имён, все 74 прогона
# поезда среди них, красных нет. Итог очереди — <журнал>/../merge-queue/итоги/*.json, поле «отчёт».
CHOSEN="альфа|бета|гамма"   # выбор пачки очереди
queue_result() {  # $1=двор $2=sha_до $3=sha_после [$4=итог] [$5=красны_на_master JSON] [$6=возраст, ч] [$7=судимый коммит]
    local f="$1/лог/merge-queue/итоги/пачка-1.json"
    mkdir -p "$(dirname "$f")"; : > "$1/лог/release-train.jsonl"
    python3 -I - "$f" "$2" "$3" "$(git -C "$1/проект" rev-parse "${7:-$3}^{tree}")" "${4:-слито}" "${5:-[]}" "$CHOSEN" "$(package_head "$1")" \
        "$(git -C "$1/проект" rev-parse "$3^{tree}")" <<'PY'
import json, sys
f, before, after, tree, verdict, red_master, chosen, package, own_tree = sys.argv[1:]
chosen = chosen.split("|")
report = {"итог": verdict, "sha_до": before, "sha_после": after, "дерево": own_tree, "судили_дерево": tree, "красные": [], "пакет_судили": package,
          "зелёные": [name for name in chosen if name not in json.loads(red_master)],
          "красны_на_master": json.loads(red_master), "выбор": chosen}
open(f, "w", encoding="utf-8").write(json.dumps({"отчёт": report, "вывод": ""}, ensure_ascii=False))
PY
    touch -d "-${6:-0} hours" "$f"
}
S2=$(sha "$PD" S2)
queue_result "$PD" "$S0" "$S2"
case_check "11: очередь судила S0..S2 — зачтён весь выбор" "$S2 альфа|бета|гамма|код 0" "$(reuse "$PD" S2)"
train "$PD" S2
case_check "11: gates.sh не зовётся" "" "$(calls "$PD")"
case_check "11: запись хода: зачтено=3 выбрано=3" "есть" "$(has 'запись: зачтено=3 выбрано=3')"
queue_result "$PD" "$S0" "$S2" слито '["гамма"]'
case_check "11: красная и на master не зачитывается" "$S2 альфа|бета|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S1" "$S2"
case_check "11: пачка от другого sha_до, но на дереве среза — зачтён весь выбор" "$S2 альфа|бета|гамма|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$S1"
case_check "11: пачка раньше среза — зачтено не задетое сдвигом" "$S1 бета|гамма|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$(sha "$PD" S3)"
case_check "11: пачка позже среза — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$S1" слито '[]' 0 "$S0"
case_check "11: очередь судила другое дерево — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$S2" слито '["гамма"]'
past_run "$PD" "$S0" "$S1" "$(date -Iseconds -d '-1 hour')"
case_check "11: красная в новой пачке — старая зелёная поезда её не покрывает" "$S2 альфа|бета|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$S2" вернули
case_check "11: итог не «слито» — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$S2" слито '[]' 25
case_check "11: итог старше повтор_зелёных_ч — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$S1" слито '[]' 0 "$S2"
case_check "11: пачка судилась на вершине S2, срез — её середина S1: альфу зеленила чужая правка, она гонится" \
    "$S1 бета|гамма|код 0" "$(reuse "$PD" S1)"
queue_result "$PD" "$S0" "$S2"
touch -d "+2 hours" "$PD/лог/merge-queue/итоги/пачка-1.json"
case_check "11: итог из будущего (часы шли назад) — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
queue_result "$PD" "$S0" "$S2"
edit_result() {  # $1=python-выражение над отчётом r
    python3 -I - "$PD/лог/merge-queue/итоги/пачка-1.json" "$1" <<'PY'
import json, sys
body = json.load(open(sys.argv[1], encoding="utf-8"))
exec(sys.argv[2], {"r": body["отчёт"]})
json.dump(body, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False)
PY
}
edit_result 'r["зелёные"].remove("бета")'
past_run "$PD" "$S0" "$S1" "$(date -Iseconds -d '-1 hour')"
case_check "11: выбрана, но не названа зелёной (флейк, карантин не гнал) — гонится, и старым зелёным не покрыта" \
    "$S2 альфа|гамма|код 0" "$(reuse "$PD" S2)"
: > "$PD/лог/release-train.jsonl"
edit_result 'del r["судили_дерево"]'
case_check "11: итог прежнего вида, судимое дерево не названо — зачёта нет" "|код 0" "$(reuse "$PD" S2)"
rm -rf "$PD/лог/merge-queue"
past_run "$PD" "$S0" "$S1"
printf '  флейк · бета — красная в общем прогоне (код 1), соло зелёная\n  ок · бета — стенд\n' \
    >> "$PD/лог/release-train-gates-20261201-000000-1.log"
case_check "11: флейк прошлого хода не зачитывается" "$S1 гамма|код 0" "$(reuse "$PD" S2)"
with_package() {  # $1=срез → вывод reuse с нынешним пакетом двора
    python3 -I "$TJ" reuse "$PD/лог/release-train.jsonl" "$PD/проект" "$S0" "$1" 24 'альфа|бета|гамма' \
        "$PD/пакет" "$(package_head "$PD")" 2>/dev/null
}
past_run "$PD" "$S0" "$S1"
case_check "11: пакет тот же — зачёт" "$S1 бета|гамма" "$(with_package "$S2")"
mkdir -p "$PD/пакет/harness/scripts"; echo 1 > "$PD/пакет/harness/scripts/a.sh"; package_step "$PD" P1
case_check "11: пакет ушёл вслед за проектом (a.sh) — зачёт" "$S1 бета|гамма" "$(with_package "$S2")"
echo 2 > "$PD/пакет/README.md"; package_step "$PD" P2
case_check "11: в пакете заплата без пары в проекте — зачёта нет" "" "$(with_package "$S2")"

echo "── 12. БОЛЬНОЙ 01.01: правка реестра механизмов не отменяет весь зачёт ──"
# Живой случай: v0.34.8 гнал 418 проверок 64 мин, из них 408 зелёных часом раньше; сдвиг между двумя
# срезами тронул mechanisms.yaml и добавил объявление в gates.sh, и зачтено было 0.
# R0 — гамма читает реестр и называет gates.sh; RA — правка одной альфы; R1 — правка реестра, объявление и альфа; R2 — бета
# названа в «здесь» runner.yaml; R3 — исполняемая строка gates.sh.
PM="$T/реестр"
yard "$PM" "${CONF_KEYS}  - harness/config/mechanisms.yaml
читатели_потолок: 0
всегда_всё:
  - scripts/gates.sh
"
MP="$PM/проект"
mark() { git -C "$MP" add -A && git -C "$MP" -c user.name=t -c user.email=t@t commit -qm "$1" && git -C "$MP" rev-parse HEAD; }
credit() {  # $1=срез → вывод reuse от S0
    python3 -I "$TJ" reuse "$PM/лог/release-train.jsonl" "$MP" "$MS0" "$1" 24 'альфа|бета|гамма' 2> "$T/зачёт.err"
}
MS0=$(sha "$PM" S0)
git -C "$MP" reset -q --hard "$(sha "$PM" S3)"
echo 'cat "harness/config/mechanisms.yaml"' >> "$MP/scripts/c.sh"
echo ': "scripts/gates.sh"' >> "$MP/scripts/c.sh"
R0=$(mark R0)
echo '# правка' >> "$MP/scripts/a.sh"; RA=$(mark RA)
echo '# запись' >> "$MP/harness/config/mechanisms.yaml"; echo '# правка' >> "$MP/scripts/a.sh"
echo 'проверка "дельта" bash scripts/d.sh' >> "$MP/scripts/gates.sh"; echo 'exit 0' > "$MP/scripts/d.sh"
R1=$(mark R1)
printf 'здесь:\n  - бета\n' > "$MP/harness/config/runner.yaml"
R2=$(mark R2)
echo 'set -u' >> "$MP/scripts/gates.sh"
R3=$(mark R3)
past_run "$PM" "$MS0" "$R0"
case_check "12: назвать gates.sh — не значит читать все проверки: сдвиг одной альфы гамму не задел" "$R0 бета|гамма" "$(credit "$RA")"
case_check "12: реестр и объявление сдвинулись — бета зачтена, читатель реестра гонится" "$R0 бета" "$(credit "$R1")"
case_check "12: строка «зачёт: …» называет запись и имя" "есть" \
    "$(grep -q "^зачёт: ${R0:0:8} .*release-train-gates-.*: бета$" "$T/зачёт.err" && echo есть || echo нет)"
case_check "12: исполняемая строка gates.sh — зачёта нет" "" "$(credit "$R3")"
OUT=$(TRAIN_PREV_PROJECT=$MS0 TRAIN_SLICE_PROJECT=$R2 JUDGE_MARKED=""
      git -C "$MP" checkout -q "$R2"
      train_reuse_green "$MP/scripts" "$PM/лог/ворота.log" 'альфа|бета|гамма'; echo "гнать=$TRAIN_TO_RUN")
case_check "12: судящая живую машину («здесь») не зачитывается" "есть" "$(has 'гнать=альфа|бета|гамма')"

echo "── 13. чего выбор поезда не называет, то не зачитывается ──"
# V0: альфа читает диапазон из среды, бета — общий файл данных и узел (именем, не вызовом), гамма обходит
# дерево, дельта объявлена под условием, эпсилон — проба, что берёт в стенд все скрипты. Дальше от V0 — по одной правке.
PV="$T/вслепую"
yard "$PV" "${CONF_KEYS}читатели_потолок: 0
"
MP="$PV/проект" CHOSEN="альфа|бета|гамма|дельта|эпсилон"
VS0=$(sha "$PV" S0)
git -C "$MP" reset -q --hard "$(sha "$PV" S3)"
mkdir -p "$MP/scripts/lib" "$MP/docs"
echo ': "${HARNESS_GATE_RANGE:-}"' >> "$MP/scripts/a.sh"
printf 'cat "harness/config/common.yaml"\nhead -1 "node.sh"\n' >> "$MP/scripts/b.sh"
echo "find . -name '*.md'" >> "$MP/scripts/c.sh"
echo 'x: 1' > "$MP/harness/config/common.yaml"; echo ':' > "$MP/scripts/lib/node.sh"; echo ':' > "$MP/scripts/d.sh"
echo 'for f in "$SCRIPTS"/*.sh; do cp "$f" "$T"; done' > "$MP/scripts/test_e.sh"
printf 'if [ -z "${NONE:-}" ]; then\n    проверка "дельта" bash scripts/d.sh\n    проверка "эпсилон" bash scripts/test_e.sh\nfi\n' >> "$MP/scripts/gates.sh"
V0=$(mark V0)
shifted() {  # $1=файл $2=строка → коммит одной правки поверх V0
    git -C "$MP" reset -q --hard "$V0"; echo "$2" >> "$MP/$1"; mark "$1"; }
blind() {  # $1=срез → зачтённое из пачки, судившей V0
    git -C "$MP" checkout -q --detach "$1"
    python3 -I "$TJ" reuse "$PV/лог/release-train.jsonl" "$MP" "$VS0" "$1" 24 "$CHOSEN" 2>/dev/null; }
V_DOC=$(shifted docs/new.md текст) V_DATA=$(shifted harness/config/common.yaml 'y: 2')
V_NODE=$(shifted scripts/lib/node.sh 'echo 1')
git -C "$MP" reset -q --hard "$V0"; sed -i 's/bash scripts\/d.sh/bash scripts\/d.sh --иначе/' "$MP/scripts/gates.sh"
V_GATES=$(mark объявление)
queue_result "$PV" "$VS0" "$V0"
case_check "13: то же дерево и диапазон — зачтены все" "$V0 $CHOSEN" "$(blind "$V0")"
case_check "13: чужой документ — гонятся читающая диапазон и обходящие дерево" "$V0 бета|дельта" "$(blind "$V_DOC")"
case_check "13: файл данных, у которого читателей сверх потолка, — читатель гонится" "$V0 дельта" "$(blind "$V_DATA")"
case_check "13: файл кода назван, но не вызван — назвавшая гонится" "$V0 дельта" "$(blind "$V_NODE")"
case_check "13: правка объявления под условием — зачёта нет" "" "$(blind "$V_GATES")"
queue_result "$PV" "$VS0" "$V0"
VS0=$(git -C "$MP" rev-parse "$V0~1")
case_check "13: то же дерево, иной диапазон — читающая диапазон гонится" "$V0 бета|гамма|дельта|эпсилон" "$(blind "$V0")"

[ "$CASES_PATHS" -gt 0 ] || { echo "FAIL: ни одного случая"; exit 1; }
[ "$CASES_FAILED" -gt 0 ] && printf '%s\n' "$OUT" | tail -5 | sed 's/^/      последний ход: /'
echo "SELFTEST: $([ "$CASES_FAILED" = 0 ] && echo зелёный || echo КРАСНЫЙ) ($CASES_PATHS проверок, неудач $CASES_FAILED)"
[ "$CASES_FAILED" = 0 ]
