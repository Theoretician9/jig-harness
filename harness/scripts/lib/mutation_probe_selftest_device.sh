#!/usr/bin/env bash
# shellcheck shell=bash
# Часть scripts/mutation-probe.sh — самотест, вторая половина: прибор целиком — ключи, обрыв, отбор, корни, вложенность.
# Стенд, счёт и порядок — в первой половине (mutation_probe_selftest.sh).

selftest_keys_and_cleanup() {
    # БОЛЬНОЙ СЛУЧАЙ 17.10.2026: опечатка в ключе проваливалась в ПОЛНЫЙ прогон
    # таблицы — двадцать минут работы и мутации по боевым данным молча. Поймано
    # пробой ключа --сверить-тексты: семь её случаев отвечали кодом 124.
    if bash "$PROBE_SELF" --нет-такого-ключа >/dev/null 2>&1; then
        printf '  ПЛОХО неизвестный ключ не отказывает — он запустит полный прогон\n'
        SELF_BAD=1
    else
        printf '  ок    неизвестный ключ отказывает, а не гонит всю таблицу\n'
    fi

    # Каталог временных файлов — на зов, а не на прогон: пробы со стендом по 0,3 ГБ за ночь
    # набирали в общем каталоге 22 ГБ. Второй зов сам смотрит, убран ли каталог первого.
    cat > "$STAND/след-зова.sh" <<'МЕХ'
#!/usr/bin/env bash
PRIZNAK=1
previous=$(tail -n 1 "$1" 2>/dev/null)
[ -n "$previous" ] && [ -e "$previous" ] && echo остался >> "$1.остатки"
mktemp -d >> "$1"
[ "$PRIZNAK" = 1 ]
МЕХ
    OK=0; BAD=0
    проба "$STAND/след-зова.sh" "s/^PRIZNAK=1/PRIZNAK=0/" \
        "bash $STAND/след-зова.sh $STAND/каталоги" "-" "след зова" >/dev/null 2>&1
    CALLS=$(grep -c '/harness-run-[^/]*/[^/]*$' "$STAND/каталоги")
    LAST=$(tail -n 1 "$STAND/каталоги")
    if [ "$OK" = 1 ] && [ "$CALLS" = 2 ] && [ ! -e "$STAND/каталоги.остатки" ] && [ ! -e "$LAST" ]; then
        printf '  ок    каталог временных файлов убран сразу после зова пробы, имя узнаёт уборка /tmp\n'
    else
        printf '  ПЛОХО каталог зова: ок=%s, зовов в harness-run-* %s (ждали 2), первый остался: %s, второй: %s\n' \
            "$OK" "$CALLS" "$(cat "$STAND/каталоги.остатки" 2>/dev/null || echo нет)" "$(ls -d "$LAST" 2>/dev/null || echo убран)"
        SELF_BAD=1
    fi

    # Оборванный прибор (TERM посреди зова) не оставляет ни каталога, ни живой пробы: проба идёт
    # в своей сессии, сигнала прибора не видит и создала бы убранный каталог заново.
    mkdir -p "$STAND/обрыв"
    printf '#!/usr/bin/env bash\nPRIZNAK=1\necho $$ > "%s"\nsleep 60\n' "$STAND/обрыв.pid" > "$STAND/долгая.sh"
    printf 'инварианты:\n  - id: обрыв\n    файл: %s\n    доказательство: bash %s\n    мутация: "s/^PRIZNAK=1/PRIZNAK=0/"\n    мутация_случай: "обрыв"\n' \
        "$STAND/долгая.sh" "$STAND/долгая.sh" > "$STAND/обрыв.yaml"
    LOG_DIR="$STAND" TMPDIR="$STAND/обрыв" HARNESS_INVARIANTS="$STAND/обрыв.yaml" \
        HARNESS_PROBE_MUTATIONS="$STAND/нет.yaml" bash "$PROBE_SELF" > "$STAND/обрыв.txt" 2>&1 < /dev/null &
    CUT_PID=$!
    for _ in $(seq 150); do [ -s "$STAND/обрыв.pid" ] && break; sleep 0.2; done
    kill -TERM "$CUT_PID"; wait "$CUT_PID" 2>/dev/null
    LONG_PID=$(cat "$STAND/обрыв.pid" 2>/dev/null)
    ALIVE=нет; [ -n "$LONG_PID" ] && kill -0 "$LONG_PID" 2>/dev/null && ALIVE=да
    LEFT=$(find "$STAND/обрыв" -mindepth 1 | wc -l)
    if [ -n "$LONG_PID" ] && [ "$ALIVE" = нет ] && [ "$LEFT" = 0 ]; then
        printf '  ок    TERM посреди зова: проба снята, каталогов не осталось\n'
    else
        printf '  ПЛОХО TERM посреди зова: проба «%s» жива: %s, осталось путей: %s; вывод «%s»\n' \
            "$LONG_PID" "$ALIVE" "$LEFT" "$(tail -n 3 "$STAND/обрыв.txt" | tr '\n' ' ')"
        [ "$ALIVE" = да ] && kill "$LONG_PID" 2>/dev/null
        SELF_BAD=1
    fi
}

