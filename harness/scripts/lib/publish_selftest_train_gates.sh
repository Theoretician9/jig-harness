#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/publish.sh — самотест поезда: ворота по разнице с прошлым выпуском и суд среза.
# Счёт, дворы и порядок — в publish_selftest.sh.

selftest_train_yard() {
    # ── ПОЕЗД ВЫПУСКОВ: ворота судят разницу с прошлым выпуском, согласие и публикация — срез ──
    # Двор поезда — git-проект с двумя проверками: «правленая» (её файл в диапазоне) и «старая
    # красная» (красная, файл вне диапазона). Выбор считает НАСТОЯЩИЙ select-checks.py по
    # подставному gates.sh; ядро — подставной скрипт, код берёт из файла двора.
    proba_poezd_dvor() { # $1=двор → проект: прошлый выпуск, правка a.sh, документ, правка old-red.sh
        local d="$1" p="$1/проект"
        mkdir -p "$p/scripts" "$p/harness/config" "$p/docs" "$d/лог"
        # Пути двора — абсолютные: ворота идут во временном дереве проекта, а не в нём самом.
        { printf 'D="%s"\n' "$d"; cat <<'SH'
    echo "gates $*" >> "$D/звали"
    ONLY="${2:-}"; GREEN=0; RED=0
    cd "$(dirname "$0")/.." || exit 2
    проверка() {
        local n="$1"; shift
        case "|$ONLY|" in *"|$n|"*) ;; *) return ;; esac
        if "$@" > /dev/null 2>&1; then GREEN=$((GREEN + 1)); else RED=$((RED + 1)); printf '  ПЛОХО · %s (код 1)\n' "$n"; fi
    }
    проверка "правленая" bash scripts/a.sh
    проверка "старая красная" bash scripts/old-red.sh
    echo "=== итог: зелёных $GREEN, красных $RED ==="
    # Просроченный срок gates-quarantine.py судит как беду карантина: строки «карантин ·» нет, код 1.
    if [ -e "$D/карантин-просрочен" ] && [ "$RED" != 0 ]; then
        echo "  ПЛОХО · карантин: старая красная — срок карточки hr.proba истёк 2000-01-01"; exit 1
    fi
    if [ -e "$D/карантин" ] && [ "$RED" != 0 ]; then
        echo "  карантин · старая красная — красный, карточка hr.proba, до 2099-01-01"; exit 0
    fi
    # Беда карантина: красная названа под карточкой, а судья всё равно вернул ненулевой код.
    if [ -e "$D/карантин-беда" ] && [ "$RED" != 0 ]; then
        echo "  карантин · старая красная — красный, карточка hr.proba, до 2099-01-01"; exit 1
    fi
    [ "$RED" = 0 ]
SH
        } > "$p/scripts/gates.sh"
        # «Медленное» висит, пока проба не снимет знак (страховка — 600 с), а не секунды сна:
        # обычный ход под нагрузкой пула не должен упираться в потолок, а медленный — обязан.
        printf 'n=0; while [ -e "%s/медленно" ] && [ $n -lt 3000 ]; do sleep 0.2; n=$((n + 1)); done\n[ -f "%s/по-паспорту" ] && { bash "%s/по-паспорту" || exit 1; }\nexit 0\n' \
            "$d" "$d" "$d" > "$p/scripts/a.sh"
        printf 'exit 1\n' > "$p/scripts/old-red.sh"
        printf 'echo "ядро $*" >> "%s/звали"\n' "$d" > "$p/scripts/core.sh"
        printf '[ -f "%s/очередь-путь" ] && { flock -n "$(cat "%s/очередь-путь")" true; echo "очередь во время ворот: $?" >> "%s/звали"; }\n' \
            "$d" "$d" "$d" >> "$p/scripts/core.sh"
        printf '[ -f "%s/поезд-путь" ] && { flock -n "$(cat "%s/поезд-путь")" true; echo "поезд во время ворот: $?" >> "%s/звали"; }\n' \
            "$d" "$d" "$d" >> "$p/scripts/core.sh"
        printf '[ -f "%s/во-время-ядра" ] && bash "%s/во-время-ядра"\nn=0; while [ -e "%s/ядро-медленно" ] && [ $n -lt 3000 ]; do sleep 0.2; n=$((n + 1)); done\n' \
            "$d" "$d" "$d" >> "$p/scripts/core.sh"
        printf '[ -f "%s/по-паспорту" ] && { bash "%s/по-паспорту" || exit 1; }\n' "$d" "$d" >> "$p/scripts/core.sh"
        printf 'exit "$(cat "%s/ядро-код" 2>/dev/null || echo 0)"\n' "$d" >> "$p/scripts/core.sh"
        # Потолки 30 с — в десятки раз дольше обычного хода стенда (доли секунды; ядро «по паспорту»
        # грузит модули питона): прежние 3 с под нагрузкой пула ворот обычный ход «не доводили».
        printf 'ядро:\n  - имя: секреты по диапазону\n    команда: "bash scripts/core.sh {прошлый}..{срез}"\nядро_потолок_мин: 0.5\nвыбор: { потолок_мин: 0.5 }\n' \
            > "$p/harness/config/release-train.yaml"
        printf 'механизмы: []\n' > "$p/harness/config/mechanisms.yaml"
        ln -s "$SCRIPTS_REAL/select-checks.py" "$p/scripts/select-checks.py"
        # Подставной сборщик карточек: пишет, изолирован ли питон и куда легли карточки.
        printf 'import sys\nwith open("%s/звали", "a", encoding="utf-8") as f:\n    f.write(f"карточки isolated={sys.flags.isolated} {chr(32).join(sys.argv[1:])}\\n")\n' \
            "$d" > "$p/scripts/self-prompt.py"
        git -C "$p" init -q -b master
        git -C "$p" add -A && git -C "$p" -c user.name=t -c user.email=t@t commit -qm "прошлый выпуск"
        printf '# правка\n' >> "$p/scripts/a.sh"
        git -C "$p" -c user.name=t -c user.email=t@t commit -qam "правка a.sh"
        printf 'документ\n' > "$p/docs/readme.md"
        git -C "$p" add -A && git -C "$p" -c user.name=t -c user.email=t@t commit -qm "документ"
        printf '# правка\n' >> "$p/scripts/old-red.sh"
        git -C "$p" -c user.name=t -c user.email=t@t commit -qam "правка old-red.sh"
    }
    proba_poezd_vorota() { # $1=двор $2=прошлый $3=срез → вывод замка 1, rc и состояние поезда
        rm -f "$1/звали"
        ( PROJECT_DIR="$1/проект"; TRAIN_PREV_PROJECT="$2"; TRAIN_SLICE_PROJECT="$3"
          train_gates "$1/лог" 2>&1; echo "rc=$? состояние=${TRAIN_STATE:-} ворота=${TRAIN_GATES:-} ядро=${TRAIN_CORE:-} красных=${TRAIN_RED:-} карантин=${TRAIN_QUARANTINED:-}: ${TRAIN_QUARANTINED_NAMES:-}" )
    }
}

