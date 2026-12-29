#!/usr/bin/env bash
# Проба: поезд выпусков судит «живое» на машине, а не в дереве среза.
#
# Почему. Поезд №2 24.11.2026: «задачи из канала» (журналы канала в $LOG_DIR) судилась в
# дереве среза и красила выпуск голосом, пришедшим после среза. Проверки из
# harness/config/gates-live.yaml (`живое:`) судят машину, а не коммит (спека
# «выпуск без новых красных» §0.2): выбор среза их вычитает (select-checks.py --поезд),
# а поезд гонит задетые из них отдельной выборкой (`--живое`) в ЖИВОМ дереве проекта.
#
# Контракт, который судится (train_gates "<каталог журнала>", план фазы 0, Task 4):
#   * живая выборка идёт после зелёного среза, ДО уборки дерева среза: ровно один вызов
#     `gates.sh --только <живые> --всё`, корень ворот — живой PROJECT_DIR, не
#     …/.claude/worktrees/release-train-*; PROJECT_DIR — живой, HARNESS_STARTER — живой
#     пакет, а не вид пакета на срезе (решение Ф-2);
#   * вывод всегда несёт `живое судится на машине: N (<имена>), красных K`
#     (`живое судится на машине: 0` — когда живого в диапазоне нет); красная живая держит
#     поезд: `rc=1 состояние=красное живое`, `ОТКАЗ: красное живое: <имена>`;
#   * счёт среза (TRAIN_SELECTED, TRAIN_RED) живой выборкой не затирается — его пишет
#     журнал поезда;
#   * срез красный — живая выборка не гоняется (поезд уже стоит);
#   * живая выборка не ждёт места пула тяжёлых прогонов и ключа кэша не считает:
#     она секундная, а чек-лист зовёт её до метки выпуска, где доли мест у поезда ещё нет;
#   * без gates-live.yaml — живой выборки нет, gates.sh зовётся один раз (в срезе).
#
# Функции publish.sh проба берёт РАЗБОРОМ исходника (все функции верхнего уровня и
# константы-литералы), как test_publish_gates_reuse.sh; пустое извлечение — провал.
# Отдельной пробой, а не в самотесте publish.sh: самотест живёт в файле механизма, а пробы
# пишет вид «тесты» (harness/config/model-artifacts.yaml). Двор свой: git-проект с
# подставным gates.sh (пишет вызов и корень), НАСТОЯЩИЙ select-checks.py — ссылкой.
# Судья среза (train_judge_slice, train_selection, train_core) живёт в judge-slice.sh, который
# publish.sh подключает: разбор берёт оба файла.
# Двери мутаций: PUBLISH_SH — путь publish.sh, JUDGE_SLICE_SH — путь judge-slice.sh (мутировать КОПИЮ).
set -uo pipefail
export LC_ALL=C.UTF-8
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="${PUBLISH_SH:-$HERE/publish.sh}"
JUDGE="${JUDGE_SLICE_SH:-$HERE/judge-slice.sh}"
# shellcheck disable=SC1091
source "$HERE/lib/selftest_cases.sh"
# Функции двери лежат частями в lib/publish_*.sh: текст берётся вместе с ними (копия дерева — со своими).
# shellcheck disable=SC1091
source "$HERE/lib/test_helpers.sh"
T=$(mktemp -d -t proba-publish-live-XXXXXX)
trap 'rm -rf "$T"' EXIT

shell_library <(demon_text "$SRC") "$JUDGE" > "$T/lib.sh"
for f in train_gates train_judge_slice train_selection train_core train_guard_args say; do
    grep -q "^$f() *{" "$T/lib.sh" || { echo "FAIL: функция $f не найдена в $SRC и $JUDGE"; exit 1; }
done
SCRIPTS_REAL="$HERE"
# shellcheck disable=SC1091
source "$T/lib.sh"

LIVE_YAML='живое:
  - проверка: "правленая"
    почему: стенд — судит машину
    выпуск: стенд — судит и то, что едет копиям
'
# «правленая» без признака выпуска — как «указания» (память и inbox смены): поезд её не судит
# нигде — ни в срезе, ни на машине; её сигнал остаётся в pre-commit и gates.sh.
SHIFT_YAML='живое:
  - проверка: "правленая"
    почему: стенд — судит состояние смены