selftest_filter() {
    # Фильтр --механизм: пустой отбор — отказ (код 2), а не зелёный «0 из 0».
    # Таблица и журнал СТЕНДА: боевые самотест не читает и не пишет в них.
    printf 'инварианты: []\n' > "$STAND/пустая.yaml"
    OUT=$(LOG_DIR="$STAND" HARNESS_INVARIANTS="$STAND/пустая.yaml" HARNESS_PROBE_MUTATIONS="$STAND/нет.yaml" \
          bash "$PROBE_SELF" --механизм scripts/нет-такого-механизма.py 2>&1); RC=$?
    if [ "$RC" = 2 ] && printf '%s' "$OUT" | grep -q "записей для механизма нет"; then
        printf '  ок    --механизм без записей — код 2 и своё слово, не зелёный\n'
    else
        printf '  ПЛОХО пустой отбор по --механизм: код %s, вывод «%s»\n' "$RC" "$OUT"
        SELF_BAD=1
    fi
    # Отбор ОДНОЙ записи из двух: слепой механизм в таблице есть, но не выбран —
    # иначе фильтр гонял бы весь набор и дыра слепого красила бы чужой прогон.
    cat > "$STAND/таблица.yaml" <<ТАБ
инварианты:
  - id: отбор-зрячий
    файл: $seeing
    доказательство: bash $seeing --selftest
    мутация: "s/^PRIZNAK=1/ПРИЗНАК=0/"
    мутация_случай: "зрячий"
  - id: отбор-слепой
    файл: $blind
    доказательство: bash $blind --selftest
    мутация: "s/^PRIZNAK=1/ПРИЗНАК=0/"
    мутация_случай: "слепой"
ТАБ
    OUT=$(LOG_DIR="$STAND" HARNESS_INVARIANTS="$STAND/таблица.yaml" HARNESS_PROBE_MUTATIONS="$STAND/нет.yaml" \
          bash "$PROBE_SELF" --механизм "$seeing" 2>&1); RC=$?
    if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "покраснели как надо 1, дыр 0" \
       && ! printf '%s' "$OUT" | grep -q "отбор-слепой"; then
        printf '  ок    --механизм гоняет одну запись из двух\n'
    else
        printf '  ПЛОХО отбор одной записи: код %s, вывод «%s»\n' "$RC" "$OUT"
        SELF_BAD=1
    fi

    # БОЛЬНОЙ СЛУЧАЙ: механизм вне дерева (установщик пакета) назван в данных от пакета,
    # без абсолютного пути: в публичной сборке домашний каталог другой.
    mkdir -p "$STAND/пакет"; cp "$seeing" "$STAND/пакет/установщик.sh"
    printf 'пробы:\n  scripts/t.sh:\n    механизм: ${STARTER_DIR}/установщик.sh\n    доказательство: bash x\n    мутация: "s/^PRIZNAK=1/ПРИЗНАК=0/"\n    мутация_случай: "от пакета"\n' > "$STAND/от-пакета.yaml"
    OUT=$(MECH_STARTER="$STAND/пакет" HARNESS_INVARIANTS="$STAND/пустая.yaml" HARNESS_PROBE_MUTATIONS="$STAND/от-пакета.yaml" \
          bash "$PROBE_SELF" --сверить-тексты 2>&1); RC=$?
    if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "не встало: 0"; then
        printf '  ок    механизм от ${STARTER_DIR} найден в пакете\n'
    else
        printf '  ПЛОХО механизм от ${STARTER_DIR}: код %s, вывод «%s»\n' "$RC" "$OUT"
        SELF_BAD=1
    fi
    # Шаг задачи зовёт --механизм именем ИЗ ДАННЫХ (${STARTER_DIR}/…): отбор обязан
    # раскрыть его так же, как запись, иначе «записей для механизма нет» и дыра.
    printf 'пробы:\n  scripts/t.sh:\n    механизм: ${STARTER_DIR}/установщик.sh\n    доказательство: bash %s --selftest\n    мутация: "s/^PRIZNAK=1/ПРИЗНАК=0/"\n    мутация_случай: "от пакета"\n' \
        "$STAND/пакет/установщик.sh" > "$STAND/от-пакета-отбор.yaml"
    OUT=$(LOG_DIR="$STAND" MECH_STARTER="$STAND/пакет" HARNESS_INVARIANTS="$STAND/пустая.yaml" \
          HARNESS_PROBE_MUTATIONS="$STAND/от-пакета-отбор.yaml" \
          bash "$PROBE_SELF" --механизм '${STARTER_DIR}/установщик.sh' 2>&1); RC=$?
    if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "покраснели как надо 1, дыр 0"; then
        printf '  ок    --механизм ${STARTER_DIR}/… отбирает запись пакета\n'
    else
        printf '  ПЛОХО --механизм от ${STARTER_DIR}: код %s, вывод «%s»\n' "$RC" "$OUT"
        SELF_BAD=1
    fi
}

