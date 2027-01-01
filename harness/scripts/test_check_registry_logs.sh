#!/usr/bin/env bash
#
# test_check_registry_logs.sh — проба: check-registry.py сверяет, что журнал,
# названный в реестре, на машине есть. Без сверки имена журналов разошлись с
# кроном после перевода, и счётчики по имени ослепли молча (карточка
# hr.zhurnaly-demonov-nazvany-nesushchestvuyushchimi-imenami).
#
# КОНТРАКТ ВЫВОДА (для правки check-registry.py):
#   ровно одна строка-итог сверки, всегда, даже при нуле:
#       журналов из реестра нет: <N>
#   и на каждый отсутствующий журнал — строка с его именем (как претензия).
#   Исключение — штампа установки нет: тогда вместо итога одна строка
#       журналы не судятся: штампа установки шаг_9.done нет (<путь>) — …
#   Общий код возврата пробу не волнует: его держат красным другие дыры
#   реестра, поэтому судим только строку итога и имя.
#
# Случаи:
#   1. живой реестр (копия system-jobs.yaml и mechanisms.yaml как есть) и свой
#      каталог журналов, где лежит каждый журнал реестра, — «журналов из реестра
#      нет: 0». Каталог свой, а не боевой: прибор мутаций даёт пробе пустой
#      LOG_DIR, и на боевом каталоге чистая копия краснела («нет: 37»);
#      есть ли журналы на ЭТОЙ машине, судит сам check-registry.py в воротах;
#   1б. журнала пробы установки нет (полных ворот не было) — не претензия;
#   2. в копии system-jobs.yaml у первого задания журнал подменён на имя,
#      которого нет, — N больше, чем в случае 1, и подменённое имя названо.
#   3. свежая установка (штамп шага crontab полчаса назад): журнала редкого
#      демона (месячная ревизия или недельная проба восстановления — какой из
#      них разбор расписаний назовёт ждущим) нет, а его срок ещё не наступал — не претензия, а строка
#      «журналов ждут первого запуска: 1 (<имя>)»; журнала speed-mode (каждые
#      2 мин) нет — претензия, его срок прошёл;
#   4. установка 40 суток назад — тот же отсутствующий журнал уже претензия;
#   5. штампа нет вовсе — демоны на этой машине не ставились (стенд поезда:
#      crontab подставной), журналы не судятся, и это названо строкой;
#   9. задание, которое режим харнеса не пускает, журнала не пишет: прежний стирает уборка
#      по сроку — не претензия; тот же журнал в режиме, где задание идёт, — претензия;
#   10. месячный демон между запусками: журнал старше срока хранения уборка стёрла, а
#      планового запуска за этот срок не было — не претензия; был — претензия.
#   6. каталог штампов в check-registry.py тот же, что STAMP_DIR установщика.
#
# Каталог штампов установщика подменяется HARNESS_INSTALL_STEPS_DIR, каталог
# журналов — LOG_DIR (окружение старше конфига).
#
# Скрипт берёт корень из своего места, а не из ключа, поэтому оба случая идут
# во временной копии scripts/, harness/, .claude/: журналы же смотрятся живые.
#
# Дверь для мутаций: CHECK_REGISTRY_SRC — путь судимого скрипта.
#   bash scripts/test_check_registry_logs.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
SRC="${CHECK_REGISTRY_SRC:-$ROOT/scripts/check-registry.py}"

T=$(mktemp -d /tmp/proba-zhurnaly-reestra-XXXXXX)
trap 'rm -rf "$T"' EXIT

# Режим машины решал бы, какие журналы ждать: у стенда он свой, пустой.
printf 'HARNESS_MODE=""\n' > "$T/conf-plain"
export HARNESS_CONF="$T/conf-plain"

FAIL=0
ok()  { echo "  ✓ $1"; }
bad() { echo "  ✗ $1"; FAIL=1; }