selftest_train_choice() {
    PD="$T/поезд"
    proba_poezd_dvor "$PD"
    S0=$(git -C "$PD/проект" rev-parse HEAD~3); S1=$(git -C "$PD/проект" rev-parse HEAD~2)
    S2=$(git -C "$PD/проект" rev-parse HEAD~1); S3=$(git -C "$PD/проект" rev-parse HEAD)
    OUT=$(proba_poezd_vorota "$PD" "$S0" "$S2")
    if grep -q 'rc=0 состояние= ворота=зелёные' <<< "$OUT" \
       && grep -q "замок 1 · ворота поезда: диапазон ${S0:0:8}..${S2:0:8}, выбрано 1, красных 0, ядро зелёное, секунд [0-9]" <<< "$OUT" \
       && grep -qx 'gates --только правленая --всё' "$PD/звали" && grep -qx "ядро $S0..$S2" "$PD/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — красное вне диапазона не останавливает, выбор по диапазону и ядро"
    else echo "  ПЛОХО поезд: красное вне диапазона: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ') | $(tr '\n' ' ' < "$PD/звали" 2>/dev/null)"; ok=0; fi
    if grep -qx "карточки isolated=1 .* $PD/проект/.claude/worktrees/release-train-.*/.claude/agents" "$PD/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — карточки агентов пересобраны в дереве среза, сборщик позван с python3 -I"
    else echo "  ПЛОХО поезд: карточки в дереве среза: $(grep '^карточки' "$PD/звали" 2>/dev/null | tr '\n' ' ')"; ok=0; fi
    echo 1 > "$PD/ядро-код"
    OUT=$(proba_poezd_vorota "$PD" "$S0" "$S2")
    rm -f "$PD/ядро-код"
    if grep -q 'rc=1 состояние=красное ядро' <<< "$OUT" && grep -q 'ОТКАЗ: красное ядро — «секреты по диапазону»' <<< "$OUT" \
       && ! grep -q '^gates' "$PD/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — красное ядро останавливает, выбор не гоняется"
    else echo "  ПЛОХО поезд: красное ядро: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    touch "$PD/медленно"
    OUT=$(proba_poezd_vorota "$PD" "$S0" "$S2")
    rm -f "$PD/медленно"
    if grep -q 'rc=1 состояние=не дошли' <<< "$OUT" && grep -q 'ворота поезда не дошли' <<< "$OUT" \
       && ! grep -q 'красные в выборе' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — выбор дольше потолка: «не дошли», а не «красные» и не «зелёные»"
    else echo "  ПЛОХО поезд: выбор дольше потолка: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    OUT=$(proba_poezd_vorota "$PD" "$S2" "$S3")
    if grep -q 'rc=1 состояние=красный выбор' <<< "$OUT" && grep -q 'красные в выборе: старая красная' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — красное в диапазоне останавливает срез с именем проверки"
    else echo "  ПЛОХО поезд: красное в диапазоне: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    # Красная под годной карточкой карантина срез не держит, но и не прячется: имя — в замке 1,
    # в записи хода и в просьбе кнопки. Новая и просроченная красные по-прежнему стоят.
    touch "$PD/карантин"
    OUT=$(proba_poezd_vorota "$PD" "$S2" "$S3")
    rm -f "$PD/карантин"
    if grep -q 'rc=0 состояние= ворота=зелёные' <<< "$OUT" \
       && grep -q 'красных 0, в карантине 1: старая красная, ядро' <<< "$OUT" \
       && grep -q 'красных=0 карантин=1: старая красная$' <<< "$OUT" \
       && ! grep -q 'ОТКАЗ' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — красная в карантине срез не держит, но названа: замок 1 и поля хода"
    else echo "  ПЛОХО поезд: красная в карантине: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    # Код ворот ≠ 0 при всех красных под карантином — беда самого карантина, а не «чисто»: ход отказывает.
    touch "$PD/карантин-беда"
    OUT=$(proba_poezd_vorota "$PD" "$S2" "$S3")
    rm -f "$PD/карантин-беда"
    if grep -q 'rc=1 состояние=красный выбор' <<< "$OUT" \
       && grep -q 'красные в выборе: код ворот без имён' <<< "$OUT" \
       && grep -q 'красных=0 карантин=1: старая красная$' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — все красные в карантине, но код ворот ненулевой: ход отказывает"
    else echo "  ПЛОХО поезд: беда карантина: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    touch "$PD/карантин-просрочен"
    OUT=$(proba_poezd_vorota "$PD" "$S2" "$S3")
    rm -f "$PD/карантин-просрочен"
    if grep -q 'rc=1 состояние=красный выбор' <<< "$OUT" \
       && grep -q 'красные в выборе: старая красная — срез не едет' <<< "$OUT" \
       && grep -q 'красных=1 карантин=0:' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — красная с просроченным карантином останавливает срез"
    else echo "  ПЛОХО поезд: просроченный карантин: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    # Имена карантина — в просьбе кнопки.
    ASKTXT=$(python3 -I - "$SCRIPTS_REAL" 2>&1 <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import deploy_guard
print(deploy_guard._почему("публикацию проверенного", ["старая красная", "ещё одна"]))
print(deploy_guard._почему("публикацию проверенного", []))
PY
)
    if [ "$(printf '%s\n' "$ASKTXT" | sed -n 1p)" = "скрипт просит: публикацию проверенного; в карантине 2: старая красная, ещё одна" ] \
       && [ "$(printf '%s\n' "$ASKTXT" | sed -n 2p)" = "скрипт просит: публикацию проверенного" ] \
       && [ "$( TRAIN_SLICE_PACKAGE=abc TRAIN_QUARANTINED=2 TRAIN_QUARANTINED_NAMES="старая красная, ещё одна"
                train_guard_args; printf '%s|' "${TRAIN_GUARD_ARGS[@]}" )" = "--срез|abc|--в-карантине|старая красная, ещё одна|" ] \
       && [ "$( TRAIN_SLICE_PACKAGE=abc TRAIN_QUARANTINED=0 train_guard_args; printf '%s|' "${TRAIN_GUARD_ARGS[@]}" )" = "--срез|abc|" ]; then
        echo "  ок    поезд — просьба кнопки называет карантинные красные («в карантине K: имена»)"
    else echo "  ПЛОХО просьба кнопки не называет карантин: $(printf '%s' "$ASKTXT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    OUT=$(proba_poezd_vorota "$PD" "$S1" "$S2")
    if grep -q 'rc=0' <<< "$OUT" && grep -q 'выбрано 0, красных 0' <<< "$OUT" \
       && ! grep -q '^gates' "$PD/звали"; then
        echo "  ок    поезд — диапазон без задетых проверок: «выбрано 0», ворота не гоняются"
    else echo "  ПЛОХО поезд: пустой выбор: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    touch "$PD/ядро-медленно"
    OUT=$(proba_poezd_vorota "$PD" "$S0" "$S2")
    rm -f "$PD/ядро-медленно"
    if grep -q 'rc=1 состояние=не дошли ворота=не дошли ядро=не дошло: секреты по диапазону' <<< "$OUT" \
       && ! grep -q '^gates' "$PD/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — ядро дольше потолка: «не дошли», выбор не гоняется"
    else echo "  ПЛОХО поезд: ядро дольше потолка: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
}