selftest_roots() {
    # БОЛЬНОЙ СЛУЧАЙ 27.10.2026: с --механизм в копию попадал один корень
    # механизма, а проверки читают СОСЕДНИЙ (scripts/ → harness/config,
    # harness/demons → scripts/lib). Чистая копия краснела, и каждая мутация
    # записи шла в «дыры»: tmp-sweep 49, heartbeat-watch 14, tg_send 7.
    # Стенд — своё дерево с двумя корнями и копией прибора: прибор судит дерево,
    # в котором лежит сам, и иначе судил бы боевое.
    ROOTS="$STAND/два-корня"
    mkdir -p "$ROOTS/scripts/lib" "$ROOTS/harness/config" "$ROOTS/harness/demons"
    cp "$PROBE_SELF" "$ROOTS/scripts/mutation-probe.sh"
    cp "$MUTATION_LIB/config.sh" "$MUTATION_LIB/mutation_records.py" "$MUTATION_LIB"/mutation_probe_*.sh "$ROOTS/scripts/lib/"
    printf 'ZNACH=1\n' > "$ROOTS/harness/config/читатель.conf"
    printf 'OBSHEE=1\n' > "$ROOTS/scripts/lib/общее.sh"
    cat > "$ROOTS/scripts/читатель.sh" <<'МЕХ'
#!/usr/bin/env bash
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../harness/config/читатель.conf"
PRIZNAK=1
[ "${1:-}" = "--selftest" ] || exit 0
[ "$PRIZNAK" = 1 ] && [ "${ZNACH:-}" = 1 ] && { echo "SELFTEST: зелёный"; exit 0; }
echo "SELFTEST: КРАСНЫЙ"; exit 1
МЕХ
    cat > "$ROOTS/scripts/слепой_читатель.sh" <<'МЕХ'
#!/usr/bin/env bash
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../harness/config/читатель.conf"
PRIZNAK=1
[ "${1:-}" = "--selftest" ] || exit 0
[ "${ZNACH:-}" = 1 ] && { echo "SELFTEST: зелёный"; exit 0; }
echo "SELFTEST: КРАСНЫЙ"; exit 1
МЕХ
    cat > "$ROOTS/harness/demons/демон.sh" <<'МЕХ'
#!/usr/bin/env bash
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/общее.sh"
PRIZNAK=1
[ "${1:-}" = "--selftest" ] || exit 0
[ "$PRIZNAK" = 1 ] && [ "${OBSHEE:-}" = 1 ] && { echo "SELFTEST: зелёный"; exit 0; }
echo "SELFTEST: КРАСНЫЙ"; exit 1
МЕХ
    cat > "$STAND/два-корня.yaml" <<'ТАБ'
инварианты:
  - id: корни-читатель
    файл: scripts/читатель.sh
    доказательство: bash scripts/читатель.sh --selftest
    мутация: "s/^PRIZNAK=1/PRIZNAK=0/"
    мутация_случай: "читает harness/config"
  - id: корни-демон
    файл: harness/demons/демон.sh
    доказательство: bash harness/demons/демон.sh --selftest
    мутация: "s/^PRIZNAK=1/PRIZNAK=0/"
    мутация_случай: "читает scripts/lib"
  - id: корни-слепой
    файл: scripts/слепой_читатель.sh
    доказательство: bash scripts/слепой_читатель.sh --selftest
    мутация: "s/^PRIZNAK=1/PRIZNAK=0/"
    мутация_случай: "настоящая дыра"
ТАБ
    roots_run() { # $@ — ключи прибора; вывод — в файл $STAND/корни-<n>.txt, код — в RC
        local out="$1"; shift
        # Кэш выключен: отбор сверяется с полным прогоном по словам вердиктов.
        MUT_CACHE_DAYS=0 LOG_DIR="$STAND" HARNESS_INVARIANTS="$STAND/два-корня.yaml" HARNESS_PROBE_MUTATIONS="$STAND/нет.yaml" \
            bash "$ROOTS/scripts/mutation-probe.sh" "$@" > "$out" 2>&1; RC=$?
    }
    # Вердикты записей без даты итога: их и сравниваем у полного и отборного.
    verdicts() { grep -hE '^  (ок|ПЛОХО) ' "$@" | sort; }
    for pair in "scripts/читатель.sh|читатель" "harness/demons/демон.sh|демон"; do
        mech="${pair%%|*}"; tag="${pair##*|}"
        roots_run "$STAND/корни-$tag.txt" --механизм "$mech"
        if [ "$RC" = 0 ] && grep -q "покраснели как надо 1, дыр 0" "$STAND/корни-$tag.txt" \
           && ! grep -q "чистая копия уже красная" "$STAND/корни-$tag.txt"; then
            printf '  ок    --механизм %s: чистая копия зелёная, мутация поймана (оба корня в копии)\n' "$mech"
        else
            printf '  ПЛОХО --механизм %s читает соседний корень: код %s, вывод «%s»\n' \
                "$mech" "$RC" "$(cat "$STAND/корни-$tag.txt")"
            SELF_BAD=1
        fi
    done
    # Обратный случай: починка корней не должна прятать НАСТОЯЩУЮ дыру — и дыра
    # судится своим словом, а не «чистая копия уже красная».
    roots_run "$STAND/корни-слепой.txt" --механизм scripts/слепой_читатель.sh
    if [ "$RC" = 1 ] && grep -q "покраснели как надо 0, дыр 1" "$STAND/корни-слепой.txt" \
       && grep -q "ЗЕЛЁН на испорченном коде" "$STAND/корни-слепой.txt" \
       && ! grep -q "чистая копия уже красная" "$STAND/корни-слепой.txt"; then
        printf '  ок    --механизм со слепым самотестом: настоящая дыра названа дырой\n'
    else
        printf '  ПЛОХО --механизм слепого: код %s, вывод «%s»\n' "$RC" "$(cat "$STAND/корни-слепой.txt")"
        SELF_BAD=1
    fi
    # Отбор обязан отвечать как полный прогон: те же вердикты по записям и те же
    # числа. Полный прогон — эталон, у него корни всех записей.
    roots_run "$STAND/корни-полный.txt"
    FULL_RC=$RC
    if [ "$FULL_RC" = 1 ] && grep -q "покраснели как надо 2, дыр 1" "$STAND/корни-полный.txt" \
       && [ "$(verdicts "$STAND/корни-полный.txt")" = \
            "$(verdicts "$STAND/корни-читатель.txt" "$STAND/корни-демон.txt" "$STAND/корни-слепой.txt")" ]; then
        printf '  ок    --механизм по трём записям = полный прогон (ок 2, дыр 1, вердикты те же)\n'
    else
        printf '  ПЛОХО --механизм расходится с полным прогоном: полный код %s\n  полный:\n%s\n  отбор:\n%s\n' \
            "$FULL_RC" "$(verdicts "$STAND/корни-полный.txt")" \
            "$(verdicts "$STAND/корни-читатель.txt" "$STAND/корни-демон.txt" "$STAND/корни-слепой.txt")"
        SELF_BAD=1
    fi
    # Лишний корень записи: проба сборки скилов читает главы из UNIFIED/, а
    # прибор копирует только корни механизма и пробы. Поле «корни:» записи
    # обязано довезти третий каталог — без него чистая копия красна.
    mkdir -p "$ROOTS/glavy"
    printf 'glava\n' > "$ROOTS/glavy/glava.md"
    cat > "$ROOTS/scripts/chitatel_glav.sh" <<'МЕХ'
#!/usr/bin/env bash
PRIZNAK=1
[ -f "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../glavy/glava.md" ] || { echo "глав нет"; exit 1; }
[ "$PRIZNAK" = 1 ]
МЕХ
    printf 'пробы:\n  scripts/chitatel_glav.sh:\n    механизм: scripts/chitatel_glav.sh\n    доказательство: bash scripts/chitatel_glav.sh\n    подмена: "-"\n    корни: [glavy]\n    мутация: "s/^PRIZNAK=1/PRIZNAK=0/"\n    мутация_случай: "читает третий корень"\n' \
        > "$STAND/третий-корень.yaml"
    OUT=$(MUT_CACHE_DAYS=0 LOG_DIR="$STAND" HARNESS_INVARIANTS="$STAND/пустая.yaml" \
          HARNESS_PROBE_MUTATIONS="$STAND/третий-корень.yaml" \
          bash "$ROOTS/scripts/mutation-probe.sh" --механизм scripts/chitatel_glav.sh 2>&1); RC=$?
    if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "покраснели как надо 1, дыр 0"; then
        printf '  ок    поле «корни:» везёт третий каталог в копию — чистая копия зелёная\n'
    else
        printf '  ПЛОХО поле «корни:» не довезло каталог: код %s, вывод «%s»\n' "$RC" "$OUT"
        SELF_BAD=1
    fi
}