'
# Двор: «правленая» (живая, файл a.sh) и «срезовая» (не живая, файл b.sh) — обе задеты
# диапазоном S0..S1. Подставной gates.sh пишет «gates <доводы>» и следом строку «ворота-где»
# (имя не с «gates»): корень ворот, PROJECT_DIR и HARNESS_STARTER вызова.
yard() {  # $1=двор $2=текст gates-live.yaml (пусто — файла нет) → проект с S0 и S1
    local d="$1" p="$1/проект"
    mkdir -p "$p/scripts" "$p/harness/config" "$d/лог" "$d/живой-пакет" "$d/вид-пакета"
    { printf 'D="%s"\n' "$d"; cat <<'SH'
# Как боевые ворота: без метки места — через обёртку пула (её кладёт случай 6).
[ -n "${HEAVY_SLOT_HELD:-}" ] || [ ! -e "$D/heavy-slot.sh" ] \
    || exec bash "$D/heavy-slot.sh" -- bash "$0" "$@"
echo "автовходы=${GATES_AUTO_INPUTS:-1}" > "$D/как-шла"
echo "gates $*" >> "$D/звали"
ONLY="${2:-}"; GREEN=0; RED=0; UNRUN=0
cd "$(dirname "$0")/.." || exit 2
ROOT_HERE=$(pwd -P)
echo "ворота-где $ROOT_HERE проект=${PROJECT_DIR:-} пакет=${HARNESS_STARTER:-}" >> "$D/звали"
проверка() {
    local n="$1"; shift
    case "|$ONLY|" in *"|$n|"*) ;; *) return ;; esac
    # Метка «срез-не-прогнано»: «срезовая» выбрана, но не исполнена — как боевой gates_unrun_report.
    [ "$n" = срезовая ] && [ -e "$D/срез-не-прогнано" ] && { UNRUN=1; return; }
    if "$@" > /dev/null 2>&1; then GREEN=$((GREEN + 1)); else RED=$((RED + 1)); printf '  ПЛОХО · %s (код 1)\n' "$n"; fi
}
проверка "правленая" bash scripts/a.sh
проверка "срезовая" bash scripts/b.sh
# Счёт «не прогнано» — в коде выхода, не в «красных» итога (gates.sh: HK_RC/QUAR_RC + GATES_UNRUN_N).
[ "$UNRUN" = 0 ] || echo "  выбрано, не прогнано: 1 (срезовая)"
echo "=== итог: зелёных $GREEN, красных $RED ==="
# Метка «живое-карантин»: красная «правленая» под годной карточкой — суд карантина гасит код.
if [ -e "$D/живое-карантин" ] && [ "$RED" != 0 ]; then
    echo "  карантин · правленая — красный, карточка hr.proba, до 2099-01-01"; exit "$UNRUN"
