#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/mutation-probe.sh — самотест, первая половина: суд одной мутации, копия с соседями, ранний стоп.
# Случаи делят стенд STAND, счёт SELF_BAD и помощник `expect`; порядок — в selftest_all.

# ── Самотест самой пробы ────────────────────────────────────────────────────
# Инструмент, проверяющий чужие проверки, обязан проверяться сам, и не собой же
# на боевых данных: «покраснели 18, дыр 0» доказывает механизмы, а не пробу.
# Стенд — два игрушечных «механизма»: у одного самотест зрячий, у другого
# слепой. Проба обязана похвалить первого и назвать дырой второго.
selftest_all() { # код выхода прибора: 0 — зелёный
    selftest_sight
    selftest_neighbour_stand
    # Случаи с соседями идут из каталога стенда: первый входит в него, случай свежести возвращается.
    selftest_neighbours
    selftest_refusals
    selftest_freshness
    selftest_bail
    selftest_keys_and_cleanup
    selftest_filter
    selftest_roots
    selftest_nested_runs

    if [ "$SELF_BAD" = 0 ]; then
        echo "SELFTEST: зелёный (31 случай, первым — больной «самотест слеп», последним — вложенный прогон при глубине ≥2 отказывает)"
        exit 0
    fi
    echo "SELFTEST: КРАСНЫЙ"; exit 1
}

selftest_sight() {
    # Стенды самотеста дёшевы: их запуски проб дверь среза не берут.
    export HARNESS_IN_CHECKS_SLICE=1
    STAND=$(mktemp -d)
    seeing="$STAND/зрячий.sh"
    cat > "$seeing" <<'МЕХ'
#!/usr/bin/env bash
PRIZNAK=1
[ "${1:-}" = "--selftest" ] || exit 0
[ "$PRIZNAK" = 1 ] && { echo "SELFTEST: зелёный"; exit 0; }
echo "SELFTEST: КРАСНЫЙ"; exit 1
МЕХ
    blind="$STAND/слепой.sh"
    cat > "$blind" <<'МЕХ'
#!/usr/bin/env bash
PRIZNAK=1
[ "${1:-}" = "--selftest" ] || exit 0
echo "SELFTEST: зелёный"; exit 0
МЕХ
    broken="$STAND/сломанный.sh"
    cat > "$broken" <<'МЕХ'
#!/usr/bin/env bash
PRIZNAK=1
exit 1
МЕХ
    expect() { # $1=имя случая $2=ждём OK $3=ждём BAD $4..=аргументы пробы
        local name="$1" want_ok="$2" want_bad="$3"; shift 3
        OK=0; BAD=0
        проба "$@" >/dev/null 2>&1
        if [ "$OK" = "$want_ok" ] && [ "$BAD" = "$want_bad" ]; then
            printf '  ок    %s\n' "$name"
        else
            printf '  ПЛОХО %s: ждали ок=%s дыр=%s, вышло ок=%s дыр=%s\n' \
                "$name" "$want_ok" "$want_bad" "$OK" "$BAD"
            SELF_BAD=1
        fi
    }
    SELF_BAD=0
    # БОЛЬНОЙ СЛУЧАЙ, ради которого проба и существует: самотест не замечает
    # порчу и остаётся зелёным. Это дыра, и назвать её обязана проба.
    expect "БОЛЬНОЙ СЛУЧАЙ: слепой самотест назван дырой" 0 1 \
        "$blind" "s/^PRIZNAK=1/ПРИЗНАК=0/" "bash $blind --selftest" "-" "слепой"
    expect "зрячий самотест засчитан пойманной мутацией" 1 0 \
        "$seeing" "s/^PRIZNAK=1/ПРИЗНАК=0/" "bash $seeing --selftest" "-" "зрячий"
    expect "чистая копия уже красная — доказывать нечем" 0 1 \
        "$broken" "s/^PRIZNAK=1/ПРИЗНАК=0/" "bash $broken --selftest" "-" "красная копия"
    expect "мутация не изменила файл — это промах данных, а не успех" 0 1 \
        "$seeing" "s/^НЕТ-ТАКОЙ-СТРОКИ/x/" "bash $seeing --selftest" "-" "мимо"
    expect "мутацию некуда подставить — отказ, а не тишина" 0 1 \
        "$seeing" "s/^PRIZNAK=1/ПРИЗНАК=0/" "bash чужой-файл.sh --selftest" "-" "без подстановки"
}