selftest_nested_runs() {
    # БОЛЬНОЙ СЛУЧАЙ 27.10.2026: мутация записи самого прибора сняла отказ
    # пустого отбора, --selftest копии погнал таблицу, в которой есть запись о
    # самом приборе, — новая копия, новый уровень каждые ~5 минут, 38 уровней за
    # 2 ч 25 мин ночного прогона. Защита — глубина вложенности в среде
    # (HARNESS_MUTPROBE_DEPTH); её имя и есть слово отказа.
    selftest_nesting() {
        local bad=0 self nest trace pid rc waited launches out
        self="$PROBE_SELF"
        # Все потомки стенда несут путь $STAND в командной строке или живут в
        # сессии setsid: убиваем по обоим признакам, иначе текущий код оставит
        # рекурсию жить после самотеста.
        kill_stand() { # $1 = pid лидера сессии
            pkill -KILL -s "$1" 2>/dev/null
            pkill -KILL -f -- "$STAND/" 2>/dev/null
            wait "$1" 2>/dev/null
            return 0
        }

        # (1) Копия с отключённым отказом пустого отбора, глубина 1, --selftest.
        nest="$STAND/вложенный"
        mkdir -p "$nest/scripts/lib" "$STAND/tmp"
        cp "$self" "$nest/scripts/mutation-probe.sh"
        cp "$MUTATION_LIB/config.sh" "$MUTATION_LIB/mutation_records.py" "$MUTATION_LIB"/mutation_probe_*.sh "$nest/scripts/lib/"
        sed --sandbox -i 's/^if ФИЛЬТР:/if False:/' "$nest/scripts/lib/mutation_probe_tree.sh"
        if cmp -s "$MUTATION_LIB/mutation_probe_tree.sh" "$nest/scripts/lib/mutation_probe_tree.sh"; then
            printf '  ПЛОХО вложенность: мутация «if ФИЛЬТР: → if False:» не встала — стенд не воспроизводит 27.10\n'
            return 1
        fi
        # Каждый запуск копии (и её копий) оставляет строку: детей = строк − 1.
        trace="$STAND/запуски.txt"; : > "$trace"
        sed --sandbox -i '1a printf "%s\\n" "$0" >> "${MUTPROBE_TRACE:-/dev/null}"' "$nest/scripts/mutation-probe.sh"
        # Таблица с записью о САМОМ приборе — форма ночного инцидента.
        cat > "$STAND/вложенный.yaml" <<'ТАБ'
инварианты:
  - id: сам-себя
    файл: scripts/mutation-probe.sh
    доказательство: bash scripts/mutation-probe.sh --selftest
    мутация: "s/^OK=0; BAD=0/OK=0; BAD=1/"
    мутация_случай: "прибор о самом себе"
ТАБ
        mkdir -p "$STAND/журнал-1"
        MUTPROBE_TRACE="$trace" HARNESS_MUTPROBE_DEPTH=1 HARNESS_MUTPROBE_SELFTEST_INNER=1 \
            LOG_DIR="$STAND/журнал-1" TMPDIR="$STAND/tmp" \
            HARNESS_INVARIANTS="$STAND/вложенный.yaml" HARNESS_PROBE_MUTATIONS="$STAND/нет.yaml" \
            setsid bash "$nest/scripts/mutation-probe.sh" --selftest > "$STAND/вложенный.txt" 2>&1 < /dev/null &
        pid=$!
        waited=0
        while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 30 ]; do sleep 1; waited=$((waited+1)); done
        if kill -0 "$pid" 2>/dev/null; then
            rc="висит >30 с"; kill_stand "$pid"
        else
            wait "$pid"; rc=$?; kill_stand "$pid"
        fi
        launches=$(grep -c . "$trace")
        if [ "$rc" = 2 ] && [ "$launches" = 1 ] && grep -q HARNESS_MUTPROBE_DEPTH "$STAND/вложенный.txt"; then
            printf '  ок    копия без отказа пустого отбора, глубина 1, --selftest: код 2 за %s с, детей 0\n' "$waited"
        else
            printf '  ПЛОХО копия с --selftest на глубине 1: код %s, запусков прибора %s (ждали 1), за %s с; вывод «%s»\n' \
                "$rc" "$launches" "$waited" "$(head -c 600 "$STAND/вложенный.txt")"
            bad=1
        fi

        # (1б) Путь ночи целиком: та же копия, запущенная БЕЗ глубины (как её
        # зовут ворота). Глубину детям обязан передать сам прибор: копия копии
        # (…/дерево/…) запускается не больше одного раза и отказывает.
        : > "$trace"
        env -u HARNESS_MUTPROBE_DEPTH MUTPROBE_TRACE="$trace" HARNESS_MUTPROBE_SELFTEST_INNER=1 \
            LOG_DIR="$STAND/журнал-1" TMPDIR="$STAND/tmp" \
            HARNESS_INVARIANTS="$STAND/вложенный.yaml" HARNESS_PROBE_MUTATIONS="$STAND/нет.yaml" \
            setsid bash "$nest/scripts/mutation-probe.sh" --selftest > "$STAND/вложенный-0.txt" 2>&1 < /dev/null &
        pid=$!
        waited=0
        while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 60 ]; do sleep 1; waited=$((waited+1)); done
        if kill -0 "$pid" 2>/dev/null; then
            rc="висит >60 с"; kill_stand "$pid"
        else
            wait "$pid"; rc=$?; kill_stand "$pid"
        fi
        launches=$(grep -c '/дерево/' "$trace")
        if [ "$rc" != "висит >60 с" ] && [ "$launches" -le 1 ]; then
            printf '  ок    копия без отказа пустого отбора с глубины 0: кончилась за %s с, копий копии %s\n' "$waited" "$launches"
        else
            printf '  ПЛОХО рекурсия копий с глубины 0: код %s, копий копии %s (ждали ≤1), за %s с\n' \
                "$rc" "$launches" "$waited"
            bad=1
        fi

        # (2) Самотест не читает боевые таблицы и не пишет в боевой журнал.
        # «Боевые» здесь — таблицы по умолчанию в дереве копии, закрытые на
        # чтение: всякое их чтение роняет случай самотеста копии.
        if [ "$(id -u)" = 0 ]; then
            printf '  ПЛОХО самотест и боевые данные: под root chmod 000 не закрывает чтение — условие не создать\n'
            bad=1
        else
            local combat="$STAND/боевое"
            mkdir -p "$combat/scripts/lib" "$combat/harness/config" "$STAND/боевой-журнал"
            cp "$self" "$combat/scripts/mutation-probe.sh"
            cp "$MUTATION_LIB/config.sh" "$MUTATION_LIB/mutation_records.py" "$MUTATION_LIB"/mutation_probe_*.sh "$combat/scripts/lib/"
            printf 'инварианты: []\n' > "$combat/harness/config/invariants.yaml"
            printf 'пробы: {}\n' > "$combat/harness/config/probe-mutations.yaml"
            chmod 000 "$combat/harness/config/invariants.yaml" "$combat/harness/config/probe-mutations.yaml"
            out=$(env -u HARNESS_INVARIANTS -u HARNESS_PROBE_MUTATIONS -u HARNESS_MUTPROBE_DEPTH \
                  HARNESS_MUTPROBE_SELFTEST_INNER=1 LOG_DIR="$STAND/боевой-журнал" TMPDIR="$STAND/tmp" \
                  timeout -k 5 120 bash "$combat/scripts/mutation-probe.sh" --selftest 2>&1); rc=$?
            chmod 600 "$combat/harness/config/invariants.yaml" "$combat/harness/config/probe-mutations.yaml"
            if [ "$rc" = 0 ] && [ ! -e "$STAND/боевой-журнал/мутации.log" ] \
               && ! printf '%s' "$out" | grep -q "Permission denied"; then
                printf '  ок    самотест не читает боевые таблицы и не пишет в боевой мутации.log\n'
            else
                printf '  ПЛОХО самотест тронул боевые данные: код %s, журнал %s; вывод «%s»\n' "$rc" \
                    "$([ -e "$STAND/боевой-журнал/мутации.log" ] && echo записан || echo чист)" \
                    "$(printf '%s' "$out" | grep -E 'ПЛОХО|Permission' | head -c 600)"
                bad=1
            fi
        fi

        # (3) Глубина ≥2 отказывает ВСЕГДА — в любом ключе и без ключа.
        mkdir -p "$STAND/журнал-3"
        local mode depth
        for depth in 2 3; do
            for mode in "" "--механизм $seeing" "--selftest" "--сверить-тексты"; do
                local -a args=(); read -ra args <<< "$mode"
                out=$(HARNESS_MUTPROBE_DEPTH=$depth HARNESS_MUTPROBE_SELFTEST_INNER=1 \
                      LOG_DIR="$STAND/журнал-3" TMPDIR="$STAND/tmp" \
                      HARNESS_INVARIANTS="$STAND/таблица.yaml" HARNESS_PROBE_MUTATIONS="$STAND/нет.yaml" \
                      timeout -k 5 120 bash "$self" "${args[@]}" 2>&1); rc=$?
                if [ "$rc" = 2 ] && printf '%s' "$out" | grep -q HARNESS_MUTPROBE_DEPTH \
                   && [ ! -e "$STAND/журнал-3/мутации.log" ]; then
                    printf '  ок    глубина %s, «%s»: отказ кодом 2\n' "$depth" "${mode:-без ключа}"
                else
                    printf '  ПЛОХО глубина %s, «%s»: код %s (ждали 2), вывод «%s»\n' \
                        "$depth" "${mode:-без ключа}" "$rc" "$(printf '%s' "$out" | tail -n 3 | head -c 400)"
                    bad=1
                fi
            done
        done
        return "$bad"
    }

    # Случаи вложенности зовут прибор с --selftest. Без своей двери самотест
    # потомка снова дошёл бы до них — рекурсия ещё до проверки защиты.
    # HARNESS_MUTPROBE_SELFTEST_INNER — дверь стенда, а не защита прибора.
    if [ -z "${HARNESS_MUTPROBE_SELFTEST_INNER:-}" ]; then
        selftest_nesting || SELF_BAD=1
    fi
}