fi
[ "$RED" = 0 ] && [ "$UNRUN" = 0 ]
SH
    } > "$p/scripts/gates.sh"
    # «правленая» краснеет только в живом дереве (машина красна), «срезовая» — по метке двора.
    printf '[ -e "%s/живое-красно" ] && [ "$(pwd -P)" = "%s" ] && exit 1\nexit 0\n' \
        "$d" "$(cd "$p" && pwd -P)" > "$p/scripts/a.sh"
    printf '[ -e "%s/срез-красно" ] && exit 1\nexit 0\n' "$d" > "$p/scripts/b.sh"
    printf 'exit 0\n' > "$p/scripts/core.sh"
    printf 'ядро:\n  - имя: ядро стенда\n    команда: "bash scripts/core.sh"\nядро_потолок_мин: 0.5\nвыбор: { потолок_мин: 0.5 }\n' \
        > "$p/harness/config/release-train.yaml"
    printf 'механизмы: []\n' > "$p/harness/config/mechanisms.yaml"
    [ -z "$2" ] || printf '%s' "$2" > "$p/harness/config/gates-live.yaml"
    printf 'print("карточки стенда")\n' > "$p/scripts/self-prompt.py"
    ln -s "$HERE/select-checks.py" "$p/scripts/select-checks.py"
    git -C "$p" init -q -b master
    printf '.claude/\n' > "$p/.gitignore"
    git -C "$p" add -A && git -C "$p" -c user.name=t -c user.email=t@t commit -qm "прошлый выпуск"
    printf '# правка\n' >> "$p/scripts/a.sh"; printf '# правка\n' >> "$p/scripts/b.sh"
    git -C "$p" -c user.name=t -c user.email=t@t commit -qam "правка a.sh и b.sh"
}
OUT=""
train() {  # $1=двор → OUT: вывод train_gates и строка «rc=… состояние=… ворота=… выбрано=… красных=…»
    local d="$1"; rm -f "$d/звали"
    # Состояние хода — с нуля: разбор берёт и литералы основного хода (TRAIN_STATE="нечего везти").
    OUT=$( TRAIN_STATE=""; TRAIN_GATES=""; TRAIN_SELECTED=""; TRAIN_RED=""
           PROJECT_DIR="$d/проект"; HARNESS_STARTER="$d/живой-пакет"; export HARNESS_STARTER
           PACKAGE_VIEW="$d/вид-пакета"
           TRAIN_PREV_PROJECT=$(git -C "$PROJECT_DIR" rev-parse HEAD~1)
           TRAIN_SLICE_PROJECT=$(git -C "$PROJECT_DIR" rev-parse HEAD)
           TRAIN_SLICE_PACKAGE=срез-пакета
           train_gates "$d/лог" 2>&1
           echo "rc=$? состояние=${TRAIN_STATE:-} ворота=${TRAIN_GATES:-} выбрано=${TRAIN_SELECTED:-} красных=${TRAIN_RED:-}"
           train_guard_args; echo "дверь=$(printf '%s|' "${TRAIN_GUARD_ARGS[@]}")" )
}
# Без трубы: grep -q уходит на первом совпадении, printf ловит SIGPIPE, и pipefail делает найденное «нет».
has() { [[ $OUT == *"$1"* ]] && echo есть || echo нет; }
called() { local n; n=$(grep -c "^gates " "$1/звали" 2>/dev/null); echo "${n:-0}"; }
calls_of() { local n; n=$(grep -cxF -- "gates $2" "$1/звали" 2>/dev/null); echo "${n:-0}"; }  # $1=двор $2=доводы
# Корень ворот вызова с данными доводами: строка «ворота-где» сразу за строкой вызова.
where_of() {  # $1=двор $2=доводы → «<корень> проект=… пакет=…»
    awk -v want="gates $2" 'take { sub(/^ворота-где /, ""); print; exit } $0 == want { take=1 }' "$1/звали" 2>/dev/null
}

PD="$T/поезд-живое"
yard "$PD" "$LIVE_YAML"
LIVE=$(cd "$PD/проект" && pwd -P)
case_check "двор: выбор поезда без вычитания задевает обе проверки (стенд судит то, что думает)" \
    "правленая|срезовая" "$(python3 -I "$HERE/select-checks.py" --корень "$PD/проект" --имена \
        --диапазон "$(git -C "$PD/проект" rev-parse HEAD~1)..$(git -C "$PD/проект" rev-parse HEAD)")"

echo "── 1. БОЛЬНОЙ: живое не судится в срезе ──"
train "$PD"
case_check "1: «gates --только правленая --всё» позвана ровно раз" "1" \
    "$(calls_of "$PD" '--только правленая --всё')"
case_check "1: её корень — живой проект, PROJECT_DIR живой, HARNESS_STARTER — живой пакет (Ф-2)" \
    "$LIVE проект=$PD/проект пакет=$PD/живой-пакет" "$(where_of "$PD" '--только правленая --всё')"
case_check "1: срез судит только «срезовая», в дереве среза" "да" \
    "$(where_of "$PD" '--только срезовая --всё' | grep -q '/.claude/worktrees/release-train-' && echo да || echo нет)"
case_check "1: gates.sh позван дважды (срез и живое)" "2" "$(called "$PD")"

echo "── 2. строка живой выборки и итог ──"
case_check "2: вывод «живое судится на машине: 1 (правленая), красных 0»" "есть" \
    "$(has 'живое судится на машине: 1 (правленая), красных 0')"