# Копия корня: судимый скрипт кладётся на своё место, чтобы КОРЕНЬ указал сюда.
# $2 — корень-источник (по умолчанию живой).
make_root() {
    local dst="$1" src="${2:-$ROOT}"
    mkdir -p "$dst"
    cp -a "$src/scripts" "$src/harness" "$dst/"
    copy_claude "$src/.claude" "$dst/.claude"
    cp "$SRC" "$dst/scripts/check-registry.py"
}

# .claude без деревьев помощников: они — копии чужих веток (сотни МБ), реестр их
# не читает, а копия стенда шла час (17.11).
copy_claude() {  # $1 = источник, $2 = куда
    [ -d "$1" ] || return 0
    mkdir -p "$2"
    find "$1" -mindepth 1 -maxdepth 1 ! -name worktrees -exec cp -a {} "$2/" \;
}

# Число из строки итога; пусто — строки нет.
count_missing() {
    sed -n 's/^.*журналов из реестра нет: \([0-9][0-9]*\).*$/\1/p' "$1" | head -1
}

echo "проба: журналы из реестра существуют"

# ── 0. стенд не тащит деревья помощников ────────────────────────────────────
mkdir -p "$T/src0/scripts" "$T/src0/harness" "$T/src0/.claude/agents" "$T/src0/.claude/worktrees/agent-x"
: > "$T/src0/.claude/agents/a.md"
: > "$T/src0/.claude/worktrees/agent-x/marker"
make_root "$T/zero" "$T/src0"
if [ -e "$T/zero/.claude/worktrees" ]; then
    bad "0. стенд скопировал .claude/worktrees — деревья помощников в копии корня"
elif [ ! -f "$T/zero/.claude/agents/a.md" ]; then
    bad "0. стенд не скопировал .claude/agents (условие: остальной .claude нужен)"
else
    ok "0. стенд: .claude без worktrees"
fi

# ── 1. живой реестр, все журналы на месте ───────────────────────────────────
# Полный список имён — из вывода на пустом каталоге журналов при штампе
# 40 суток назад: без штампа журналы не судятся (случай 5), а при давнем
# никто уже не ждёт первого запуска.
make_root "$T/live"
mkdir -p "$T/steps-none" "$T/steps-fresh" "$T/steps-old" "$T/logs-empty" "$T/logs-all"
touch -d "30 minutes ago" "$T/steps-fresh/шаг_9.done"
touch -d "40 days ago" "$T/steps-old/шаг_9.done"
LOG_DIR="$T/logs-empty" HARNESS_INSTALL_STEPS_DIR="$T/steps-old" \
    python3 "$T/live/scripts/check-registry.py" > "$T/empty.out" 2>&1
sed -n 's/^.*журнал из реестра не найден на машине: \(.*\)$/\1/p' "$T/empty.out" > "$T/names"
# Месячный демон вдали от своего числа претензией не назван, а журнал стенду нужен.
grep -qxF project-revision.log "$T/names" || echo project-revision.log >> "$T/names"
while IFS= read -r name; do : > "$T/logs-all/$name"; done < "$T/names"
LOG_DIR="$T/logs-all" HARNESS_INSTALL_STEPS_DIR="$T/steps-old" \
    python3 "$T/live/scripts/check-registry.py" > "$T/live.out" 2>&1
N_LIVE=$(count_missing "$T/live.out")
if [ -z "$N_LIVE" ]; then
    bad "1. строки «журналов из реестра нет: N» нет в выводе"
elif [ "$N_LIVE" -ne 0 ]; then
    bad "1. журналов из реестра нет: $N_LIVE (ждём 0)"
    grep -F '.log' "$T/live.out" | head -10 | sed 's/^/      /'
else
    ok "1. живой реестр: журналов из реестра нет: 0"
fi

# ── 1б. полных ворот у копии не было ────────────────────────────────────────
# Журнал пробы установки пишет только полный прогон ворот: у копии, где его нет,
# отсутствие файла — не претензия. Реестр обязан его называть, иначе случай пуст.
PROBE_LOG_NAME="проба-установки.log"
if ! grep -qF "\$LOG_DIR/$PROBE_LOG_NAME" "$T/live/harness/config/mechanisms.yaml"; then
    bad "1б. условие не создано: реестр не называет $PROBE_LOG_NAME"