selftest_train_slice() {
    # Ворота судят СРЕЗ: очередь сливает в живое дерево проекта, пока они идут, и вердикт среза
    # от этого не меняется ни в красный (поломка после среза), ни в зелёный (починка после среза).
    PK="$T/поезд-срез"
    proba_poezd_dvor "$PK"
    K0=$(git -C "$PK/проект" rev-parse HEAD~3); K2=$(git -C "$PK/проект" rev-parse HEAD~1); K3=$(git -C "$PK/проект" rev-parse HEAD)
    proba_vlit() { # $1=файл скрипта $2=код выхода → во время ядра очередь вливает его в живое дерево проекта
        printf 'printf "exit %s\\n" > "%s/проект/scripts/%s"\ngit -C "%s/проект" -c user.name=q -c user.email=q@q commit -qam "очередь: %s"\n' \
            "$2" "$PK" "$1" "$PK" "$1" > "$PK/во-время-ядра"
    }
    proba_vlit a.sh 1
    OUT=$(proba_poezd_vorota "$PK" "$K0" "$K2")
    VLITO=$(git -C "$PK/проект" log -1 --format=%s)
    if grep -q 'rc=0 состояние= ворота=зелёные' <<< "$OUT" && [ "$VLITO" = "очередь: a.sh" ] \
       && grep -qx 'gates --только правленая --всё' "$PK/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — поломка, влитая в проект во время ворот, не красит срез"
    else echo "  ПЛОХО поезд: поломка после среза судилась: «$VLITO» $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    proba_vlit old-red.sh 0
    OUT=$(proba_poezd_vorota "$PK" "$K2" "$K3")
    rm -f "$PK/во-время-ядра"
    DEREVYA=$(git -C "$PK/проект" worktree list --porcelain | grep -c '^worktree ')
    if grep -q 'rc=1 состояние=красный выбор' <<< "$OUT" && grep -q 'красные в выборе: старая красная' <<< "$OUT" \
       && [ "$(git -C "$PK/проект" log -1 --format=%s)" = "очередь: old-red.sh" ] && [ "$DEREVYA" = 1 ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — починка, влитая после среза, не делает срез зелёным; дерево среза убрано"
    else echo "  ПЛОХО поезд: починка после среза судилась (деревьев $DEREVYA): $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi

    # Проверка, читающая проект и пакет по паспорту, судит срез: поломка, влитая очередью в живые
    # проект и пакет во время ядра, не красит ни ядро, ни выбор. Места спрашиваются у НАСТОЯЩИХ
    # загрузчиков (konf_zagruzit, конфиг(), katalog_paketa()) и у искателей пакета проверок ворот:
    # паспорт стенда называет живое, и только окружение поезда, старшее файла, ведёт их на срез.
    PP="$T/поезд-паспорт"
    proba_poezd_dvor "$PP"
    P0=$(git -C "$PP/проект" rev-parse HEAD~3); P2=$(git -C "$PP/проект" rev-parse HEAD~1)
    mkdir -p "$PP/пакет" "$PP/вид-пакета"
    touch "$PP/пакет/USTANOVIT.sh" "$PP/вид-пакета/USTANOVIT.sh"
    printf 'PROJECT_DIR="%s/проект"\n' "$PP" > "$PP/install.conf"
    printf 'STARTER_DIR="%s/пакет"\n' "$PP" > "$PP/harness.conf"
    cat > "$PP/по-паспорту" <<SH
export HARNESS_INSTALL_CONF="$PP/install.conf" HARNESS_CONF="$PP/harness.conf"
source "$SCRIPTS_REAL/lib/config.sh" && konf_zagruzit || { echo "по паспорту: konf_zagruzit упал"; exit 1; }
sudili=\$(python3 -I - "$SCRIPTS_REAL" <<'PY'
import importlib.util, sys
from pathlib import Path
scripts = Path(sys.argv[1])
sys.path.insert(0, str(scripts / "lib"))
import config
def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), scripts / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
print(config.конфиг()["PROJECT_DIR"])
print(config.katalog_paketa())
print(load("compare-with-package").найти_пакет()[0])
print(load("check-stack-registry").installer_candidates()[0])
print(Path(load("check-cyrillic-in-names").файлы_пакета()[0]).parent)
PY
) || { echo "по паспорту: загрузчик упал"; exit 1; }
n=0
while IFS= read -r where; do
    n=\$((n + 1))
    [ ! -e "\$where/сломано" ] || { echo "по паспорту: живое \$where"; exit 1; }
done < <(printf '%s\n' "\$PROJECT_DIR" "\$sudili")
[ "\$n" = 6 ] || { echo "по паспорту: спрошено мест \$n из 6"; exit 1; }
SH
    printf 'touch "%s/проект/сломано" "%s/пакет/сломано"\ngit -C "%s/проект" add сломано\ngit -C "%s/проект" -c user.name=q -c user.email=q@q commit -qm "очередь: сломано"\n' \
        "$PP" "$PP" "$PP" "$PP" > "$PP/во-время-ядра"
    OUT=$(PACKAGE_VIEW="$PP/вид-пакета" proba_poezd_vorota "$PP" "$P0" "$P2")
    if grep -q 'rc=0 состояние= ворота=зелёные' <<< "$OUT" && [ -e "$PP/пакет/сломано" ] \
       && [ "$(git -C "$PP/проект" log -1 --format=%s)" = "очередь: сломано" ] && grep -qx 'gates --только правленая --всё' "$PP/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — проверка по паспорту и по каталогу пакета судит срез: поломка, влитая в живые проект и пакет во время ворот, не красит срез"
    else echo "  ПЛОХО поезд: проверка по паспорту судила живое: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ') | $(tr '\n' ' ' < "$PP/звали" 2>/dev/null)"; ok=0; fi
}
