#!/usr/bin/env bash
# Проба: выборка ворот (gates.sh --только) не называет зелёным то, чего не гоняла.
# Каждое имя выборки, которое ни разу не прошло фильтр `проверка`, печатается строкой
# «  выбрано, не прогнано: N (<имена>)» и прибавляется к коду выхода.
#
# Почему. Слияние 24.11 11:03 выбрало тяжёлую «двери согласия» без --всё: проверка
# не шла, итог сказал «зелёных 0, красных 0», код 0, и ветка влилась. Поезд №2 нашёл
# её красной на master. Несуществующее имя («чтение настроек|нет-такой-проверки»)
# так же молча давало зелёный (спека «выпуск без новых красных» §0.1).
#
# Контракт, который судится (план docs/plans/2026-11-26-release-always-green-phase0.md, Task 1):
#   1. тяжёлое имя без --всё → строка «не прогнано: 1 (attention-word)», код = 1;
#   2. то же с --всё → проверка идёт, строки нет, код 0;
#   3. лёгкое имя плюс несуществующее → лёгкое идёт, несуществующее названо, код = 1;
#   4. имя разработки при HARNESS_DEV_GATES=0 — прошло фильтр, пропущено как разработки:
#      «не идут: …» есть, «не прогнано» НЕТ (иначе на копии краснела бы каждая выборка);
#   5. повтор имени не считается дважды;
#   6. второй выход gates.sh — ветка --хакатон — тоже считает не прогнанное;
#   7. `--кроме "<имена>"` (план docs/plans/2026-11-26-release-always-green-phase1.md, Task 4):
#      исключённое имя не идёт, названо строкой «  не идут: судятся на машине (N: <имена>)»,
#      остальная выборка идёт, код 0;
#   8. исключённое имя выборки не попадает в «выбрано, не прогнано» (отметка GATES_SEEN
#      раньше исключения);
#   9. `--кроме` после `--только` разбирается так же (выбор Task 4: порядок доводов свободен).
#  10. `--кроме` во втором выходе (--хакатон): исключённое не идёт и названо той же строкой.
# Выборка с --всё печатает «секунды тяжёлой части: N» (решение Ф-1: стена от входа в раздел
# --всё до конца его gates_wait_all) — очередь пишет её в «тяжёлых_с»; без --всё строки нет.
#  11. проверку под годной записью карантина с признаком «не_гонять_в_срезе» (он — для суда
#      среза, judge-slice.sh) сами ворота гонят.
# Во всех случаях поле «код» строки итога = код выхода, «красных» и «новых» = 0:
# невыполненное имя — не красная проверка.
#
# Стенд свой: копия отслеживаемых scripts/, harness/, .gitignore судимого дерева во
# временном git-репозитории, свои LOG_DIR и GATES_TIMING_DIR, свои карантин (пуст),
# карта, список разработки (attention-word) и состав хакатона (одна проверка «стенд»).
# Дверь мутаций: GATES_UNRUN_PROBE_SRC — корень судимого дерева (копия проекта).
set -uo pipefail
export LC_ALL=C.UTF-8

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "${GATES_UNRUN_PROBE_SRC:-$HERE/..}" && pwd)"
# shellcheck disable=SC1091
source "$HERE/lib/selftest_cases.sh"

STAND=$(mktemp -d -t proba-gates-unrun-XXXXXX)
trap 'rm -rf "$STAND"' EXIT
TREE="$STAND/tree"
LOGS="$STAND/log"
mkdir -p "$TREE" "$LOGS"
if git -C "$SRC" rev-parse --git-dir >/dev/null 2>&1; then
    (cd "$SRC" && git ls-files -z --cached --others --exclude-standard -- scripts harness .gitignore \
        | tar --null -T - -cf -) | tar -xf - -C "$TREE"
else
    cp -r "$SRC/scripts" "$SRC/harness" "$TREE/"
    [ -f "$SRC/.gitignore" ] && cp "$SRC/.gitignore" "$TREE/"
fi
stand_git() { GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
              git -C "$TREE" -c user.name=proba -c user.email=p@p "$@"; }