elif grep -qF "журнал из реестра не найден на машине: $PROBE_LOG_NAME" "$T/empty.out"; then
    bad "1б. копия без полных ворот: $PROBE_LOG_NAME назван претензией"
else
    ok "1б. копия без полных ворот: $PROBE_LOG_NAME не требуется"
fi

# ── 2. подмена имени журнала в копии ────────────────────────────────────────
make_root "$T/fake"
JOBS="$T/fake/harness/config/system-jobs.yaml"
REAL=$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1]))["задания"][0]["журнал"])' "$JOBS")
FAKE="proba-net-takogo-zhurnala-$$.log"
if [ -z "$REAL" ] || [ -e "$T/logs-all/$FAKE" ]; then
    bad "2. условие не создано: журнал первого задания «$REAL», подмена «$FAKE»"
else
    # Подмена по якорю — первая строка «журнал: <имя>», остальное не трогаем.
    python3 - "$JOBS" "$REAL" "$FAKE" <<'PY'
import sys
путь, было, стало = sys.argv[1:]
текст = open(путь, encoding="utf-8").read()
якорь = f"журнал: {было}"
assert якорь in текст, якорь
open(путь, "w", encoding="utf-8").write(текст.replace(якорь, f"журнал: {стало}", 1))
PY
    LOG_DIR="$T/logs-all" HARNESS_INSTALL_STEPS_DIR="$T/steps-old" \
        python3 "$T/fake/scripts/check-registry.py" > "$T/fake.out" 2>&1
    N_FAKE=$(count_missing "$T/fake.out")
    if [ -z "$N_FAKE" ]; then
        bad "2. строки «журналов из реестра нет: N» нет в выводе"
    elif [ "$N_FAKE" -le "${N_LIVE:-0}" ]; then
        bad "2. подмена «$REAL» -> несуществующий не увеличила счёт ($N_FAKE при живом ${N_LIVE:-?})"
    elif ! grep -qF "$FAKE" "$T/fake.out"; then
        bad "2. счёт вырос ($N_FAKE), но подменённое имя не названо"
    else
        ok "2. подмена краснит: журналов из реестра нет: $N_FAKE, имя названо"
    fi
fi

# ── 3–5. ждёт первого запуска ───────────────────────────────────────────────
# RARE — журнал, который при свежем штампе ещё ждёт первого запуска. Выбор —
# разбором расписаний теми же функциями, что у судьи (check-registry.py,
# ждут_первого_запуска): от часов стенда случай не зависит. Запас — час, чтобы
# момент не наступил, пока идёт проба. Месячная ревизия и недельная проба
# восстановления в один час не сходятся, одна из двух годится всегда.
pick_rare() {  # $1 = корень копии, $2 = штамп; печатает журнал или ничего
    python3 - "$1" "$2" project-revision.log проба-восстановления.log <<'PY'
import os, sys, time, yaml
корень, штамп, *кандидаты = sys.argv[1:]
sys.path.insert(0, os.path.join(корень, "scripts", "lib"))
import process_library, process_state
задания = yaml.safe_load(open(os.path.join(корень, "harness/config/system-jobs.yaml"),
                              encoding="utf-8"))["задания"]
установлено, порог = os.stat(штамп).st_mtime, time.time() + 3600
for журнал in кандидаты:
    выражения = {з["имя"]: process_library.on_calendar(з["расписание"])
                 for з in задания if з.get("журнал") == журнал}
    моменты = process_state.next_calendar(выражения, установлено).values()
    if выражения and all(м is not None and м > порог for м in моменты):
        print(журнал)
        break
PY
}
RARE=$(pick_rare "$T/live" "$T/steps-fresh/шаг_9.done")
FAST="speed-mode.log"