selftest_neighbour_stand() {
    # БОЛЬНОЙ СЛУЧАЙ 12.09.2026: механизм читает СОСЕДА по своему пути. Пока
    # копия была одинокой, такой механизм краснел на чистой копии, и проба
    # молча теряла его — ровно так выпали пять боевых проверок из восемнадцати.
    mkdir -p "$STAND/scripts/lib"
    printf 'OBSHEE=1\n' > "$STAND/scripts/lib/общий.sh"
    cat > "$STAND/scripts/зависимый.sh" <<'МЕХ'
#!/usr/bin/env bash
# Путь соседа можно подменить ключом среды — так стенд повторяет боевой случай,
# где мутация ставится в ОБЩУЮ библиотеку, а зовётся дверь, которая её читает.
source "${OBSHEE_FILE:-$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/общий.sh}"
PRIZNAK=1
[ "${1:-}" = "--selftest" ] || exit 0
[ "$PRIZNAK" = 1 ] && [ "$OBSHEE" = 1 ] && { echo "SELFTEST: зелёный"; exit 0; }
echo "SELFTEST: КРАСНЫЙ"; exit 1
МЕХ
    # БОЛЬНОЙ СЛУЧАЙ 17.10.2026 (находка помощника, ревью F-gen-07): мутация
    # питоновского модуля, который ИМПОРТИРУЮТ, той же БАЙТОВОЙ длины. Питон
    # сличает исходник с `.pyc` по mtime-в-СЕКУНДАХ и РАЗМЕРУ: чистый прогон
    # пишет свежий кэш, обмен двух слов ни того, ни другого не меняет — и
    # испорченный исходник не читается вовсе. Без починки прибор отвечает
    # «самотест ЗЕЛЁН на испорченном коде».
    mkdir -p "$STAND/scripts/lib"
    printf 'ZNACHENIE = "ab"\n' > "$STAND/scripts/lib/obshee.py"
    cat > "$STAND/scripts/proba_biblioteki.py" <<'МЕХ'
#!/usr/bin/env python3
"""Проба библиотеки-соседа: берёт её ИМПОРТОМ по своему пути."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / "lib"))
import obshee                                            # noqa: E402

sys.exit(0 if obshee.ZNACHENIE == "ab" else 1)
МЕХ

    # Файлы этого стенда создаются ЗАРАНЕЕ: копия корня делается ОДИН раз на
    # прогон, и файл, появившийся после первого случая, в копию не попадёт —
    # проба тогда ответит «чистая копия уже красная» вместо своего случая.
    mkdir -p "$STAND/scripts"
    printf 'PRIZNAK=1\n' > "$STAND/scripts/сосед.sh"
    cat > "$STAND/scripts/проба_соседа.sh" <<'МЕХ'
#!/usr/bin/env bash
# Двери подмены нет НАРОЧНО: механизм берётся по пути самой пробы.
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/сосед.sh"
[ "${PRIZNAK:-}" = 1 ] && { echo "зелёный"; exit 0; }
echo "КРАСНЫЙ"; exit 1
МЕХ
    cat > "$STAND/scripts/self_probe.sh" <<'МЕХ'
#!/usr/bin/env bash
# Проба судит свои же строки: механизм и проба — один файл.
PRIZNAK=1
[ "$PRIZNAK" = 1 ] && { echo "зелёный"; exit 0; }
echo "КРАСНЫЙ"; exit 1
МЕХ
}

selftest_neighbours() {
    # cd без подоболочки: в ( … ) флаг SELF_BAD остался бы у потомка, и
    # проваленная проба не покрасила бы самотест (тот же класс, что чинили
    # сегодня в pre-commit).
    PREZHNIJ="$PWD"
    cd "$STAND" || exit 1
    expect "механизм с соседом: копия несёт окружение" 1 0 \
        "scripts/зависимый.sh" "s/^PRIZNAK=1/ПРИЗНАК=0/" \
        "bash scripts/зависимый.sh --selftest" "-" "с соседом"

    # БОЛЬНОЙ СЛУЧАЙ 13.10.2026: мутация ставится в ОБЩУЮ библиотеку, и копия
    # дерева у всех случаев ОДНА. Без возврата испорченного соседа следующий
    # случай отвечает «чистая копия уже красная» — то есть мусор прибора
    # выглядит дефектом механизма. Порядок здесь ВАЖЕН: сперва портим общее,
    # потом проверяем, что сосед чист.
    expect "мутация ОБЩЕЙ библиотеки поймана дверью, которая её читает" 1 0 \
        "scripts/lib/общий.sh" "s/^OBSHEE=1/OBSHEE=0/" \
        "bash scripts/зависимый.sh --selftest" "OBSHEE_FILE" "общая библиотека"
    expect "после мутации общего сосед снова ЧИСТ (возврат испорченных)" 1 0 \
        "scripts/зависимый.sh" "s/^PRIZNAK=1/ПРИЗНАК=0/" \
        "bash scripts/зависимый.sh --selftest" "-" "сосед после общего"

    # БОЛЬНОЙ СЛУЧАЙ 17.10.2026: у ПРОБЫ двери подмены нет вовсе — она находит
    # механизм РЯДОМ С СОБОЙ по своему пути. Пока из копии звали только
    # механизм, такая проба судила БОЕВОЙ файл и оставалась зелёной на любой
    # мутации ([[probe-loads-the-live-mechanism]]): так молчали 43 пробы класса
    # D из 60. Третий ответ на вопрос «чем копия доедет до пробы» — позвать из
    # копии саму пробу; её путь приходит шестым доводом.
    expect "проба без двери позвана ИЗ КОПИИ — мутация соседа поймана" 1 0 \
        "scripts/сосед.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
        "bash scripts/проба_соседа.sh" "из-копии" "проба из копии" \
        "scripts/проба_соседа.sh"

    # Путь копии пробы, которая сама механизм, содержит путь пробы: вторая подмена
    # дописала бы корень копии ещё раз, и чистая копия краснела бы кодом 127.
    expect "проба, которая сама механизм, позвана из копии — мутация поймана" 1 0 \
        "scripts/self_probe.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
        "bash scripts/self_probe.sh" "из-копии" "проба сама механизм" \
        "scripts/self_probe.sh"

    expect "мутация импортируемого модуля ТОЙ ЖЕ длины поймана (старый .pyc убран)" 1 0 \
        "scripts/lib/obshee.py" 's/ZNACHENIE = "ab"/ZNACHENIE = "ba"/' \
        "python3 scripts/proba_biblioteki.py" "из-копии" "байткод в копии" \
        "scripts/proba_biblioteki.py"
}

selftest_refusals() {
    # Отказ судится СВОИМ СЛОВОМ: «из-копии» объявлено, а пути пробы в команде
    # нет — подставлять некуда, и промолчать об этом нельзя.
    OK=0; BAD=0
    # Вывод — в ФАЙЛ: в $( … ) счётчик дыр достаётся подоболочке и отказ
    # выглядит пропущенным (тот же класс, что чинили здесь у cd).
    проба "scripts/сосед.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
        "bash чужая-команда" "из-копии" "из-копии без пути" \
        "scripts/проба_соседа.sh" > "$STAND/отказ.txt" 2>&1
    REFUSAL=$(cat "$STAND/отказ.txt")
    if [ "$BAD" = 1 ] && printf '%s' "$REFUSAL" | grep -q "некуда подставить"; then
        printf '  ок    «из-копии» без пути пробы в команде — отказ своим словом\n'
    else
        printf '  ПЛОХО «из-копии» без пути пробы: дыр=%s, вывод %s\n' "$BAD" "$REFUSAL"
        SELF_BAD=1
    fi

    # БОЛЬНОЙ СЛУЧАЙ 14.11.2026: корень прибора снят посреди захода — копия
    # пуста, и случай не смеет называться «чистая копия уже красная» (это
    # обвинило бы пробу) и не смеет считаться дырой: он выпал, не прогнан.
    # Подоболочка — чтобы cd в убранный каталог не увёл сам самотест.
    mkdir -p "$STAND/снятый/scripts"
    printf 'PRIZNAK=1\n' > "$STAND/снятый/scripts/сосед.sh"
    (
        cd "$STAND/снятый" || exit 9
        rm -rf "$STAND/снятый"
        OK=0; BAD=0; DROPPED=0
        проба "scripts/сосед.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
            "bash scripts/проба_соседа.sh" "из-копии" "корень снят" \
            "scripts/проба_соседа.sh"
        echo "СЧЁТ ok=$OK bad=$BAD dropped=$DROPPED"
    ) > "$STAND/снятый.txt" 2>&1
    if grep -q "корень прибора исчез" "$STAND/снятый.txt" \
       && grep -q "СЧЁТ ok=0 bad=0 dropped=1" "$STAND/снятый.txt" \
       && ! grep -q "чистая копия уже красная" "$STAND/снятый.txt"; then
        printf '  ок    корень снят посреди захода — запись выпала своим словом, не «копия красная»\n'
    else
        printf '  ПЛОХО корень снят посреди захода: %s\n' "$(tr '\n' ' ' < "$STAND/снятый.txt")"
        SELF_BAD=1
    fi
    OK=0; BAD=0
    проба "scripts/нет-такого.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
        "bash scripts/проба_соседа.sh" "из-копии" "файла нет" \
        "scripts/проба_соседа.sh" > "$STAND/нет-исходника.txt" 2>&1
    if [ "$BAD" = 1 ] && grep -q "исходника нет (scripts/нет-такого.sh)" "$STAND/нет-исходника.txt" \
       && ! grep -q "чистая копия уже красная" "$STAND/нет-исходника.txt"; then
        printf '  ок    исходника нет — дыра своим словом, не «копия красная»\n'
    else
        printf '  ПЛОХО исходника нет: дыр=%s, вывод %s\n' "$BAD" "$(cat "$STAND/нет-исходника.txt")"
        SELF_BAD=1
    fi
}

selftest_freshness() {
    # БОЛЬНОЙ СЛУЧАЙ 05.11.2026: между ключами механизм-сосед правится в
    # оригинале (за ночь так правились настоящие), а копия корня осталась
    # снимком начала прогона — проба краснела на «чистой» копии. Второй ключ
    # обязан видеть правку, сделанную ПОСЛЕ первого.
    printf 'SVEZH=1\n' > scripts/свежий_сосед.sh
    printf 'PRIZNAK=1\n' > scripts/свежий_механизм.sh
    cat > scripts/проба_свежести.sh <<'МЕХ'
#!/usr/bin/env bash
d="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
source "$d/свежий_сосед.sh"; source "$d/свежий_механизм.sh"
[ "$PRIZNAK" = 1 ] && [ "$SVEZH" = "$1" ]
МЕХ
    expect "свежесть: первый ключ, сосед в исходном виде" 1 0 \
        "scripts/свежий_механизм.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
        "bash scripts/проба_свежести.sh 1" "из-копии" "свежесть 1" "scripts/проба_свежести.sh"
    printf 'SVEZH=2\n' > scripts/свежий_сосед.sh
    expect "копия освежается перед КАЖДЫМ ключом: правка соседа между ключами видна" 1 0 \
        "scripts/свежий_механизм.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
        "bash scripts/проба_свежести.sh 2" "из-копии" "свежесть 2" "scripts/проба_свежести.sh"
    cd "$PREZHNIJ" || exit 1
}

selftest_bail() {
    # Ранний стоп мутанта на первой строке «ПЛОХО» (спека шага 2, М1). Ключи
    # ставятся здесь: самотест судит механизм стопа, а не решение о его раскатке
    # в конфиге. Предел запуска 30 с: без стопа мутант спит 60 с, и случай
    # краснеет таймаутом за полминуты, а не держит самотест минутами.
    MUT_BAIL=1; MUT_BAIL_SKIP=""
    SAVED_RUN_TIMEOUT_S="$MUTATION_RUN_TIMEOUT_S"; MUTATION_RUN_TIMEOUT_S=30
    bail_mech() { # $1=файл $2=строка чистой копии до итога $3=сон мутанта, с $4=строка мутанта до «ПЛОХО»
        printf '#!/usr/bin/env bash\nPRIZNAK=1\n%s\n[ "$PRIZNAK" = 1 ] && exit 0\n%s\necho "  ПЛОХО порча замечена"\nsleep %s\nexit 1\n' \
            "$2" "${4:-:}" "$3" > "$1"
    }
    bail_run() { # $1=механизм; ставит OK, BAD, BAIL_S (секунды стены)
        local t0="${EPOCHREALTIME/./}"
        OK=0; BAD=0
        проба "$1" "s/^PRIZNAK=1/PRIZNAK=0/" "bash $1" "-" "стоп" >/dev/null 2>&1
        BAIL_S=$(( (${EPOCHREALTIME/./} - t0) / 1000000 ))
    }
    bail_verdict() { # $1=имя случая $2=условие (код 0 — ок) $3=что вышло
        if [ "$2" = 0 ]; then printf '  ок    %s\n' "$1"
        else printf '  ПЛОХО %s: %s\n' "$1" "$3"; SELF_BAD=1; fi
    }
    # (а) «ПЛОХО» первой строкой и сон 60 с — поймана за < 15 с. Ловит «фильтр ждёт конца».
    bail_mech "$STAND/стоп-сразу.sh" ":" 60
    bail_run "$STAND/стоп-сразу.sh"
    [ "$OK" = 1 ] && [ "$BAD" = 0 ] && [ "$BAIL_S" -lt 15 ]
    bail_verdict "(а) мутант сказал «ПЛОХО» и спит 60 с — поймана за < 15 с" $? \
        "ок=$OK дыр=$BAD за $BAIL_S с"
    # (б) Чистая копия сама печатает «ПЛОХО» и выходит кодом 0 — её «ПЛОХО» не вердикт,
    # стоп выключен, мутант идёт целиком. Пара без шума обязана остановиться: иначе
    # случай зелен и там, где стопа нет вовсе.
    bail_mech "$STAND/шумная.sh" 'echo "  ПЛОХО шум чистой копии"' 3
    bail_run "$STAND/шумная.sh"; NOISY="ок=$OK дыр=$BAD за $BAIL_S с"
    [ "$OK" = 1 ] && [ "$BAD" = 0 ] && [ "$BAIL_S" -ge 3 ]; NOISY_RC=$?
    bail_mech "$STAND/тихая.sh" ":" 3
    bail_run "$STAND/тихая.sh"
    [ "$NOISY_RC" = 0 ] && [ "$OK" = 1 ] && [ "$BAIL_S" -lt 3 ]
    bail_verdict "(б) чистая копия печатает «ПЛОХО» с кодом 0 — мутант целиком, пара без шума — стоп" $? \
        "шумная: $NOISY; тихая: ок=$OK дыр=$BAD за $BAIL_S с"
    # (в) Проба без «ПЛОХО», код 1 — поймана, как до стопа. Ловит фильтр, который
    # подменяет код пробы своим.
    printf '#!/usr/bin/env bash\nPRIZNAK=1\n[ "$PRIZNAK" = 1 ] && exit 0\necho "КРАСНЫЙ"\nexit 1\n' > "$STAND/без-слова.sh"
    bail_run "$STAND/без-слова.sh"
    [ "$OK" = 1 ] && [ "$BAD" = 0 ]
    bail_verdict "(в) проба без «ПЛОХО», код 1 — поймана, как раньше" $? "ок=$OK дыр=$BAD"
    # (г) Проба из MUT_BAIL_SKIP с «ПЛОХО» и сном — идёт целиком; та же проба вне
    # списка — стоп. Шаблон — путь, как в конфиге.
    bail_mech "$STAND/стенд-пропуск.sh" ":" 3
    bail_mech "$STAND/стенд-не-в-списке.sh" ":" 3
    MUT_BAIL_SKIP="/нет/такого.sh $STAND/стенд-пропуск*"
    # Путь с «/./» — как ключи таблицы «scripts/./test_x.py»: шаблон обязан его узнать.
    bail_run "$STAND/./стенд-пропуск.sh"; SKIPPED_RUN="ок=$OK дыр=$BAD за $BAIL_S с"
    [ "$OK" = 1 ] && [ "$BAD" = 0 ] && [ "$BAIL_S" -ge 3 ]; SKIPPED_RC=$?
    bail_run "$STAND/стенд-не-в-списке.sh"
    MUT_BAIL_SKIP=""
    [ "$SKIPPED_RC" = 0 ] && [ "$OK" = 1 ] && [ "$BAIL_S" -lt 3 ]
    bail_verdict "(г) проба из MUT_BAIL_SKIP идёт целиком, вне списка — стоп" $? \
        "в списке: $SKIPPED_RUN; вне списка: ок=$OK дыр=$BAD за $BAIL_S с"
    # (д) Мутант порождает долгий сон и говорит «ПЛОХО» — после стопа живых
    # процессов группы нет. Метка сна — своё число, по нему и ищем.
    MARK_S=$(( 3000 + RANDOM % 1000 ))
    bail_mech "$STAND/с-ребёнком.sh" ":" 60 "sleep $MARK_S &"
    bail_run "$STAND/с-ребёнком.sh"
    LEFT=$(pgrep -fx "sleep $MARK_S" | wc -l)
    pkill -fx "sleep $MARK_S" 2>/dev/null
    [ "$OK" = 1 ] && [ "$BAD" = 0 ] && [ "$LEFT" = 0 ]
    bail_verdict "(д) мутант порождает sleep и говорит «ПЛОХО» — после стопа группы нет" $? \
        "ок=$OK дыр=$BAD, живых sleep $MARK_S: $LEFT"
    # (е) Python-проба без явного flush: «ПЛОХО» лежит в буфере, пока не открыт
    # PYTHONUNBUFFERED. Ловит «забыт PYTHONUNBUFFERED».
    printf 'import sys\nimport time\nPRIZNAK = 1\nif PRIZNAK == 1:\n    sys.exit(0)\nprint("  ПЛОХО порча замечена")\ntime.sleep(60)\nsys.exit(1)\n' \
        > "$STAND/буфер.py"
    t0="${EPOCHREALTIME/./}"; OK=0; BAD=0
    проба "$STAND/буфер.py" "s/^PRIZNAK = 1/PRIZNAK = 0/" "python3 $STAND/буфер.py" "-" "буфер" >/dev/null 2>&1
    BAIL_S=$(( (${EPOCHREALTIME/./} - t0) / 1000000 ))
    [ "$OK" = 1 ] && [ "$BAD" = 0 ] && [ "$BAIL_S" -lt 15 ]
    bail_verdict "(е) Python без flush говорит «ПЛОХО» и спит — стоп за < 15 с" $? \
        "ок=$OK дыр=$BAD за $BAIL_S с"
    MUTATION_RUN_TIMEOUT_S="$SAVED_RUN_TIMEOUT_S"
}