# Имена стенда берутся РАЗБОРОМ судимого gates.sh, не верой: если тяжёлая проверка
# уехала из раздела --всё или лёгкая переименована, проба судила бы пустоту.
# attention-word объявлена циклом (`проверка "$(basename "$f" .py)"`), parse_checks
# select-checks.py её не видит — её место судим по тексту раздела --всё.
HEAVY=attention-word
LIGHT="чтение настроек"
HEAVY_SECTION=$(awk '/^if \[ "\$\{1:-\}" = "--всё" \]; then/{on=1} on{print} on&&/^fi/{exit}' "$TREE/scripts/gates.sh")
LIGHT_PARSED=$(python3 -I - "$TREE/scripts" "$LIGHT" <<'PY'
import importlib.util, sys
from pathlib import Path
scripts = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("select_checks", scripts / "select-checks.py")
mod = importlib.util.module_from_spec(spec)
sys.modules["select_checks"] = mod
spec.loader.exec_module(mod)
checks = mod.parse_checks((scripts / "gates.sh").read_text(encoding="utf-8"))
print("лёгкая" if any(c.name == sys.argv[2] and not c.heavy for c in checks) else
      f"нет среди {len(checks)}")
PY
)
case_check "стенд: раздел --всё в gates.sh найден" "да" "$([ -n "$HEAVY_SECTION" ] && echo да || echo нет)"
case_check "стенд: $HEAVY — в разделе --всё" "да" \
    "$(printf '%s\n' "$HEAVY_SECTION" | grep -q "scripts/$HEAVY.py" && echo да || echo нет)"
case_check "стенд: $LIGHT — лёгкая в разборе parse_checks" "лёгкая" "$LIGHT_PARSED"
case_check "стенд: нет-такой-проверки в gates.sh нет" "нет" \
    "$(grep -qF 'нет-такой-проверки' "$TREE/scripts/gates.sh" && echo да || echo нет)"

# Карантин пуст: суд карантина отдаёт число красных, код выхода — чистое «красных + N».
printf 'карантин: []\n' > "$TREE/harness/config/gates-quarantine.yaml"
cat > "$TREE/harness/config/gates-harness-dev.yaml" <<EOF
проверки:
  - имя: $HEAVY
    почему: стенд пробы «выбрано, не прогнано» — имя разработки
EOF
cat > "$TREE/harness/config/gates-hackathon.yaml" <<'EOF'
checks:
  - name: стенд
    cmd: 'echo стенд'
EOF
cat > "$TREE/dev-map.yaml" <<'EOF'
version: 1
queue: []
layers:
  - { id: infra, label: "Инфра", color: "#5aa06a" }
lines:
  - id: core
    layer: infra
    name: "Ядро"
    tasks:
      - id: hr.proba
        status: wip
        title: "Карта стенда"
        summary: "образец пробы выборки ворот"
EOF
stand_git init -q
printf '__pycache__/\n*.pyc\n' >> "$TREE/.git/info/exclude"
stand_git add -A
stand_git commit -qm "стенд выборки ворот"