case_check "2: поезд зелёный" "есть" "$(has 'rc=0 состояние= ворота=зелёные')"
case_check "2: без карантина — ни «в карантине», ни --в-карантине у двери" "нет нет" \
    "$(has 'в карантине') $(has '--в-карантине')"
case_check "2: счёт среза не затёрт: выбрано 1 в замке 1 и в TRAIN_SELECTED" "есть есть" \
    "$(has ', выбрано 1, красных 0') $(has 'выбрано=1 красных=0')"

echo "── 3. живая красная держит поезд ──"
touch "$PD/живое-красно"
train "$PD"
rm -f "$PD/живое-красно"
case_check "3: rc=1 состояние=красное живое" "есть" "$(has 'rc=1 состояние=красное живое ворота=красное живое')"
case_check "3: «ОТКАЗ: красное живое: правленая»" "есть" "$(has 'ОТКАЗ: красное живое: правленая')"
case_check "3: «живое судится на машине: 1 (правленая), красных 1»" "есть" \
    "$(has 'живое судится на машине: 1 (правленая), красных 1')"
case_check "3: TRAIN_RED среза не затёрт живой красной" "есть" "$(has 'выбрано=1 красных=0')"

echo "── 3а. живая красная под карантином видна (MINOR-3 ревью фазы 0) ──"
# Поломка: train_live восстанавливает TRAIN_QUARANTINED* среза — живая красная под годной карточкой
# проходит молча: ни в строке «живое судится на машине», ни в доводах двери согласия.
touch "$PD/живое-красно" "$PD/живое-карантин"
train "$PD"
rm -f "$PD/живое-красно" "$PD/живое-карантин"
case_check "3а: поезд едет (карантин гасит живую красную)" "есть" "$(has 'rc=0 состояние= ворота=зелёные')"
case_check "3а: «живое судится на машине: 1 (правленая), красных 0, в карантине 1 (правленая)»" "есть" \
    "$(has 'живое судится на машине: 1 (правленая), красных 0, в карантине 1 (правленая)')"
case_check "3а: дверь согласия несёт живую карантинную: --в-карантине правленая" "есть" \
    "$(has 'дверь=--срез|срез-пакета|--в-карантине|правленая|')"

echo "── 3б. отказ при «выбрано, не прогнано» называет имена (MINOR-1 ревью фазы 0) ──"
# Поломка: train_selection берёт имена только из «ПЛОХО ·» — срез красен лишь кодом «не прогнано»,
# а отказ печатает «код ворот без имён, см. <журнал>».
touch "$PD/срез-не-прогнано"
train "$PD"
rm -f "$PD/срез-не-прогнано"
case_check "3б: поезд стоит красным выбором" "есть" "$(has 'rc=1 состояние=красный выбор')"
case_check "3б: «ОТКАЗ: красные в выборе: срезовая (не прогнано) — срез не едет»" "есть" \
    "$(has 'ОТКАЗ: красные в выборе: срезовая (не прогнано) — срез не едет')"
case_check "3б: «код ворот без имён» не печатается" "нет" "$(has 'код ворот без имён')"

echo "── 4. срез красный — живая выборка не гоняется ──"
touch "$PD/срез-красно"
train "$PD"
rm -f "$PD/срез-красно"
case_check "4: поезд стоит красным выбором" "есть" "$(has 'rc=1 состояние=красный выбор')"
case_check "4: живая не звана" "0" "$(calls_of "$PD" '--только правленая --всё')"

echo "── 4а. БОЛЬНОЙ: живая без признака выпуска (как «указания») поезд не держит ──"
# Поломка: поезд гонит всё «живое» на машине — красная «указания» (не занесено в ORDERS.md)
# отказывала ходу 04.12 07:03 и 07:14, хотя к выпуску она не относится.
PS="$T/поезд-смена"
yard "$PS" "$SHIFT_YAML"
touch "$PS/живое-красно"
train "$PS"
case_check "4а: поезд едет при красной живой без признака выпуска" "есть" "$(has 'rc=0 состояние= ворота=зелёные')"
case_check "4а: отказа «красное живое» нет" "нет" "$(has 'ОТКАЗ: красное живое')"
case_check "4а: живая без признака не звана ни на машине, ни в срезе" "0 0" \
    "$(calls_of "$PS" '--только правленая --всё') $(calls_of "$PS" '--только правленая|срезовая --всё')"