# $1 — каталог штампов, $2 — файл вывода; журналы: все, кроме RARE и FAST.
run_fresh() {
    rm -rf "$T/logs"; mkdir -p "$T/logs"
    while IFS= read -r name; do
        [ "$name" = "$RARE" ] || [ "$name" = "$FAST" ] || : > "$T/logs/$name"
    done < "$T/names"
    LOG_DIR="$T/logs" HARNESS_INSTALL_STEPS_DIR="$1" \
        python3 "$T/live/scripts/check-registry.py" > "$2" 2>&1
}
claimed() { grep -qF "журнал из реестра не найден на машине: $1" "$2"; }

if [ -z "$RARE" ]; then
    bad "3. условие не создано: ни у одного кандидата первый запуск не позже чем через час после штампа"
elif ! grep -qxF "$RARE" "$T/names" || ! grep -qxF "$FAST" "$T/names"; then
    bad "3. условие не создано: «$RARE» или «$FAST» не среди журналов реестра"
else
    run_fresh "$T/steps-fresh" "$T/fresh.out"
    if claimed "$RARE" "$T/fresh.out"; then
        bad "3. свежая установка: «$RARE» назван претензией, а его срок не наступал"
    elif ! grep -qF "журналов ждут первого запуска: 1 ($RARE)" "$T/fresh.out"; then
        bad "3. свежая установка: нет строки «журналов ждут первого запуска: 1 ($RARE)»"
        grep -F 'ждут' "$T/fresh.out" | sed 's/^/      /'
    elif ! claimed "$FAST" "$T/fresh.out"; then
        bad "3. свежая установка: «$FAST» не претензия, хотя срок каждые 2 мин прошёл"
    else
        ok "3. свежая установка: «$RARE» ждёт первого запуска, «$FAST» — претензия"
    fi

    # Запуск раз в неделю чаще срока хранения журнала; месячный — случай 10.
    RARE="проба-восстановления.log"
    run_fresh "$T/steps-old" "$T/old.out"
    if claimed "$RARE" "$T/old.out"; then
        ok "4. установка 40 суток назад: «$RARE» — претензия"
    else
        bad "4. установка 40 суток назад: «$RARE» не назван претензией"
    fi

    run_fresh "$T/steps-none" "$T/none.out"
    if claimed "$RARE" "$T/none.out" || claimed "$FAST" "$T/none.out"; then
        bad "5. штампа нет: журнал назван претензией, а демоны на машине не ставились"
    elif ! grep -q "журналы не судятся: штампа установки шаг_9.done нет" "$T/none.out"; then
        bad "5. штампа нет: нет строки «журналы не судятся: штампа установки шаг_9.done нет»"
    elif [ -n "$(count_missing "$T/none.out")" ]; then
        bad "5. штампа нет: печатается «журналов из реестра нет: N», хотя журналы не судились"
    else
        ok "5. штампа нет: журналы не судятся, и причина названа"
    fi
fi

# ── 6. каталог штампов совпадает с установщиком ─────────────────────────────
INSTALLER="$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import config; print(config.katalog_paketa())' "$ROOT/scripts/lib")/USTANOVIT.sh"
if [ ! -f "$INSTALLER" ]; then
    echo "  – 6. пропуск: установщика нет на машине ($INSTALLER)"
else
    WANT=$(sed -n 's/^STAMP_DIR=\(.*\)$/\1/p' "$INSTALLER" | head -1)
    GOT=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import config; print(config.install_steps_dir())' "$ROOT/scripts/lib")
    if [ -n "$WANT" ] && [ "$WANT" = "$GOT" ]; then
        ok "6. каталог штампов совпадает с установщиком: $GOT"
    else
        bad "6. каталог штампов «$GOT», у установщика «$WANT»"
    fi
fi

# ── 7. журнал, сжатый ротацией, на месте ────────────────────────────────────
# Месячный демон пишет журнал раз в месяц, остальное время от него лежит только
# <имя>.gz: имя верное, писали под ним — это не претензия. Подмена имени (случай 2)
# сжатой копии не имеет и по-прежнему краснит.
rm -rf "$T/logs-gz"; mkdir -p "$T/logs-gz"
while IFS= read -r name; do : > "$T/logs-gz/$name.gz"; done < "$T/names"
LOG_DIR="$T/logs-gz" HARNESS_INSTALL_STEPS_DIR="$T/steps-old" \
    python3 "$T/live/scripts/check-registry.py" > "$T/gz.out" 2>&1