GATES_OUT=""
GATES_RC=""
# Без автовходов кэша и без уборки чужих стендов машины: выборку они не меняют, а разбор автовходов
# всех проверок ворот шёл минуту с лишним на каждый прогон. Зелёная здесь всегда прогнана, не из кэша.
run_gates() {  # $1 = HARNESS_DEV_GATES, далее доводы gates.sh; код — в GATES_RC
    local dev=$1; shift
    GATES_OUT=$(cd "$TREE" && LOG_DIR="$LOGS" GATES_TIMING_DIR="$LOGS" HARNESS_DEV_GATES="$dev" \
                GATES_AUTO_INPUTS=0 GATES_NO_CACHE=1 GATES_STAND_PREFIX="$STAND/proba-" \
                GIT_CONFIG_GLOBAL=/dev/null PYTHONDONTWRITEBYTECODE=1 \
                timeout 400 bash "$TREE/scripts/gates.sh" "$@" 2>&1)
    GATES_RC=$?
}
last() {  # $1 = поле → значение из последней строки итога (JSON для не-строк)
    python3 - "$LOGS/ворота-итог.jsonl" "$1" <<'PY'
import json, sys
from pathlib import Path
path, key = Path(sys.argv[1]), sys.argv[2]
rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []
if not rows:
    print("нет-строки"); sys.exit()
value = rows[-1].get(key, "нет-поля")
print(value if isinstance(value, str) else json.dumps(value))
PY
}
summary_lines() { local n=0; [ -f "$LOGS/ворота-итог.jsonl" ] && n=$(grep -c . "$LOGS/ворота-итог.jsonl"); echo "${n:-0}"; }
has_line() { printf '%s\n' "$GATES_OUT" | grep -qxF -- "$1" && echo есть || echo нет; }
has_prefix() { printf '%s\n' "$GATES_OUT" | grep -qF -- "$1" && echo есть || echo нет; }
unrun_lines() { printf '%s\n' "$GATES_OUT" | grep -c 'выбрано, не прогнано'; }
heavy_secs_lines() { printf '%s\n' "$GATES_OUT" | grep -cE '^ *секунды тяжёлой части: [0-9]+([.,][0-9]+)?$'; }
# Общее для каждого случая: прогон дошёл до итога, строка итога дописана, «код» = код
# выхода, «красных» и «новых» не выросли от не прогнанного.
judge_summary() {  # $1 = метка случая, $2 = строк итога до прогона, $3 = ждём код
    case_check "$1: прогон дошёл до итога" "есть" "$(has_prefix '=== итог: зелёных')"
    case_check "$1: строка итога дописана" "$(($2 + 1))" "$(summary_lines)"
    case_check "$1: код выхода" "$3" "$GATES_RC"
    case_check "$1: поле «код» = код выхода" "$GATES_RC" "$(last код)"
    case_check "$1: красных 0" "0" "$(last красных)"
}

UNRUN_HINT="  (проверки раздела --всё идут только с ключом --всё)"
echo "── 1. БОЛЬНОЙ: тяжёлое имя без --всё ──"
n=$(summary_lines); run_gates 1 --только "$HEAVY"
case_check "1: строка «не прогнано» называет $HEAVY" "есть" "$(has_line "  выбрано, не прогнано: 1 ($HEAVY)")"
case_check "1: проверка не шла" "нет" "$(has_prefix "  ок · $HEAVY")"
# Без подсказки тяжёлое имя без --всё неотличимо от опечатки (находка копии 16.12).
case_check "1: подсказка о ключе --всё" "есть" "$(has_line "$UNRUN_HINT")"
judge_summary 1 "$n" 1
case_check "1: новых 0" "0" "$(last новых)"

echo "── 2. тяжёлое имя с --всё ──"
n=$(summary_lines); run_gates 1 --только "$HEAVY" --всё
case_check "2: проверка шла и зелёная" "есть" "$(has_prefix "  ок · $HEAVY")"
case_check "2: строки «не прогнано» нет" "0" "$(unrun_lines)"
case_check "2: с --всё подсказки нет" "нет" "$(has_line "$UNRUN_HINT")"
# Решение Ф-1 фазы 0: стена раздела --всё — строкой вывода; её берёт очередь в «тяжёлых_с».
case_check "2: строка «секунды тяжёлой части: N»" "1" "$(heavy_secs_lines)"
judge_summary 2 "$n" 0

echo "── 3. лёгкое имя и несуществующее ──"
n=$(summary_lines); run_gates 1 --только "$LIGHT|нет-такой-проверки"
case_check "3: лёгкая шла" "есть" "$(has_prefix "  ок · $LIGHT")"
case_check "3: строка «не прогнано» называет только несуществующее" "есть" \
    "$(has_line '  выбрано, не прогнано: 1 (нет-такой-проверки)')"
judge_summary 3 "$n" 1
case_check "3: новых 0" "0" "$(last новых)"

echo "── 4. имя разработки при HARNESS_DEV_GATES=0 ──"
n=$(summary_lines); run_gates 0 --только "$HEAVY" --всё
case_check "4: пропуск разработки назван" "есть" \
    "$(has_prefix "  не идут: проверки разработки харнеса (1: $HEAVY)")"