case_check "4а: «живое судится на машине: 0»" "есть" "$(has 'живое судится на машине: 0')"
case_check "4а: проверка без признака (срезовая) — в поезде, в срезе" "1" "$(calls_of "$PS" '--только срезовая --всё')"
touch "$PS/срез-красно"
train "$PS"
case_check "4а: красная проверка кода (срезовая) рядом держит поезд" "есть" "$(has 'rc=1 состояние=красный выбор')"

echo "── 5. без gates-live.yaml — как прежде ──"
PN="$T/поезд-без-живого"
yard "$PN" ""
train "$PN"
case_check "5: поезд зелёный" "есть" "$(has 'rc=0 состояние= ворота=зелёные')"
case_check "5: gates.sh позван один раз — в срезе, с обеими" "1 да" \
    "$(called "$PN") $(where_of "$PN" '--только правленая|срезовая --всё' | grep -q '/.claude/worktrees/release-train-' && echo да || echo нет)"
case_check "5: «живое судится на машине: 0»" "есть" "$(has 'живое судится на машине: 0')"

echo "── 6. БОЛЬНОЙ: все места пула заняты пробами, метки выпуска ещё нет ──"
# Чек-лист поезда ждал бы места полчаса ради секундной проверки. Обёртка настоящая, пул
# свой: одно место, его держит flock стенда.
PP="$T/поезд-пул"
yard "$PP" "$LIVE_YAML"
mkdir -p "$PP/места/heavy-slots"
ln -s "$HERE/heavy-slot.sh" "$PP/heavy-slot.sh"
printf 'HEAVY_SLOTS=1\nREMOTE_RUNNER=\n' > "$PP/harness.conf"
printf 'LOG_DIR=%s\n' "$PP/места" > "$PP/install.conf"
in_pool() (  # $@=команда в среде своего пула, без унаследованного места и метки выпуска
    unset HEAVY_SLOT_HELD HARNESS_IN_CHECKS_SLICE HARNESS_RELEASE_PID GATES_AUTO_INPUTS
    export HARNESS_INSTALL_CONF="$PP/install.conf" HARNESS_CONF="$PP/harness.conf" LOG_DIR="$PP/места" HARNESS_LOG_DIR="$PP/места" HEAVY_SLOTS=1 \
        HARNESS_RELEASE_MARK="$PP/места/release.mark" HARNESS_CHECKS_SLICE_CGROUP_FILE=/dev/null
    "$@"
)
checklist_live_run() {  # train_live одна, как в чек-листе → «<код> <сколько раз позвана>»
    PROJECT_DIR="$PP/проект"
    TRAIN_PREV_PROJECT=$(git -C "$PROJECT_DIR" rev-parse HEAD~1)
    TRAIN_SLICE_PROJECT=$(git -C "$PROJECT_DIR" rev-parse HEAD)
    train_live "$PP/лог/живое.log" > /dev/null 2>&1
    echo "$? $(called "$PP")"
}
: > "$PP/лог/живое.log"
exec {POOL_FD}>"$PP/места/heavy-slots/1.lock"
flock -n "$POOL_FD"
case_check "6: стенд: заявка пробы при занятом месте ждёт (timeout 124)" "124" \
    "$(in_pool timeout 5 bash "$PP/heavy-slot.sh" -- true > /dev/null 2>&1; echo $?)"
case_check "6: живая выборка места не ждёт: код 0, позвана раз" "0 1" "$(in_pool checklist_live_run)"
case_check "6: ключ кэша по автовходам не считается" "автовходы=0" \
    "$(cat "$PP/как-шла" 2>/dev/null)"
exec {POOL_FD}>&-

[ "$CASES_PATHS" -gt 0 ] || { echo "FAIL: ни одного случая"; exit 1; }
[ "$CASES_FAILED" -gt 0 ] && printf '%s\n' "$OUT" | tail -5 | sed 's/^/      последний ход: /'
echo "SELFTEST: $([ "$CASES_FAILED" = 0 ] && echo зелёный || echo КРАСНЫЙ) ($CASES_PATHS проверок, неудач $CASES_FAILED)"
[ "$CASES_FAILED" = 0 ]