N_GZ=$(count_missing "$T/gz.out")
if [ ! -s "$T/names" ]; then
    bad "7. условие не создано: список журналов реестра пуст"
elif [ "$N_GZ" = "0" ]; then
    ok "7. журналы с сжатой копией <имя>.gz не претензия"
else
    bad "7. журналов из реестра нет: ${N_GZ:-?} при сжатых копиях всех (ждём 0)"
fi

# ── 8. задание с «если_задан» при пустом ключе журнала не пишет ─────────────
printf 'PRODUCT_HEALTH_URL=""\n' > "$T/conf-off"
printf 'PRODUCT_HEALTH_URL="http://127.0.0.1:1/health"\n' > "$T/conf-on"
HARNESS_CONF="$T/conf-off" LOG_DIR="$T/logs-empty" HARNESS_INSTALL_STEPS_DIR="$T/steps-old" \
    python3 "$T/live/scripts/check-registry.py" > "$T/gate-off.out" 2>&1
HARNESS_CONF="$T/conf-on" LOG_DIR="$T/logs-empty" HARNESS_INSTALL_STEPS_DIR="$T/steps-old" \
    python3 "$T/live/scripts/check-registry.py" > "$T/gate-on.out" 2>&1
if ! claimed "product-health.log" "$T/gate-on.out"; then
    bad "8. условие не создано: при заданном PRODUCT_HEALTH_URL журнал product-health.log не назван"
elif claimed "product-health.log" "$T/gate-off.out"; then
    bad "8. PRODUCT_HEALTH_URL пуст, задание не ставится, а журнал product-health.log назван претензией"
else
    ok "8. пустой PRODUCT_HEALTH_URL: журнала задания нет — не претензия; заданный — претензия"
fi

# ── 9. задание погашено режимом ─────────────────────────────────────────────
printf 'HARNESS_MODE="хакатон"\n' > "$T/conf-mode"
HARNESS_CONF="$T/conf-mode" LOG_DIR="$T/logs-empty" HARNESS_INSTALL_STEPS_DIR="$T/steps-old" \
    python3 "$T/live/scripts/check-registry.py" > "$T/mode.out" 2>&1
if ! claimed "nightly-mutations.log" "$T/empty.out"; then
    bad "9. условие не создано: без режима журнал nightly-mutations.log не назван"
elif claimed "nightly-mutations.log" "$T/mode.out"; then
    bad "9. режим не пускает nightly-mutations, а его журнал назван претензией"
elif ! claimed "$FAST" "$T/mode.out"; then
    bad "9. режим погасил и журнал идущего задания $FAST"
else
    ok "9. журнал погашенного режимом задания не претензия, идущего — претензия"
fi

# ── 10. месячный журнал между запусками ─────────────────────────────────────
MONTHLY=$(python3 - "$T/live" <<'PY'
import datetime, importlib.util, sys
spec = importlib.util.spec_from_file_location("registry", sys.argv[1] + "/scripts/check-registry.py")
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)
jobs = [{"имя": "monthly", "журнал": "monthly.log", "расписание": "0 9 1 * *"}]
for day in (28, 5):
    now = datetime.datetime(2026, 11, day, 12).timestamp()
    print(day, sorted(registry.ждут_первого_запуска(jobs, {"monthly.log"}, now - 90 * 86400, now)), end=";")
PY
)
if [ "$MONTHLY" = "28 ['monthly.log'];5 [];" ]; then
    ok "10. месячный журнал: вдали от запуска не претензия, после запуска — претензия"
else
    bad "10. месячный журнал: вышло «$MONTHLY»"
fi

if [ "$FAIL" -ne 0 ]; then
    echo "КРАСНАЯ: сверка журналов из реестра"
    exit 1
fi
echo "ЗЕЛЁНАЯ: сверка журналов из реестра"
exit 0