case_check "4: строки «не прогнано» нет" "0" "$(unrun_lines)"
judge_summary 4 "$n" 0

echo "── 5. повтор имени ──"
n=$(summary_lines); run_gates 1 --только "$LIGHT|$LIGHT"
case_check "5: лёгкая шла" "есть" "$(has_prefix "  ок · $LIGHT")"
case_check "5: строки «не прогнано» нет" "0" "$(unrun_lines)"
case_check "5: без --всё строки «секунды тяжёлой части» нет" "0" "$(heavy_secs_lines)"
judge_summary 5 "$n" 0

echo "── 6. второй выход: --хакатон ──"
n=$(summary_lines); run_gates 1 --только "нет-такой-проверки" --хакатон
case_check "6: режим хакатон" "хакатон" "$(last режим)"
case_check "6: строка «не прогнано» называет несуществующее" "есть" \
    "$(has_line '  выбрано, не прогнано: 1 (нет-такой-проверки)')"
judge_summary 6 "$n" 1

echo "── 7. БОЛЬНОЙ фазы 1: --кроме исключает имя со своей строкой ──"
n=$(summary_lines); run_gates 1 --кроме "$LIGHT" --только "$LIGHT|$HEAVY" --всё
case_check "7: исключённая $LIGHT не шла" "нет" "$(has_prefix "  ок · $LIGHT")"
case_check "7: строка пропуска называет исключённую" "есть" \
    "$(has_prefix "  не идут: судятся на машине (1: $LIGHT)")"
case_check "7: тяжёлая выборки $HEAVY шла и зелёная" "есть" "$(has_prefix "  ок · $HEAVY")"
case_check "8: исключённое имя выборки — не «выбрано, не прогнано»" "0" "$(unrun_lines)"
judge_summary 7 "$n" 0

echo "── 9. --кроме после --только ──"
n=$(summary_lines); run_gates 1 --только "$LIGHT|$HEAVY" --кроме "$LIGHT" --всё
case_check "9: исключённая $LIGHT не шла" "нет" "$(has_prefix "  ок · $LIGHT")"
case_check "9: строка пропуска называет исключённую" "есть" \
    "$(has_prefix "  не идут: судятся на машине (1: $LIGHT)")"
case_check "9: тяжёлая выборки $HEAVY шла" "есть" "$(has_prefix "  ок · $HEAVY")"
case_check "9: строки «не прогнано» нет" "0" "$(unrun_lines)"
judge_summary 9 "$n" 0

echo "── 10. --кроме во втором выходе: --хакатон ──"
n=$(summary_lines); run_gates 1 --кроме "стенд" --хакатон
case_check "10: режим хакатон" "хакатон" "$(last режим)"
case_check "10: исключённая «стенд» не шла" "нет" "$(has_prefix "  ок · стенд")"
case_check "10: строка пропуска называет исключённую" "есть" \
    "$(has_prefix "  не идут: судятся на машине (1: стенд)")"
judge_summary 10 "$n" 0

echo "── 11. карантин с признаком «не_гонять_в_срезе»: ворота гонят ──"
cat > "$TREE/harness/config/gates-quarantine.yaml" <<EOF
карантин:
  - гейт: "$LIGHT"
    карточка: hr.proba
    заведено: "$(date +%F)"
    срок: "$(date -d '+3 days' +%F)"
    не_гонять_в_срезе: true
EOF
n=$(summary_lines); run_gates 1 --только "$LIGHT"
case_check "11: $LIGHT прогнана" "есть" "$(has_prefix "  ок · $LIGHT")"
judge_summary 11 "$n" 0

[ "$CASES_PATHS" -gt 0 ] || { echo "FAIL: ни одного случая"; exit 1; }
[ "$CASES_FAILED" -gt 0 ] && printf '%s\n' "$GATES_OUT" | tail -5 | sed 's/^/      последний прогон: /'
echo "SELFTEST: $([ "$CASES_FAILED" = 0 ] && echo зелёный || echo КРАСНЫЙ) ($CASES_PATHS проверок, неудач $CASES_FAILED)"
[ "$CASES_FAILED" = 0 ]
