#!/usr/bin/env bash
#
# gates.sh — все гейты харнеса одним вызовом.
#
# Зачем. Цена шага агента — весь накопленный контекст: замер 12.08.2026 дал
# 158 535 токенов в среднем на шаг. Пять гейтов, прогнанные по одному, стоят
# впятеро дороже одного шага и ничего не добавляют к результату. Замер того же
# дня: 1081 шаг с инструментами, из них с одним вызовом — 1081, с двумя и
# более — ноль. Правило «собирай независимые проверки в один шаг» есть в
# системном промпте и дало 0 из 1081 — значит дробить должно быть НЕЧЕГО, а не
# «не рекомендуется». Этот скрипт и есть один шаг вместо пяти.
#
# Вывод скуп нарочно: зелёная проверка — одна строка, красная — полный вывод.
# Прогон, вываливающий двести строк успеха, съедает ровно то, что экономит.
#
# Запуск:
#   gates.sh            # гейты: секреты, гигиена, сторож команд, пакет, карта
#   gates.sh --всё      # то же + самотесты демонов и скриптов (долго)
#   gates.sh --selftest # проверка самих ворот на больном случае
#   gates.sh --хакатон  # только быстрое подмножество из harness/config/gates-hackathon.yaml
#   gates.sh --только '<имя>[|<имя>…]'  # выборка проверок по имени
#   gates.sh --кроме '<имя>[|<имя>…]'   # не гнать названные (судятся на машине); с --только в любом порядке
#
# Код выхода = число красных проверок (0 = чисто). У выборки (--только) к нему прибавляется
# число выбранных имён, которые не прогнаны: невыполненное имя не зелёное.
set -uo pipefail
export LC_ALL=C.UTF-8
# Весь прогон — в общий пул тяжёлых прогонов: вне среза пробы помощников иначе идут
# мимо любого потолка (scripts/heavy-slot.sh). Вложенный pre-commit места не ждёт.
# Стенд пробы, куда скопированы одни ворота без обёртки, идёт как прежде.
HEAVY_SLOT="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/heavy-slot.sh"
[ -n "${HEAVY_SLOT_HELD:-}" ] || [ ! -f "$HEAVY_SLOT" ] \
    || exec bash "$HEAVY_SLOT" -- bash "$(readlink -f "${BASH_SOURCE[0]}")" "$@"

# Место журнала — от КОРНЯ установки, общим загрузчиком: зашитый
# «/var/log/harness» ставил ворота ровно на одну машину. Имя переменной
# латиницей: кириллические имена bash не берёт ([[cyrillic-in-bash-names]]).
# shellcheck disable=SC1091
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
konf_zagruzit
ITOG_LOG="$LOG_DIR/ворота-итог.jsonl"
REZHIM="обычный"   # «всё» ставится ниже, у флага --всё

# Голый mktemp в пробах кладёт tmp.XXXX прямо в /tmp, а уборка /tmp такое не опознаёт и держит
# гигабайты неделями. Все пробы ворот наследуют этот каталог с известным префиксом.
SWEEP_LIB="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/stand_sweep.sh"
( . "$SWEEP_LIB"; sweep_dead_runs "${TMPDIR:-/tmp}" )
RUN_TMP=$(mktemp -d -t harness-run-XXXXXX)
( . "$SWEEP_LIB"; mark_run_owner "$RUN_TMP" )
export TMPDIR="$RUN_TMP"
# Метка проб: дверь, пишущая общее машины (deploy.sh), под ней отказывает паспорту машины.
export HARNESS_PROBE_RUN="$RUN_TMP"
# mktemp даёт 0700: пользователь панели иначе не дойдёт до файлов прогона, а пробы событий зовут копии от него.
chmod 711 "$RUN_TMP"
trap 'rm -rf "$RUN_TMP"' EXIT

# Пробу, убитую KILL-ом (потолок ворот), ловушка не убирает: её стенды в своих сессиях
# живут, пока та же проба не пойдёт снова. Мёртвых хозяев подметают ворота — все пробы разом.
( . "$SWEEP_LIB"; sweep_dead_stands "${GATES_STAND_PREFIX:-/tmp/proba-}" )

# Обёртка проверки и счётчики — scripts/lib/gates_check.sh; у копии она берёт только её проверки.
# shellcheck disable=SC1091
GATES_COPY=$([ "${HARNESS_DEV_GATES:-0}" = 1 ] || echo 1); . "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/gates_check.sh"

# ── самотест: зелёная и красная проверки обязаны считаться порознь ───────────
if [ "${1:-}" = "--selftest" ]; then
    # Вывод — в файл, а не в $(...): подстановка запускает подоболочку, и
    # счётчики выросли бы в ней, а здесь остались нулями. Тогда самотест
    # хвалил бы ворота за работу, которой не было.
    TRACE=$(mktemp)
    # Журнал секунд самотеста — во временный каталог: боевой журнал не
    # засоряется строками фиктивных проверок.
    GATES_TIMING_DIR=$(mktemp -d)
    # Свой список проверок разработки харнеса: самотест не судит боевые данные.
    GATES_DEV_FILE="$GATES_TIMING_DIR/gates-harness-dev.yaml"
    printf 'проверки:\n  - имя: разработки\n    почему: самотест\n' > "$GATES_DEV_FILE"
    trap 'rm -f "$TRACE"; rm -rf "$GATES_TIMING_DIR" "$RUN_TMP"' EXIT

    # БОЛЬНОЙ СЛУЧАЙ первым: падающая проверка обязана попасть в красные И
    # показать свой вывод. Ворота, которые глотают падение, хуже отсутствия
    # ворот — они говорят «чисто» там, где не чисто.
    проверка "падающая" bash -c 'echo "вот что сломалось"; exit 3' > "$TRACE" 2>&1
    [ "$RED" = 1 ] || { echo "САМОТЕСТ ПРОВАЛЕН: падение не посчитано красным"; exit 1; }
    grep -q 'вот что сломалось' "$TRACE" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: вывод упавшей проверки не показан"; cat "$TRACE"; exit 1; }
    grep -q 'код 3' "$TRACE" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: код возврата упавшей проверки не назван"; cat "$TRACE"; exit 1; }

    проверка "проходящая" bash -c 'echo "первая строка"; echo "последняя строка"' > "$TRACE" 2>&1
    [ "$GREEN" = 1 ] || { echo "САМОТЕСТ ПРОВАЛЕН: успех не посчитан зелёным"; exit 1; }
    grep -q 'последняя строка' "$TRACE" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: у зелёной не показана последняя строка"; cat "$TRACE"; exit 1; }
    if grep -q 'первая строка' "$TRACE"; then
        echo "САМОТЕСТ ПРОВАЛЕН: зелёная вывалила всё, а должна одну строку"; cat "$TRACE"; exit 1
    fi
    # Жёлтый: находки показываются ЦЕЛИКОМ, но в красные не идут.
    проверка "жёлтая" bash -c 'echo "находка обкатки"; exit 77' > "$TRACE" 2>&1
    [ "$RED" = 1 ] || { echo "САМОТЕСТ ПРОВАЛЕН: жёлтая посчиталась красной"; exit 1; }
    [ "$YELLOW" = 1 ] || { echo "САМОТЕСТ ПРОВАЛЕН: жёлтая не посчитана"; exit 1; }
    grep -q 'находка обкатки' "$TRACE" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: находка жёлтой не показана"; cat "$TRACE"; exit 1; }

    # Проверка разработки харнеса без HARNESS_DEV_GATES=1 не идёт, не краснит и названа
    # в итоге; с ключом 1 идёт как любая (копия сети 14.11.2026: такие откатывали обновление).
    HARNESS_DEV_GATES=0 проверка "разработки" bash -c 'echo "шла"; exit 1' > "$TRACE" 2>&1
    [ "$RED" = 1 ] && ! grep -q 'шла' "$TRACE" \
        || { echo "САМОТЕСТ ПРОВАЛЕН: проверка разработки шла без ключа"; cat "$TRACE"; exit 1; }
    gates_dev_skipped_line | grep -q 'не идут: проверки разработки харнеса (1: разработки)' \
        || { echo "САМОТЕСТ ПРОВАЛЕН: пропуск не назван в итоге: $(gates_dev_skipped_line)"; exit 1; }
    HARNESS_DEV_GATES=1 проверка "разработки" bash -c 'echo "шла"; exit 0' > "$TRACE" 2>&1
    [ "$GREEN" = 2 ] || { echo "САМОТЕСТ ПРОВАЛЕН: с ключом 1 проверка разработки не шла"; exit 1; }

    # Секунды каждой проверки — по строке на проверку в журнале прогона.
    [ "$(grep -c '"event": "gate.check"' "$GATES_TIMING_DIR/gates-timing.jsonl" 2>/dev/null)" = 4 ] \
        || { echo "САМОТЕСТ ПРОВАЛЕН: журнал секунд — не по строке на каждую из 4 проверок"; exit 1; }

    echo "САМОТЕСТ ПРОЙДЕН: 9 путей (падение красное с выводом и кодом, успех зелёный одной строкой, жёлтая отдельно и целиком, проверка разработки по ключу, журнал секунд)"
    exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT="${ROOT%%/.harness/versions/*}"   # ворота из папки версии судят проект, а не её
# Что проверяется — снимаем ДО первой проверки: коммит или правка, появившиеся
# за время ворот, ворота не видели, и итог не вправе называть их проверенными.
GATES_SHA=$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo "")
# Служебные отметки разбора (только добавленные строки в классе DAEMON_OWNED_PATHS
# под память/) пишут механизмы и демон памяти во время ворот: «чисто» они не снимают
# ни в начале, ни в конце, иначе зелёный итог не годился бы никогда (9 из 9 — false).
# Судит один судья — service-only-diff.py, разница от sha начала до рабочего дерева.
gates_service_only() {
    (cd "$ROOT" && python3 scripts/service-only-diff.py "$GATES_SHA" --под память/ >/dev/null 2>&1)
}
if [ -z "$(git -C "$ROOT" status --porcelain 2>/dev/null)" ] || gates_service_only; then
    GATES_CLEAN_START=true
else
    GATES_CLEAN_START=false
fi
# «чисто» итога = чисто в начале И в конце И HEAD не сдвинулся: правку или коммит
# посреди прогона ворота не видели. Производные документы, которые ворота сами
# собирают на свежей установке (цикл «Производные документы» ниже), дерево не пачкают.
gates_clean_at_end() {
    [ "$GATES_CLEAN_START" = true ] || { echo false; return; }
    if [ -z "$(git -C "$ROOT" status --porcelain -- . ':!docs/УСТРОЙСТВО-ХАРНЕСА.md' \
            ':!docs/живая-проверка-механизмов.md' 2>/dev/null)" ] \
       && [ "$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo "")" = "$GATES_SHA" ]; then
        echo true; return
    fi
    gates_service_only && echo true || echo false
}
cd "$ROOT" || { echo "не нашёл корень проекта"; exit 1; }

# Причины итоговых красных — файлом $LOG_DIR/ворота-причины-красных.txt (gates_save_reds
# перед итогом): старый update.py копии держит вывод в памяти и называет только имена.
GATES_REDS_FILE="$RUN_TMP/причины-красных"

# Красная общего прогона перед итогом перепрогоняется соло (gates_recheck_reds):
# соло-зелёная — флейк, итог не красит, но названа и посчитана (gate.flake).
GATES_RECHECK=1

# Выборка проверок по имени (через «|») — для живой пробы прогона по снимку,
# которому полный набор стоит полчаса. Аргумент, а не переменная среды:
# унаследованная переменная тихо урезала бы ворота выката.
ONLY_CHECKS=""
# --кроме "<имена>" исключает имена из прогона (не гнать: судятся на машине); порядок с --только
# свободен, поэтому разбор идёт два круга. Голый --кроме остаётся в $1 и падает в справку ниже.
EXCEPT_CHECKS=""
for _round in 1 2; do
    if [ "${1:-}" = "--только" ]; then
        ONLY_CHECKS="${2:?--только: нужен список имён проверок через |}"
        shift 2
        echo "--- выборка: $ONLY_CHECKS ---"
    fi
    if [ "${1:-}" = "--кроме" ] && [ -n "${2:-}" ]; then
        EXCEPT_CHECKS="$2"
        shift 2
        echo "--- кроме: $EXCEPT_CHECKS ---"
    fi
done

# Незнакомый довод — справка и отказ ДО запуска проверок: иначе «--help» или
# опечатка («всё» без дефисов тоже) молча запускала бы полный прогон на полчаса.
case "$*" in   # все доводы: в «--всё --только имя» имя терялось бы молча
    ""|--всё|--хакатон) ;;
    *)
        echo "gates.sh: неизвестный ключ «$*»" >&2
        echo "ключи (выборка — первой): --только '<имя>[|<имя>…]' (выборка проверок), --кроме '<имя>[|<имя>…]' (не гнать: судятся на машине), --всё (полный прогон с самотестами), --хакатон (быстрый прогон), --selftest (самотест ворот)" >&2
        exit 2 ;;
esac

# Второй прогон того же состояния дерева присоединяется к первому и выходит здесь.
# Общий предел прогона: у --всё свой, он дольше обычного.
[ "${1:-}" = "--всё" ] && GATES_RUN_TIMEOUT_SEC="${GATES_RUN_TIMEOUT_ALL_SEC:-72000}"
gates_join_or_lead "$@"

echo "=== ворота харнеса: $(date '+%d.%m %H:%M') ==="

# Быстрый прогон режима хакатон: состав — данные (gates-hackathon.yaml), а не
# вторая копия списка в коде; механизм тот же «проверка». Полный набор ниже не идёт.
if [ "${1:-}" = "--хакатон" ]; then
    REZHIM="хакатон"
    export ROOT
    # Команды списка идут через bash -c и в кэш не ложатся, а автовходы ради его ключа разбирают
    # всё дерево — дольше самих проверок.
    GATES_AUTO_INPUTS=0
    # Список читается ДО прогона: нечитаемый или пустой состав — отказ, а не
    # «ноль красных»: пустые быстрые ворота пускали бы выкат без единой проверки.
    HK_LIST=$(mktemp)
    if ! python3 -c '
import sys, yaml
checks = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["checks"]
if not checks:
    sys.exit("список checks пуст")
for item in checks:
    sys.stdout.write(item["name"] + "\0" + item["cmd"] + "\0")' \
            "$ROOT/harness/config/gates-hackathon.yaml" > "$HK_LIST"; then
        rm -f "$HK_LIST"
        echo "ворота хакатон: список проверок gates-hackathon.yaml пуст или нечитаем — отказ"
        exit 1
    fi
    while IFS= read -r -d '' NAME && IFS= read -r -d '' CMD; do
        проверка "$NAME" bash -c "$CMD"
    done < "$HK_LIST"
    rm -f "$HK_LIST"
    gates_run_project_own
    gates_wait_all
    gates_recheck_reds
    gates_except_skipped_line
    gates_internal_skipped_line
    gates_unrun_report
    gates_save_reds
    HK_RC=$((RED + GATES_UNRUN_N)); [ "$HK_RC" -gt 255 ] && HK_RC=255
    echo "=== итог: зелёных $GREEN, красных $RED$(gates_flakes_tail) ==="
    printf '{"ts":"%s","режим":"%s","зелёных":%s,"красных":%s,"флейков":%s,"sha":"%s","чисто":%s,"код":%s,"прогон":"%s"}\n' \
        "$(date -Is)" "$REZHIM" "$GREEN" "$RED" "$FLAKES" "$GATES_SHA" "$(gates_clean_at_end)" "$HK_RC" "$GATES_RUN" >> "$ITOG_LOG" 2>/dev/null || true
    exit "$HK_RC"
fi
# Красную под действующим карантином соло не гоняем: суд карантина ниже гасит её и без соло, а
# просроченную запись и новую красную решает соло. У быстрых ворот суда карантина нет — и вопроса нет.
# Имени нет в файле — судью не зовём: он читает всю карту.
gates_quarantine_held() { # $1=имя проверки → 0 под действующим карантином
    local quarantine="$ROOT/harness/config/gates-quarantine.yaml"
    grep -qsF -- "$1" "$quarantine" || return 1
    python3 "$ROOT/scripts/gates-quarantine.py" --гейт "$1" \
        --карантин "$quarantine" --карта "$ROOT/dev-map.yaml" > /dev/null 2>&1 < /dev/null
}
GATES_HELD_CHECK=gates_quarantine_held
# Производные документы на свежей установке не лежат: раскладчик их не кладёт,
# собирает их только update.py. Без этого первые же ночные ворота краснеют на
# «документ разошёлся с реестром», хотя расходиться нечему — документа просто
# нет. Собираем ТОЛЬКО отсутствующий: существующий, правленный руками, должен
# остаться красным.
for sborka in "build-registry-doc.py:docs/УСТРОЙСТВО-ХАРНЕСА.md" \
              "build-live-check-list.py:docs/живая-проверка-механизмов.md"; do
    [ -e "$ROOT/${sborka#*:}" ] || python3 "scripts/${sborka%%:*}" >/dev/null 2>&1 \
        || echo "первая сборка ${sborka#*:} не удалась — гейт ниже покажет причину"
done
# Корень — аргументом: без него гейт берёт PROJECT_DIR паспорта и в прогоне по
# снимку судил бы живое дерево.
проверка "секреты"        bash scripts/check-secrets.sh "$ROOT"
проверка "обновление встало" python3 scripts/lib/copy_alive.py установка
проверка "сторож на деле" python3 scripts/lib/copy_alive.py сторож
проверка "живое после обновления" python3 scripts/lib/copy_alive.py живое
проверка "внимание после обновления" python3 scripts/lib/copy_alive.py внимание
проверка "копия жива: проба" python3 scripts/test_copy_alive.py
проверка "права секретов" python3 scripts/check-secrets-perms.py
проверка "гигиена"        python3 scripts/check-context-hygiene.py --repo "$ROOT"
# Ожидание владельца в STATE.md и свежей передаче без основания держит работу часами.
проверка "ожидания-владельца" python3 scripts/check-owner-waits.py --repo "$ROOT"
проверка "ожидания-владельца: проба" python3 scripts/test_check_owner_waits.py
# Карта едет в контекст КАЖДОЙ сессии: подробности карточки нужны при разборе
# задачи, а не всегда.
проверка "прополка карты" python3 scripts/weed-the-map.py --проверить
проверка "прополка-самотест" python3 scripts/weed-the-map.py --selftest
# Карту пишут несколько писателей. Атомарная запись спасает от полуфайла, но не от гонки: без общего лока
# замена стирает карточку, дописанную, пока демон читал карту.
проверка "писатели карты" python3 scripts/check-map-writers.py
проверка "писатели-самотест" python3 scripts/check-map-writers.py --selftest
# Механика очереди канала — общая у обоих сторожей; её больные случаи
# (курсор отстал, первый запуск, пометка второй раз) живут в самотесте
# модуля, а не в каждом стороже по копии.
проверка "чтение настроек" python3 scripts/lib/config.py --selftest
проверка "выбор проверок" python3 scripts/select-checks.py --selftest
проверка "выбор поезда без живого" python3 scripts/test_select_checks_live.py
проверка "повтор выбора очереди" python3 scripts/test_replay_queue_selection.py
проверка "выбор: читает файл" python3 scripts/test_select_checks_reads.py
проверка "выбор: цели реестра"      python3 scripts/test_select_checks_registry.py
проверка "выбор: новый файл"      python3 scripts/test_select_checks_added.py
проверка "выбор: сходимость"      python3 scripts/test_select_checks_converge.py
проверка "выбор: предмет двери"   python3 scripts/test_select_checks_doors.py
проверка "выбор: кладёт в стенд"  python3 scripts/test_select_checks_stands.py
проверка "выбор: входы сверок реестра" python3 scripts/test_select_checks_registry_inputs.py
проверка "выбор: называет данные" python3 scripts/test_select_checks_named_data.py
проверка "дверь укладки" python3 scripts/test_layout_door.py
проверка "опись раскладки" python3 scripts/test_layout_manifest.py
проверка "журнал раскладки" python3 scripts/test_layout_journal.py
проверка "история раскладки" python3 scripts/test_layout_history.py
проверка "замок раскладки" python3 scripts/test_layout_lock.py
проверка "один замок очереди слияния (queue_lock)" python3 scripts/test_queue_lock_single.py
проверка "заметки выпуска" python3 scripts/test_release_notes.py
проверка "карантин ворот" python3 scripts/test_gates_quarantine.py
проверка "продление карантина" python3 scripts/test_quarantine_renewal.py
проверка "шарды ворот" python3 scripts/test_check_shards.py
проверка "флейки ворот" python3 scripts/test_gates_flake_recheck.py
проверка "флейки тестов продукта" python3 scripts/test_rerun_red_test_files.py
проверка "причины красных ворот" python3 scripts/test_gates_red_reasons.py
# Только этот самотест судит plan_absent, info/exclude, коммит пакета и связку
# «дверь ↔ раскладчик»; раскладчик живёт в пакете, а не в проекте.
проверка "самотест раскладчика" bash -c 'bash "$(python3 -c "import sys; sys.path.insert(0, \"scripts/lib\"); import config; print(config.katalog_paketa())")/harness/razlozhit-harnes.sh" --selftest'
# Стенд самотеста весит гигабайты: обрыв по timeout обязан его убирать.
проверка "самотест раскладчика: уборка при обрыве" python3 scripts/test_layout_selftest_cleanup.py
# Точка входа раскладчика без части обязана отказать до первой записи на каждом пути доставки.
проверка "части раскладчика" python3 scripts/test_layout_parts.py
# Самопроверка копии звала самотест с её PROJECT_DIR в окружении — стенд лёг в проект копии.
проверка "самотест раскладчика: окружение вызывающего" python3 scripts/test_layout_selftest_env_project.py
# Три несущих дефекта выпуска 0.9.3: каждый проходил ворота пакета зелёным и ронял установку с нуля.
проверка "самотест раскладчика: код выхода" python3 scripts/test_layout_selftest_exit_code.py
проверка "выгрузка UNIFIED свежа" python3 scripts/test_unified_fresh.py
проверка "установщик: отказ первого коммита" python3 scripts/test_installer_first_commit.py
проверка "раскладка печатает эталон личности" python3 scripts/test_layout_self_seal.py
# Четыре несущих дефекта живой установки R7 (Д-20…Д-23): каждый ронял код установки или эталон.
проверка "установщик: эталон на обновлении" bash scripts/test_installer_resume_seal.sh
проверка "установщик: права панели на повторе" bash scripts/test_installer_panel_rights.sh
проверка "установщик: root-копии на повторе, chmod раскладки" bash scripts/test_installer_resume_root_copies.sh
проверка "root-дверь журналов root:adm и её потребитель" bash scripts/test_root_logs.sh
проверка "root-акт из подписанного выпуска" python3 scripts/test_root_act.py
проверка "установщик: root не доверяет путям агента" python3 scripts/test_installer_agent_paths.py
проверка "установщик: шаг 13 до входа" bash scripts/test_installer_demon_probe.sh
проверка "итог ворот называет sha и чистоту дерева" bash scripts/test_gates_summary_sha.sh
проверка "публикация берёт итог ворот того же sha" bash scripts/test_publish_gates_reuse.sh
проверка "push публикации переживает сетевой обрыв" bash scripts/test_publish_push_retry.sh
проверка "поезд судит живое на машине" bash scripts/test_publish_live_on_machine.sh
проверка "повтор поезда гоняет только красные" bash scripts/test_publish_train_rerun_reds.sh
проверка "поезд берёт зелёный итог постоянного прогона" python3 scripts/test_train_takes_master_gates.py
проверка "тень моста — поезд пишет, что решил бы мост" python3 scripts/test_train_bridge_shadow.py
проверка "поезд берёт итог типовой копии" python3 scripts/test_train_takes_typical_copy.py
проверка "чек-лист выпуска" python3 scripts/test_publish_check_list.py
проверка "предел publish.sh в поезде" python3 scripts/test_publish_timeout.py
проверка "журнал хука называет дерево и секунды" bash scripts/test_precommit_journal_tree.sh
проверка "очередь не гоняет ворота на том же дереве" python3 scripts/test_merge_queue_same_tree.py
проверка "очередь перезапускает панель после её правки" python3 scripts/test_merge_queue_panel_restart.py
проверка "очередь перечитывает ключи runner на каждую пачку" python3 scripts/test_merge_queue_refresh.py
проверка "очередь сама переносит ветку, отказанную конфликтом" python3 scripts/test_merge_queue_conflict_rebase.py
проверка "слияние реестров по записям" python3 scripts/test_record_merge.py
проверка "очередь везёт соседей по реестру одной пачкой" python3 scripts/test_merge_queue_shared_registries.py
проверка "очередь сливает зелёное до конца деления" python3 scripts/test_merge_queue_green_first.py
проверка "очередь видит спор карты до ворот" python3 scripts/test_merge_queue_map_dispute.py
проверка "предпроверка подачи очереди слияния" python3 scripts/test_merge_queue_presubmit.py
проверка "очередь сама подаёт, возвращает и говорит о простое" python3 scripts/test_merge_queue_ready.py
проверка "сторож брошенных веток очереди" python3 scripts/test_merge_queue_abandoned.py
проверка "первый коммит установщика не мимо карты" bash scripts/test_devmap_selfheal_installer_commit.sh
проверка "id сессии демона без uuidgen" bash scripts/test_claude_demon_session_id.sh
# Голый mktemp проб обязан попадать в каталог harness-run-, который уборка /tmp опознаёт.
проверка "каталог проб ворот" python3 scripts/test_gates_run_temp_dir.py
проверка "ворота: незнакомый ключ" python3 scripts/test_gates_unknown_flag.py
проверка "ворота: выбрано, не прогнано" bash scripts/test_gates_unrun.sh
проверка "границы задачи" python3 scripts/lib/cards.py --selftest
# Четыре пробы, которые не звал НИКТО: их нашёл гейт «кто зовёт» 14.09.2026 —
# ровно тот случай, ради которого он написан (проверка есть, вызова нет).
проверка "кто на порту"   python3 scripts/test_who_is_on_port.py
проверка "права наружу"   bash scripts/test_panel_root.sh
проверка "установка docker" bash scripts/test_install_docker.sh
проверка "шаблоны юнитов установщика" bash scripts/test_installer_units.sh
проверка "пути установщика на обновлении" bash scripts/test_installer_paths.sh
проверка "установка без root" bash scripts/test_install_user.sh
проверка "хук копит провалы" bash scripts/test_precommit_accumulates.sh
проверка "общий индекс после личного коммита" bash scripts/test_post_commit_heal_index.sh
проверка "контейнеры в отчёте старта" bash scripts/test_session_state_containers.sh
проверка "поезд в отчёте старта" bash scripts/test_session_state_train.sh
проверка "прежняя смена в отчёте старта" bash scripts/test_session_state_delegations.sh
проверка "порог ротации 200 тыс." python3 scripts/test_rotate_default.py
проверка "первая задача: путь продукта" bash scripts/test_first_task_product_path.sh
проверка "пул мест-проба" bash scripts/test_heavy_slot.sh
проверка "пул мест: второй сервер" python3 scripts/test_heavy_slot_remote.py
проверка "коммит на runner при нагрузке" python3 scripts/test_pre_commit_runner.py
проверка "коммит в ветке помощника" bash scripts/pre-commit-gate.sh --selftest-draft
проверка "файлы суда ветки" python3 scripts/test_judge_files.py
проверка "разрез судьи равен прежнему файлу" python3 scripts/test_split_proof.py
проверка "известный отказ хоста" bash scripts/test_session_known_failed.sh
проверка "повтор квитанции" bash scripts/test_ack_retry.sh
проверка "глубина автоматом" python3 scripts/test_depth_automatic.py
проверка "задание и метка" python3 scripts/check-job-and-mark.py
проверка "метка-самотест" python3 scripts/check-job-and-mark.py --selftest
проверка "сборка system-jobs" python3 scripts/build-system-jobs.py --check
# Библиотека процессов ↔ демоны, хуки, крон, юниты systemd (живая машина тоже).
проверка "библиотека процессов" python3 scripts/check-process-library.py
проверка "реестр стека" python3 scripts/check-stack-registry.py
проверка "реестр стека-самотест" python3 scripts/check-stack-registry.py --selftest
# Личность и зов модели: пробы носителей, стенд
# каждой подменяет claude, модель не тратится. Живая приёмка — только с
# ключом --подставной; живьём её гонит смена по слову.
проверка "личность: сборка"           python3 scripts/test_self_prompt.py
проверка "личность: направление в каждом запуске" python3 scripts/test_direction_every_launch.py
проверка "личность: носитель claude-run" bash scripts/test_claude_run.sh
проверка "аккаунт: переключение смены" bash scripts/test_switch_account.sh
проверка "аккаунт: смена из Telegram" bash scripts/test_switch_account_bot.sh
проверка "аккаунт: ключ, присланный боту" python3 scripts/test_account_key_intake.py
проверка "аккаунт: автопереход — сигналы лимита" bash scripts/test_switch_account_limit.sh
проверка "личность: карточки помощников" python3 scripts/test_agent_cards.py
проверка "личность: печать эталона"   bash scripts/test_self_seal.sh
проверка "личность: слой человека"    python3 scripts/test_self_set.py
проверка "личность: слои памяти, хук" python3 scripts/hooks/test_memory_layer_guard.py
проверка "личность: прополка памяти"  python3 scripts/test_memory_weeding.py
проверка "личность: сборка без самоимпорта" bash scripts/test_layout_no_self_import.sh
проверка "личность: ключ события"     bash scripts/test_live_key.sh
проверка "личность: смена без личности" bash scripts/test_shift_self_mark.sh
проверка "личность: носитель сессии"  bash scripts/test_session_carrier.sh
проверка "личность: живая приёмка (подставной claude)" bash scripts/test_self_prompt_live.sh --подставной
# Чистая установка несёт личность (Р2–Р6).
проверка "личность: слой 1 без паспорта" python3 scripts/check-self-layer-neutral.py
проверка "личность: слой 1 без паспорта, самотест" python3 scripts/check-self-layer-neutral.py --selftest
проверка "личность: раскладка собирает карточки" python3 scripts/test_layout_builds_cards.py
проверка "личность: подсказки запуска через носитель" python3 scripts/test_agent_start_hints.py
проверка "личность: отказ печати при обновлении — сигнал" python3 scripts/test_update_self_seal.py
проверка "обновление: группа без TG_OWNER_ID — отказ" python3 scripts/test_update_owner_id.py
проверка "обновление: права панели против шаблона" python3 scripts/test_update_panel_rights.py
проверка "зов модели: сторож"         python3 scripts/test_check_model_call.py
проверка "зов модели: приборы"        python3 scripts/test_instrument_carrier.py
проверка "зов модели: код 79 у фоновых служб" bash scripts/test_carrier_exit79.sh
проверка "зов модели: код 79 у входа" python3 scripts/test_login_expiry_exit79.py
проверка "установка: идёт тихо, без решений за владельца" python3 scripts/test_clean_install_quiet.py
проверка "установка: один список предпосылок" python3 scripts/test_prerequisites_one_list.py
проверка "вход: тот же аккаунт после старта" python3 scripts/test_login_after_start_same_account.py
проверка "вход: организация без прямого запроса" python3 scripts/test_login_organization_without_api.py
проверка "аккаунт: лимит из потока CLI" python3 scripts/test_limit_from_stream.py
проверка "аккаунт: коннектор виджета (сводка и MCP)" python3 scripts/test_account_connector.py
проверка "аккаунт: замер окон экраном /usage" python3 scripts/test_account_usage.py
# Пробы без вызывающего (паспорт обещал ворота или «по вызову», строки не было) —
# «кто зовёт» и «население кода» краснели на master 11.12.
проверка "аккаунт: автопереход — живой ответ" python3 scripts/test_account_auto_live_limit.py
проверка "модули харнеса: сторож" python3 scripts/test_check_module_coverage.py
проверка "страница архитектуры: сверка" python3 scripts/test_check_architecture_html_coverage.py
проверка "кто зовёт"      python3 scripts/check-who-calls.py
# Мера Ф2 ревизии: население — ВСЕ .py/.sh харнеса (193), а не только
# механизмы реестра. Печатает СПИСОК: инструменты смены, живых только через
# свою пробу и ничьих. Ничей файл — красный.
проверка "население кода" python3 scripts/check-who-calls.py --население
# §4.3 ревизии: одна форма — один судья. Пять форм жили двумя копиями, а слова
# отказа владельца — тремя (третья в tg-dispatcher.sh, точке приёма его
# сообщений). Копия выглядит согласованной, пока кто-нибудь не поправит одну.
проверка "один судья" python3 scripts/check-one-judge.py
проверка "судья-самотест" python3 scripts/check-one-judge.py --selftest
проверка "формы значений" python3 scripts/lib/patterns.py --selftest
# Мера Ф3 ревизии: считаем УСПЕШНЫЕ машинные вызовы скилов, а не запуски —
# прогон с отказом ставит запись и выглядит работой. Потолок молчащих —
# ключ SKILL_SILENT_MAX в harness.conf, он уменьшается по мере выбора исходов.
проверка "вызовы скилов" python3 scripts/check-skill-usage.py
проверка "скилы-самотест" python3 scripts/check-skill-usage.py --selftest
проверка "скил перед агентом" python3 scripts/hooks/agent_skill_guard.py --selftest
# Ф4 ревизии, класс 1: проба, грепающая свой исходник, зеленеет от слова в
# комментарии. Законные случаи (страж регресса, подсчёт своих путей, боевое
# значение порога) объявлены с причиной в harness/config/own-text-reads.yaml.
проверка "свой текст" python3 scripts/check-own-text-probes.py
проверка "свой текст-самотест" python3 scripts/check-own-text-probes.py --selftest
проверка "кто-зовёт-сам"  python3 scripts/check-who-calls.py --selftest
проверка "очередь канала" python3 scripts/lib/channel_queue.py --selftest
проверка "указания"       python3 scripts/orders.py
# Строка приказов не уходит из ORDERS и слов владельца без переноса в архив прополки:
# в рабочем дереве потерю не видно, видна только против HEAD~.
проверка "прополка без потерь" python3 scripts/check-memory-weeding.py
# Задача, сказанная в канал, обязана дойти до карты.
проверка "задачи из канала" python3 scripts/tasks-from-channel.py
проверка "задачи из канала-проба" python3 scripts/test_tasks_from_channel.py
проверка "слово собеседника группы" python3 scripts/test_tasks_from_channel_speaker.py
проверка "исход письма названного отправителя" python3 scripts/test_tasks_from_channel_senders.py
# Вести демонов и поезда владельцу сессия иначе не видит: 35 за 48 ч, ни одной в контексте.
проверка "сессия видит служебные вести" bash scripts/test_system_sends_seen.sh
проверка "ключ собеседников группы" python3 scripts/test_group_speakers_key.py
# Сама приёмка проверок не делает ворота красными — она про содержание работы,
# а не про здоровье машины. В воротах стоит её САМОТЕСТ: механизм, судящий о
# доказанности, обязан быть доказан сам.
проверка "приёмка-самотест" python3 scripts/acceptance.py --selftest
# Ускорение мутаций не смеет превратить «нечем проверить» в «всё поймано».
проверка "ускорение мутаций" python3 scripts/test_mutation_speed.py
проверка "очередь слияния" python3 scripts/test_merge_queue.py
проверка "очередь: красный master держит" python3 scripts/test_merge_queue_red_master.py
проверка "следы в очереди" python3 scripts/test_queue_install_traces.py
проверка "очередь слияния спекулятивная" python3 scripts/test_merge_queue_speculative.py
проверка "замер пропускной способности очереди" python3 scripts/test_queue_throughput.py
проверка "очередь: быстрый путь хакатона" python3 scripts/test_merge_fast.py
# Судья среза — один у поезда и очереди: окружение (дерево, вид пакета, карточки), путь поезда и путь очереди.
проверка "судья среза" python3 scripts/test_judge_slice.py
# Флейк выбора поезда (зелёный при повторе) ход не держит, но назван в записи хода; красная всегда — держит.
проверка "флейки поезда" python3 scripts/test_train_flake_retry.py
# Ворота очереди через второй сервер (тень, вердикт runner, падение на здешний): правка
# merge-queue.py или remote-run.py без этой пробы пустила бы в очередь ожидание runner или
# молчаливый уход в локальный прогон (спека runner §3.1 п. 2, §8).
проверка "очередь через runner" python3 scripts/test_merge_queue_runner.py
# Быстрый отказ очереди: без пробы обрыв круга слил бы ветку без вердикта или отказал бы невиновной в пачке.
проверка "очередь: быстрый отказ" python3 scripts/test_merge_queue_fail_fast.py
# Ворота поезда и пачки на втором сервере идут по очереди: без пробы они молча пошли бы снова рядом или одна
# сторона заперла бы другую.
проверка "второй сервер по очереди" python3 scripts/test_server_turn.py
# Обновление входа runner — только кнопкой владельца на sha master, ключ у службы панели (S-01):
# без пробы исполнитель мог бы звать ssh без «Да» или слать не тот коммит.
проверка "обновление runner кнопкой" python3 scripts/test_runner_update_button.py
# Мутации через второй сервер: без пробы прибор молча гнал бы всё здесь или, получив
# предел runner, перегонял бы локально — удвоенный потолок.
проверка "мутации через runner" bash scripts/test_mutation_probe_runner.sh
# Разбор команд входа runner и задания — единственная граница второго сервера:
# правка разбора без самотеста в воротах прошла бы зелёной (спека runner §7.7).
проверка "вход runner"    python3 harness/runner/runner-entry --selftest
проверка "задание runner" python3 harness/runner/runner-job --selftest
проверка "загрузчик runner" python3 harness/runner/runner-boot --selftest
# Коробка прогона: дерево как у очереди, тело со ступенями, сборщик итога (спека §4.1, §7.5).
проверка "дерево runner"  python3 harness/runner/runner-prepare --selftest
проверка "тело runner"    python3 harness/runner/runner-run --selftest
проверка "сборщик runner" python3 harness/runner/runner-collect --selftest
# Установщик runner не трогает чужое и повторно ничего не меняет (спека §7.7);
# пробы изоляции коробки судят оба исхода каждого пункта (§7.8).
проверка "установщик runner" bash scripts/test_runner_setup.sh
# Перепись создателей временных каталогов: 2 с, поэтому здесь, а не с пробами уборки в разделе --всё.
проверка "реестр /tmp"      python3 scripts/test_tmp_registry.py
проверка "изоляция runner"  bash harness/runner/runner-probe-isolation.sh --selftest
# Проба «предел» идёт только живьём на сервере; в воротах — её синтаксис.
проверка "предел runner" bash -n harness/runner/runner-probe-limit.sh
проверка "дверь runner" python3 scripts/test_remote_run.py
проверка "типовая: клиент runner" python3 scripts/test_remote_run_typical.py
проверка "дверь runner: чужая версия" python3 scripts/test_remote_run_fallback.py
проверка "поезд выпусков" python3 scripts/test_release_train.py
проверка "поезд: вести убитого и снятого хода" python3 scripts/test_train_news.py
проверка "допуск поезда раз за ход, один сигнал «очередь занята»" python3 scripts/test_train_admission_once.py
проверка "один источник среза поезда и прошлого выпуска" python3 scripts/test_train_single_source.py
# Код выпуска «всегда зелёный master»: общий кэш ворот очереди, поезда и постоянного
# прогона (Ф2) и демон постоянного прогона master (Ф3.3). Свои стенды, ~25 с каждая.
проверка "общий кэш ворот" python3 scripts/test_gates_shared_cache.py
проверка "постоянный прогон master" python3 scripts/test_master_gates.py
проверка "суд master на runner" python3 scripts/test_master_gates_runner.py
проверка "слово владельца сверено с Telegram" python3 scripts/test_owner_word_telegram.py
проверка "что закрывает «Да» владельца" python3 scripts/test_owner_word_closers.py
проверка "трение коммита" python3 scripts/test_commit_friction.py
проверка "сверка с пакетом: отложенное" python3 scripts/test_compare_package_deferred.py
# Оболочка ночному агенту закрыта не списком инструментов, а режимом прав:
# живая проба 11.09.2026 показала, что --allowedTools настройки проекта
# перекрывают. Гейт следит, чтобы флаг стоял в КАЖДОМ вызове агента.
проверка "замок агента"   python3 scripts/agent-lock-check.py
проверка "замок-самотест" python3 scripts/agent-lock-check.py --selftest
проверка "сторож команд"  python3 scripts/hooks/test_guard_bash.py
проверка "вход сторожа команд" python3 scripts/hooks/test_guard_entry.py
проверка "раскладка: один сторож команд" python3 scripts/test_layout_guard_hook_merge.py
проверка "ворота выката"  python3 scripts/test_deploy_guard.py
проверка "свои процессы"  python3 scripts/test_deploy_guard_own_user.py
проверка "два агента"     python3 scripts/test_deploy_guard_two_agents.py
проверка "процессы агента"  python3 scripts/test_agent_processes.py
проверка "одна смена"       python3 scripts/test_one_shift.py
проверка "потеря сокета"    bash scripts/test_warden_socket_loss.sh
проверка "изоляция tmux"    python3 scripts/check-tmux-isolation.py
проверка "изоляция-самотест" python3 scripts/check-tmux-isolation.py --selftest
проверка "уборка не гасит окно" bash scripts/test_tmux_isolation.sh
проверка "дверь данных"   python3 scripts/test_data_delete_door.py
проверка "слово у двери удаления" python3 scripts/test_protected_delete_word.py
проверка "дверь удаления каталога" python3 scripts/test_dir_delete_door.py
проверка "дверь удаления списка" python3 scripts/test_delete_list_door.py
проверка "сторож: переписанное после «Да»" python3 scripts/test_guard_delete_content.py
проверка "живая проверка" python3 scripts/build-live-check-list.py --проверить
проверка "живая проверка в pre-commit" bash scripts/test_precommit_live_check.sh
# Список файлов сверке подаётся ЯВНО. БОЛЬНОЙ СЛУЧАЙ 12.08.2026: без него
# скрипт читал stdin ворот, а тот в сессии агента открыт и молчит — ворота
# висели одиннадцать минут и были сняты вручную, ни одной проверки не показав.
# Пустой индекс — законный ответ «сверять нечего»: настоящую сверку делает
# pre-commit, у которого список staged-файлов есть всегда.
проверка "сверка пакета"  bash -c 'git -c core.quotepath=false diff --cached --name-only | python3 scripts/compare-with-package.py'
# Что обходить не надо — из конфига (GATES_SKIP_PATHS): каталог продукта,
# вшитый в ворота харнеса, на чужом проекте не исключил бы ничего, зато
# гейт полез бы в чужие зависимости (разбор кода 11.09.2026).
SKIP_ARGS=""
for SKIP_PATH in ${GATES_SKIP_PATHS:-./.git/*}; do
    SKIP_ARGS="$SKIP_ARGS -not -path $SKIP_PATH"
done
# Красный судья под xargs даёт 123, а предпроверка очереди вердиктом считает только 0 и 1.
проверка "кириллица"      bash -c 'find . -name "*.sh" '"$SKIP_ARGS"' -print0 | xargs -0 python3 scripts/check-cyrillic-in-names.py || exit 1'
проверка "секрет в логах" python3 scripts/check-secret-in-logs.py
проверка "секрет в логах: самотест" python3 scripts/check-secret-in-logs.py --selftest
проверка "секрет в логах: ключи" python3 scripts/test_secret_in_logs_keys.py
проверка "секрет в логах: значение и транскрипты" python3 scripts/test_secret_in_logs_c11.py
проверка "маска журналов канала" python3 scripts/test_tg_journal_mask.py
# Журналы харнеса: писатели и демоны (G1), реестр ↔ код (G2), диск → реестр (G2),
# потеря без разбора и тишина при работе сессии (G3).
проверка "журналы: писатели"   python3 scripts/check-event-writers.py
проверка "журналы: реестр"     python3 scripts/check-event-writers.py --registry
проверка "журналы: диск"       python3 scripts/check-event-writers.py --disk
проверка "журналы: потери"     python3 scripts/events.py lost --gate
проверка "журналы: слой копии" python3 scripts/test_copy_layer.py
# Обещание → носитель на ДЕРЕВЕ СБОРКИ (пакет на HEAD, в поезде — на срезе): судьи выше
# судят master, а копия получает пакет. Виды e и g — предупреждение, не красное: их дыры
# (проба test_status_widget.py без build-directions.py, harness/CLAUDE.md обещает
# scripts/rename-identifiers.py) — код, его чинит часть C правки С5 (дефекты копий).
# Вид c — тоже предупреждение, пока пакет не получил own-text-reads.yaml с записями
# publish.sh и пробы кнопки runner: ворота судят пакет ДО переноса, а запись приходит
# в пакет вместе с этой правкой (круг). После переноса вернуть строгость: убрать c.
проверка "носители обещаний" python3 scripts/check-promise-carriers.py --предупреждать ceg
проверка "носители обещаний: проба" python3 scripts/test_check_promise_carriers.py
# Имена НОВЫХ файлов кода — латиницей (задача владельца 11.09). Существующие
# 601 переводятся отдельной задачей: их переименование трогает прод.
проверка "имена файлов"   bash -c 'git -c core.quotepath=false diff --cached --name-only --diff-filter=AR | python3 scripts/check-file-names.py'
проверка "история в комментариях" python3 scripts/test_comment_history.py
проверка "долг кода" python3 scripts/test_code_debt.py
проверка "данные от своего места" python3 scripts/test_own_place.py
проверка "два корня" python3 scripts/test_roots.py
проверка "настройки копии" python3 scripts/test_live_config.py
# Присваивание из конвейера с grep под set -e: пустой grep роняет ВЕСЬ
# скрипт молча. Так умирал сторож сессий, когда fuser не показывал
# держателя лока — ни одной строки в лог, ротации нет (улика 11.09.2026).
проверка "падение под set -e" python3 scripts/check-failure-under-set-e.py
# Группа docker равна root: пока вызовы переводят на одну дорогу, новых прямых быть не должно.
проверка "дорога к docker" python3 scripts/check-docker-calls.py
проверка "дорога к docker: проба" python3 scripts/test_docker_calls.py
проверка "дверь ssh"      python3 scripts/test_ssh_door.py
# Часть без source — функции, которых у демона нет: обход упал бы на первом вызове.
проверка "части демонов"   python3 scripts/test_demon_parts.py
# Середина пайплайна: спека и её ревью у крупной задачи (первый пункт владельца
# 11.09). Уровень задачи — из замера индекса, а не из заявленного объёма.
проверка "пайплайн-гейт"  python3 scripts/check-pipeline.py
проверка "пайплайн по трейлеру" python3 scripts/test_pipeline_trailer_card.py
проверка "пайплайн: суд как у очереди" python3 scripts/test_pipeline_queue_parity.py
проверка "пайплайн: бумаги из дерева коммита" python3 scripts/test_check_pipeline_work_tree.py
проверка "пайплайн: бумаги по ссылке карточки" python3 scripts/test_pipeline_artifacts_by_pointer.py
# Дубль той же проверки ПО ИСТОРИИ задачи: pre-commit обходится одним
# `--no-verify`, и у пайплайна, в отличие от секретов, дубля не было вовсе
# (ревью спеки 23.09.2026). Здесь работа судится целиком по трейлерам
# «Dev-Map», то есть видна и та, что прошла мимо ворот.
проверка "пайплайн-история" python3 scripts/check-pipeline.py --по-истории
проверка "пайплайн-история: один проход" python3 scripts/test_pipeline_history_one_pass.py
проверка "пайплайн-история: один скан секретов" python3 scripts/test_pipeline_history_scan_once.py
проверка "пайплайн-история: не судит индекс" python3 scripts/test_pipeline_history_ignores_index.py
проверка "тесты до кода"  python3 scripts/check-tests-first.py
# Импорт ведёт в существующий модуль. Перевод имён 11.09 оставил 171 импорт
# указывать на исчезнувшее имя, и НИ ОДИН сторож этого не увидел: ruff судит
# имена, а не модули; тесты по правилу гоняются только перед выкатом.
проверка "импорты"        python3 scripts/check-imports.py
проверка "импорты-самотест" python3 scripts/check-imports.py --selftest
# Конфиг читают общим загрузчиком: голый source делает файл старше окружения,
# и любая проба играет на боевом (улика 12.09.2026 — смена модели в рабочей
# панели). Гейт судит всё дерево, самотест — девять путей.
проверка "загрузка конфига" python3 scripts/check-config-loading.py
проверка "загрузка-самотест" python3 scripts/check-config-loading.py --selftest
проверка "загрузчик конфига" bash scripts/lib/config.sh --selftest
проверка "корень установки" python3 scripts/check-install-root.py
проверка "метка-лимита"   python3 scripts/limit_mark.py --selftest
проверка "искатели-глав"  python3 scripts/check-unified-seekers.py
проверка "семена"         python3 scripts/check-seed-templates.py
проверка "семена-самотест" python3 scripts/check-seed-templates.py --selftest
проверка "подсказки семян и сторож" python3 scripts/test_seed_hints_obey_guard.py
проверка "искатели-самотест" python3 scripts/check-unified-seekers.py --selftest
проверка "сторож паузы" python3 scripts/hooks/pause_guard.py --selftest
проверка "корень-самотест" python3 scripts/check-install-root.py --selftest
# Функция оболочки, званная выше своего определения, печатает одну строку в
# stderr и возвращает ПУСТО: отказ выглядит как «данных нет». Так в стартовом
# отчёте месяц было пустым поле «последний коммит» (улика 12.09.2026).
проверка "функция до определения" python3 scripts/check-function-before-definition.py
проверка "функция-самотест" python3 scripts/check-function-before-definition.py --selftest
# Расписания и юниты зовут файлы проекта, а живут в /etc — репозиторные гейты
# их не видят. 11.09 переименование scripts/fonovaya-cel.sh оставило пять
# ночных целей продукта в cron звать исчезнувшее имя.
# Внешняя поверхность = слушатели ПЛЮС прокси: панель слушает 127.0.0.1:8787, и
# мера «кто слушает 0.0.0.0» её не видела, хотя nginx отдаёт её в мир. Плюс
# разбор Host: без default_server на порту отвечает первый блок по алфавиту.
# Объявленное наружу задаётся ключом EXTERNAL_SURFACE_DECLARED — данными.
проверка "внешняя поверхность" python3 scripts/check-external-surface.py
проверка "поверхность-самотест" python3 scripts/check-external-surface.py --selftest
проверка "внешние вызовы" python3 scripts/check-external-callers.py
# Ручки панели: каждая что-то делает и делает, когда обещано. Улики ревью
# спеки панели 11.09: ручка, которую никто не читает, и ручка, обещающая
# «сразу» при чтении раз в десять минут, — обман владельца, невидимый глазами.
проверка "прополка указаний" python3 scripts/weed-the-orders.py --selftest
проверка "метки указаний" python3 scripts/test_orders_markers.py
проверка "тон панели"     python3 scripts/check-panel-tone.py
проверка "тон-самотест"   python3 scripts/check-panel-tone.py --selftest
проверка "переключатели"  python3 scripts/check-switches.py
проверка "переключатели-самотест" python3 scripts/check-switches.py --selftest
проверка "выкат: сторож и выключатель" python3 scripts/test_deploy_guard_enabled.py
проверка "шаги пайплайна: зависимости" python3 scripts/test_pipeline_step_dependencies.py
проверка "шаги пайплайна: читатели" python3 scripts/test_step_readers.py
проверка "шаги пайплайна: бумага по ссылке" python3 scripts/test_pipeline_artifacts_by_pointer.py
проверка "выключатели: выкат и фоновые" python3 scripts/test_switches_deploy_background.py
проверка "тесты-сначала: шаг выключен" python3 scripts/test_tests_first_step_off.py
проверка "запись уровней шагов" python3 scripts/test_write_step_levels.py
# Механика записи с панели (копия, права, хозяин, подъём через sudo, атомарная
# подмена) — общая у трёх писателей; её больные случаи живут здесь.
проверка "писатель панели" python3 scripts/lib/panel_writer.py --selftest
# Единственный писатель настроек: узкий вход вместо прав root у панели.
проверка "писатель настроек" python3 scripts/test_write_key.py
# Служба панели: вход через канал и защита от чужих запросов.
проверка "вход панели"    python3 harness/panel/test_login.py
проверка "служба панели"  python3 harness/panel/test_server.py
проверка "безопасность панели" python3 harness/panel/test_panel_security.py
проверка "новый вид панели" python3 harness/panel/test_new_view.py
проверка "данные и кнопки нового вида" python3 harness/panel/test_view_data.py
проверка "замер второго сервера" python3 scripts/test_second_server_load.py
проверка "история нагрузки" python3 scripts/test_load_history.py
проверка "диспетчер задач панели" python3 harness/panel/test_task_manager.py
проверка "экран токенов" python3 harness/panel/test_token_spend.py
проверка "свод расхода токенов" python3 scripts/test_token_totals.py
проверка "экран агентов панели" python3 scripts/test_agents_screen.py
проверка "запасная копия ключа" python3 harness/panel/test_release_key_copy.py
проверка "подтверждение панели" python3 harness/panel/test_confirmation.py
проверка "витрина панели"  python3 harness/panel/test_state.py
проверка "снимок доски"   python3 scripts/test_build_board.py
проверка "память доски"   python3 scripts/test_board_memory.py
проверка "живая карта: сборщик" python3 scripts/test_live_map.py
проверка "очередь по статусам" python3 scripts/test_work_queue.py
проверка "очередь: ждёт внешнего" python3 scripts/test_work_queue_external_wait.py
проверка "очередь по плану" python3 scripts/test_work_queue_plan.py
проверка "очередь по важности" python3 scripts/test_queue_importance.py
проверка "доска панели"   python3 harness/panel/test_task_board.py
проверка "живая карта: страница" python3 harness/panel/test_live_map_page.py
проверка "живая карта: вход Telegram" python3 harness/panel/test_tg_web_app.py
проверка "живая карта: рисунок" node harness/panel/test_live_map_js.js
проверка "ветки и выпуски: сборка" python3 scripts/test_branch_flow.py
проверка "ветки и выпуски: план" python3 scripts/test_branch_flow_plan.py
проверка "ветки и выпуски: путь задачи" python3 scripts/test_task_path.py
проверка "экран «Сейчас»: сеть проектов" python3 scripts/test_branch_flow_scene.py
проверка "ветки и выпуски: рисунок" node harness/panel/test_live_map_flow_js.js
проверка "приём комментариев" python3 scripts/test_comments_intake.py
проверка "шаги пайплайна" python3 scripts/test_write_step.py
проверка "судья безопасности" python3 scripts/test_security_gate.py
проверка "печать скила" python3 scripts/hooks/test_artifact_seal.py
проверка "носители шагов" python3 scripts/test_step_carriers.py
проверка "докер-уборка" python3 scripts/test_docker_sweep.py
проверка "правка памяти" python3 scripts/test_write_memory.py
# Описание устройства стареет быстрее всего; сверка двусторонняя: и механизм без описания, и наоборот.
проверка "обновление"     python3 scripts/test_update.py
проверка "обновление: свои коммиты" python3 scripts/test_update_own_commits.py
проверка "обновление: откат укладки" python3 scripts/test_update_layout_rollback.py
проверка "обновление: суд до постановки" python3 scripts/test_update_release_dir.py
проверка "обновление: вопрос о прежних файлах" python3 scripts/test_update_stale_question.py
проверка "обновление: пара файлов" python3 scripts/test_update_kept_file_pair.py
проверка "обновление: патч правок копии" python3 scripts/test_copy_edit_patch.py
проверка "обновление: мусор прогона" python3 scripts/test_update_run_litter.py
проверка "обновление: коммит укладки" python3 scripts/test_update_layout_commit.py
проверка "обновление: коммит укладки без имени git" python3 scripts/test_layout_commit_identity.py
проверка "обновление: докоммит отката" python3 scripts/test_finish_rollback.py
проверка "обновление: коммит укладки судит секреты" bash scripts/test_pre_commit_layout_commit.sh
проверка "обновление: основа по sha" python3 scripts/test_update_base_by_sha.py
проверка "обновление: набор S после и хвост" python3 scripts/test_update_after_s_tail.py
проверка "неполная история" python3 scripts/test_update_shallow_history.py
проверка "подписанный выпуск" python3 scripts/test_release_signature.py
проверка "опись папки версии" python3 scripts/test_release_inventory.py
проверка "права в выпуске" python3 scripts/test_release_rights.py
проверка "папка версии: переключение и переезд" python3 scripts/test_switch_release.py
проверка "ворота копии: проверки проекта" python3 scripts/test_gates_project.py
проверка "страницы Releases" python3 scripts/test_release_page.py
проверка "ключ выпуска встаёт на копию" python3 scripts/test_release_key_pin.py
проверка "запертая ключом копия отпирается" python3 scripts/test_release_key_locked_copy.py
проверка "обновление новой версией" python3 scripts/test_update_relaunch.py
проверка "разбор обновлений сервера" python3 scripts/test_update_impact.py
проверка "откат: harness.conf" python3 scripts/test_update_rollback_conf.py
проверка "набор S из данных выпуска" python3 scripts/test_update_set_s_from_updater.py
проверка "опись и своё копии" python3 scripts/test_layout_keeps_copy_own.py
проверка "доустановка"    python3 scripts/test_install_new.py
проверка "сторож обновлений целиком" python3 scripts/test_update_watch.py
проверка "исход одним судьёй" python3 scripts/test_map_from_message_outcome.py
проверка "«не работает» — работа" python3 scripts/test_map_from_message_not_work.py
проверка "разбор сообщений" python3 scripts/test_map_from_message_intake.py
# Тревоги сторожей: писатель карточек, его форма в приёмке, гейт писателей карты,
# донос в sentinel и общий писатель lib/cards.py.
проверка "писатель тревог"  python3 scripts/test_alert_task.py
# Писатель стоп-линии: красная ночных ворот — своя карточка master-red: с виновником.
проверка "стоп-линия"       python3 scripts/test_stop_line.py
проверка "форма --is-green" python3 scripts/test_acceptance_is_green.py
проверка "приёмка одной карточки" python3 scripts/test_acceptance_one_task.py
проверка "приёмка: перенос в архив" python3 scripts/test_acceptance_watch_transfer.py
проверка "приёмка и лок карты" python3 scripts/test_acceptance_map_lock.py
проверка "копия карты у агента" python3 scripts/test_agent_map_copy.py
проверка "мутации до принятия" python3 scripts/test_mutations_before_accept.py
проверка "писатели карты в библиотеке" python3 scripts/test_map_writers_library.py
проверка "снятие из карты"  python3 scripts/test_archive_map.py
проверка "дубли в карте"  python3 scripts/test_weed_duplicates.py
проверка "донос тревог sentinel" python3 scripts/test_sentinel_drain.py
проверка "sentinel: журналы root" python3 scripts/test_sentinel_root_logs.py
проверка "sentinel: возраст копии" python3 scripts/test_backup_age.py
проверка "сторож меток: стенд" python3 scripts/test_heartbeat_watch_alerts.py
проверка "сторож меток: только падения" python3 scripts/test_heartbeat_watch_failures.py
проверка "писатель карты lib" python3 scripts/test_cards_lib.py
# Писатель карты коммитит свои карточки сам: незакоммиченная карта в основном дереве
# отказывала очереди слияния у всех помощников (код 4).
проверка "писатель карты: коммит" python3 scripts/test_map_writer_commits.py
# Ежемесячная ревизия: данные (области и пороги) и порции с курсором.
# Область с маской, под которую не попадает ни один файл, читала бы пустоту и
# отчитывалась «находок нет»; без курсора каждый месяц читались бы те же 15 %.
проверка "конфиг ревизии"  python3 scripts/test_revision_config.py
проверка "порции ревизии"  python3 scripts/test_revision_batches.py
проверка "сверка находок" python3 scripts/test_revision_findings.py
# Самотест САМОГО демона ревизии. Три пробы выше судят части (конфиг, порции,
# сверку находок), а прогон целиком не судил никто — и он краснел восемь суток
# семью путями из десяти, потому что жил за флагом «--всё», который никто не
# запускает по расписанию.
проверка "ревизия-самотест" bash harness/demons/project-revision.sh --selftest
проверка "устройство"     python3 scripts/check-registry.py
# Место механизма и карточки в реестре частей судит свой сторож (значение поля
# `элемент`); присутствие поля — «устройство» по паспорту.
проверка "архитектура" python3 scripts/check-architecture.py
проверка "архитектура-самотест" python3 scripts/check-architecture.py --selftest
# Файл кода вне всех областей ревизии не читает ни один круг — молча. Замер
# 28.09.2026: таких было 6 из 199, среди них сборщик скилов.
проверка "области ревизии" python3 scripts/check-revision-coverage.py
проверка "области-самотест" python3 scripts/check-revision-coverage.py --selftest
проверка "устройство-самотест" python3 scripts/test_registry.py
# Сверка сроков присмотра: реестр против живого конфига сторожа. Без строки
# здесь механизм против молчаливого расхождения сам молчал бы — его не звал
# никто (ревью кода 13.09.2026, К-2).
# Зов модели без --strict-mcp-config отбирает канал у владельца. Сторож команд
# судит вызовы оболочки агента, а демона запускает cron — мимо него; 13.09.2026
# три демона ходили так ежедневно.
проверка "зов модели"     python3 scripts/check-model-call.py
проверка "сроки присмотра" python3 scripts/build-watch-periods.py --проверить
проверка "сроки-самотест"  python3 scripts/test_build_watch_periods.py
# Повод вместо часа: сроки таблицы `поводы:` против срока сторожа (потолок + предел + тик ≤ период × запас)
# и проба исполнителя, без которой проверка выше осталась бы без пробы.
проверка "поводы: инвариант сроков" python3 scripts/trigger-runner.py --проверить
проверка "поводы: исполнитель" python3 scripts/test_trigger_runner.py
# Вход по подписке имеет срок, и владелец о нём не знал (вопрос 11.09.2026).
# Сторож предупреждает ЗАРАНЕЕ: решение, требующее «чтобы кто-то помнил», —
# не решение. Значения токенов в вывод не попадают (проверено самотестом).
проверка "срок входа"      python3 scripts/check-login-expiry.py
# Харнес отдают другим людям: имя чужого продукта в его коде — и утечка, и
# поломка у того, чей продукт зовётся иначе (замер 12.09.2026 — 124 вхождения
# в 20 файлах; гейт импортов и гейт гигиены искали по вшитому имени).
проверка "харнес чист"     python3 scripts/check-harness-clean.py
# Таблица моделей обязана покрывать КАЖДЫЙ шаг пайплайна: шаг без своей модели
# молча уезжает в самое дешёвое. Проверка идёт на БОЕВЫХ файлах — самотест
# гонял её на синтетических, и дыру в живой таблице никто не увидел бы
# (находка ревью кода 12.09.2026).
проверка "модели под шаги"  python3 scripts/model-steps.py
проверка "пайплайн"        python3 scripts/pipeline.py --selftest
проверка "безопасность-самотест" python3 scripts/check-security.py --selftest
# Правила переписки (владелец 11.09.2026) держит сторож внутри tg_send.sh;
# здесь — его самотест, иначе сторож канала стоит без проверки.
проверка "переписка"       python3 scripts/check-channel-messages.py --selftest
проверка "карта"          bash scripts/pre-commit-gate.sh --selftest-devmap
проверка "схема карты"    python3 scripts/test_devmap_schema.py
проверка "поля писателей"  python3 scripts/test_devmap_writer_fields.py
проверка "потеря задач"   python3 scripts/check-map-keeps-tasks.py --selftest
# Замки публикации: их самотест не звал никто, и он молча падал — проба
# задавала настройки окружением, а скрипт перечитывал их из harness.conf.
# Поймано первой живой попыткой публикации 11.09.2026.
проверка "сборка-публичного" python3 scripts/build-public.py --selftest
проверка "сборка-в-секунду" python3 scripts/test_build_public_same_second.py
проверка "манифест-в-сборке" python3 scripts/test_build_public_self_manifest.py
проверка "чистота-самотест" python3 scripts/check-public-clean.py --selftest
проверка "карточки в сборке" python3 scripts/test_public_clean_map_ids.py
проверка "замок: имена копий сети" python3 scripts/test_public_clean_copy_names.py
проверка "журнал выпусков без имён копий" python3 scripts/test_version_changelog_copy_names.py
проверка "сборщик: имя копии целым словом" python3 scripts/test_build_public_copy_names_word.py
проверка "чистота: история одним проходом" python3 scripts/test_public_clean_history_one_pass.py
проверка "чистота: без конфига git и локали машины" python3 scripts/test_public_clean_host_git.py
проверка "карточки в коммите" python3 scripts/test_commit_map_ids.py
проверка "каталог следов из данных" python3 scripts/test_live_check_trace_dir.py
# Пробы, которых не звал никто: «население кода» 14.11.2026 — 8 без вызывающего
# и на HEAD, и на копии. Все зелёные, вместе около минуты.
проверка "сторож записи приказов" python3 scripts/hooks/test_orders_write_guard.py
проверка "сторож чтения секретов демонами" python3 scripts/hooks/test_demon_read_guard.py
проверка "сторож файлов харнеса у копии" python3 scripts/hooks/test_harness_files_guard.py
проверка "сторож секретов: файл раскладки без коммита" python3 scripts/hooks/test_secret_read_layout_trust.py
проверка "сторож записи в пакет из копии" python3 scripts/hooks/test_package_write_guard.py
проверка "сторож журналов-доказательств владельца" python3 scripts/hooks/test_owner_proof_write_guard.py
проверка "манифест эталона-проба" python3 scripts/test_check_self_manifest.py
проверка "сверка с пакетом-проба" python3 scripts/test_compare_with_package.py
проверка "обёртка коммита-проба" bash scripts/test_git_commit_locked.sh
проверка "обёртка: старый индекс" bash scripts/test_git_commit_stale_index.sh
проверка "приоритет релиза" python3 scripts/test_release_priority.py
проверка "чтение скила-проба" python3 scripts/test_security_skill_by_read.py
проверка "дверь отправки: самотест" bash scripts/tg_send.sh --selftest
проверка "коды двери отправки" bash scripts/test_tg_send_door_codes.sh
проверка "маршрут двери канала" bash scripts/test_tg_send_route.sh
проверка "цена отправки владельцу" python3 scripts/test_tg_send_price.py
проверка "статус словами с картой" bash scripts/test_tg_send_status_text.sh
проверка "разборщик отчётов" bash scripts/test_report_digest.sh
проверка "сводка картинкой" python3 scripts/test_digest_picture.py
проверка "виды канала" python3 scripts/lib/channel_kinds.py --selftest
проверка "счёт повторов починки" bash scripts/lib/repeat_alarm.sh --selftest
проверка "эталон обновления" python3 scripts/test_update_etalon_text.py
# Пробы боевых путей, которых не звал никто («население кода» 19.11.2026): строка аккаунта,
# файл истории захода мутаций, судья служебных путей. Все на своих стендах, вместе секунды.
проверка "строка аккаунта-проба" python3 scripts/test_accounts_now.py
проверка "история мутаций-проба" python3 scripts/test_mutations_history_read.py
проверка "судья служебных путей-проба" python3 scripts/test_service_only_diff.py
проверка "quotepath"      python3 scripts/check-quotepath-flag.py
# Расширения ставит код, а не человек слэш-командой: список жил текстом скила
# со слэш-формами и простоял месяц с нулём установок (замер 12.09.2026).
проверка "расширения"     python3 scripts/check-extensions.py
# CLAUDE.md пакета собирается из данных: правка руками уедет при следующей
# сборке, а до неё файл врёт о том, чем держится каждый инвариант.
проверка "claude.md"      python3 scripts/build-claude-md.py --проверить
# Карточки помощников собираются из ролей и политики: правка руками или роль без
# пересборки — красный, иначе помощник стартует с устаревшей личностью (хук его отвергнет).
проверка "карточки"       python3 scripts/self-prompt.py --карточки --проверить
# Скил — копия куска главы, а генератор зовут КОМАНДОЙ: поправил главу, забыл
# перегенерировать — агент работает по устаревшему правилу и уверен, что прав.
# Вопрос владельца 12.09.2026 про генерацию скилов вскрыл, что сверки не было.
проверка "скилы"          python3 harness/BUILD-SKILLS.py --сверить
проверка "скилы-самотест" python3 scripts/test_skills_build.py
# Живая проверка скила ждёт файл из skill-artifacts.yaml; скил, чья глава этот
# файл не называет, не оставит его никогда.
проверка "файл скила"     python3 scripts/test_skill_names_its_artifact.py
# Уровень вызова помощников: владелец выбирает его ключом AGENT_LEVEL, а
# опечатка в нём не должна выглядеть как обычный уровень (12.09.2026).
проверка "уровень агентов" python3 scripts/test_agent_level.py
# Помощник случаев самотеста: сломанный в «всегда ок», он зеленит всех своих.
проверка "случай самотеста" bash scripts/test_selftest_cases.sh
# Общие модули проб: сломанный стенд или помощник зеленит или роняет всех своих разом.
проверка "стенд-самотест" python3 scripts/lib/stand.py --selftest
проверка "строка журнала-самотест" bash scripts/lib/say.sh --selftest
проверка "помощники проб-самотест" bash scripts/lib/test_helpers.sh --selftest
# Доска состояния: запись с истёкшим сроком не должна выдаваться за правду.
проверка "доска"          python3 scripts/test_board.py
проверка "лимит-журнал"   python3 scripts/limit-in-log.py --selftest
проверка "лимит-сторож"   bash scripts/test_limit_watch.sh
проверка "тишина-лимита"  bash scripts/test_limit_silence.sh
проверка "хеш-деревья"    bash scripts/test_tg_send_commit_trees.sh
проверка "статус-формат"  python3 scripts/test_status_report.py
проверка "дверь-сторожа"  bash scripts/test_warden_channel_door.sh
# Смена сессии без написанной передачи невозможна (владелец 18.10.2026).
проверка "дверь-ротации"  bash scripts/test_warden_handover_gate.sh
# Важный шаг делается моделью из таблицы, а не какой случилась (владелец 18.10).
проверка "модель-шага"    python3 scripts/hooks/test_model_guard.py
# Потолок помощников на задачу по уровню глубины (pipeline.yaml → помощники).
проверка "потолок-помощников" python3 scripts/hooks/test_agent_budget_guard.py
# Прежние пределы, снятые по указаниям владельца, не вернулись ни сюда, ни в пакет.
проверка "снятые пределы" python3 scripts/test_owner_order_values.py
проверка "конец-помощника"   python3 scripts/hooks/test_agent_finish_log.py
# Заявка помощника на файл и предупреждение о чужой (FILE_CLAIM_* в harness.conf).
проверка "заявка-на-файл" python3 scripts/hooks/test_file_claim_guard.py
проверка "роли помощников" python3 scripts/hooks/test_lead_role_guard.py
# Смена ищет данные помощником, а не сама (владелец 04.12.2026).
проверка "сторож поиска"   python3 scripts/hooks/test_search_guard.py
# План запуска помощников: код решает роль и число исполнителей (правила вложенности, 30.10.2026).
проверка "план запуска"   python3 scripts/test_launch_plan.py
проверка "сторож плана"   python3 scripts/hooks/test_launch_plan_guard.py
проверка "поле главы"     python3 scripts/test_nesting_chapter_field.py
проверка "метка части"    python3 scripts/hooks/test_agent_budget_part_label.py
проверка "носитель-хуков" python3 scripts/test_live_check_hook.py
проверка "носитель-входящих" python3 scripts/test_live_check_inbox.py
проверка "отправители"    python3 scripts/check-owner-senders.py
проверка "отправители-сам" python3 scripts/check-owner-senders.py --selftest
# Остатки в пакете и ключи образца конфига: оба гейта судят дерево, а не пробу.
проверка "остатки пакета" python3 scripts/check-package-leftovers.py
проверка "ключи образца"  python3 scripts/check-sample-config-keys.py
проверка "память-в-гит"   bash scripts/test_memory_commit.sh
# Все писатели в панель идут одной дверью под общим локом: иначе тексты склеиваются до Enter.
проверка "лок панели"      bash scripts/test_pane_lock_instant.sh
проверка "метки доставки"  bash scripts/test_delivery_marks.sh
проверка "голос отдельным обработчиком"  bash scripts/test_voice_worker.sh
проверка "расшифровка голоса"  bash scripts/test_transcribe_voice.sh
проверка "модель голосовых"  python3 scripts/test_speech_engine.py
# Каждое принятое сообщение имеет конечную метку; «принял» не держит цикл приёма.
проверка "след доставки (проба)"  bash scripts/test_delivery_trace.sh
проверка "след доставки"  python3 scripts/delivery-latency.py --след --ворота
# Приём канала не должен вставать от зависшего tmux и сторож обязан это видеть.
проверка "приём-зависание" bash scripts/test_dispatcher_hang.sh
проверка "сторож приёма"   bash scripts/test_dispatcher_stall_watch.sh
# Побочные проверки круга приёма — по таймеру DISPATCH_SIDE_EVERY_S, не на каждом обороте
# getUpdates: 14.12 служба ела 2,54 ядра вхолостую.
проверка "приём: побочные проверки по таймеру" bash scripts/test_dispatcher_side_checks.sh
# Код 4 канала (отказ правил) у демонов с повтором — одно событие, не залп одного текста.
проверка "код 4 канала — не повтор"   bash scripts/test_channel_callers_code4.sh
# Ручка «слать сразу» (PANE_SEND_NOW): аккорд только после успешного толчка и
# только при ключе 1, прочитанном в момент толчка; в панели она видна и пишется.
проверка "толчок-сразу"    bash scripts/test_pane_send_now.sh
проверка "дверь толчка: пауза, ротация, лимит"    bash scripts/test_pane_door_pause.sh
проверка "ручка-сразу"     python3 harness/panel/test_send_now_switch.py
# У факта один судья: кто о факте говорит — тот его и спрашивает. Гейт написан
# под три ночных отказа 12.09.2026, у которых был один корень.
проверка "признаки"       python3 scripts/check-signals.py
проверка "признаки-сам"   python3 scripts/test_signals.py
# Настройки панели: пути читаются при обращении, а не при запуске службы.
проверка "настройки панели" python3 harness/panel/test_settings.py
# Кнопки в меню бота: меню живёт на стороне Telegram, его может затереть.
проверка "команды бота"   python3 scripts/test_bot_commands.py
проверка "меню /puls"     bash scripts/test_puls_menu.sh
проверка "расширения-сам" python3 scripts/check-extensions.py --selftest
проверка "публикация"     bash scripts/publish.sh --selftest
проверка "витрина-статусы" python3 scripts/vitrina_status.py --selftest
# Две проверки, написанные 12.09.2026, не звал НИКТО — ни ворота, ни pre-commit
# (ревью кода, №8). Проверка, которую не запускают, не сторожит.
проверка "данные сборки"  python3 scripts/test_public_build.py
проверка "карантин установки" python3 scripts/test_quarantine_install_data.py
проверка "живые настройки" python3 scripts/test_live_settings.py
проверка "строки игнора проекта" python3 scripts/test_ignore_lines.py
# Живая проверка механизмов (его задание 15.10): обёртка следа и разрез по
# классам. Без вызова из ворот пробы не сторожат ничего.
проверка "обёртка живой проверки" bash scripts/test_live_check_sh.sh
проверка "классы живой проверки"  python3 scripts/test_live_check_classes.py
проверка "след живой проверки"   python3 scripts/test_live_check_trace.py
проверка "тексты мутаций"        bash scripts/test_probe_mutations.sh
проверка "больная половина"      python3 scripts/test_live_check_sick.py
проверка "живая проверка демонов" python3 scripts/test_live_check_daemon.py
проверка "живая проверка скилов" python3 scripts/test_live_check_skill.py
проверка "живой вызов C2"        python3 scripts/test_live_check_tool.py
# Сверка текстов — в ОБЫЧНОМ прогоне, а не за флагом --всё: мутация с
# отставшим текстом не краснеет и не жалуется, и круг правок оставляет её
# позади незамеченной (13.10.2026 — десять из 78).
проверка "мутации стоят"         bash scripts/mutation-probe.sh --сверить-тексты
# Новая проба без записи мутаций: оба прибора выше судят только строки, которые
# в данных ЕСТЬ, и молчали о четырёх файлах проб (замер 27.10.2026).
проверка "пробы без мутаций"     python3 scripts/check-probe-mutations.py
проверка "проба ворот мутаций"   python3 scripts/test_check_probe_mutations.py
# Очередь пачек мутаций: паспорт говорит «на воротах», а вызова не было — «кто зовёт» красный.
проверка "очередь пачек"         python3 scripts/test_batch_queue.py
проверка "события: проба записи" python3 scripts/test_events_lib.py
проверка "события: проба разбора" python3 scripts/test_events_cli.py
проверка "события: проба ворот" python3 scripts/test_events_gates.py
# Догоняние публичной ветки: пока тот же общий гит правят две машины владельца,
# расхождение повторяется, и переносить его правки руками — терять их молча.
проверка "догоняние публичной" python3 scripts/catch-up-public.py --selftest
проверка "юнит панели"    bash scripts/panel-unit.sh --selftest
# Рубеж панели: код опирается на конфиг nginx в четырёх местах, а самого
# конфига не было ни в репозитории, ни в пакете. Живая улика 13.09.2026 —
# панель отвечала на ЛЮБОЙ Host, потому что default_server не объявлял никто.
# Скрипты ПАКЕТА судятся отдельно: они лежат в другом дереве со своим git, и
# pre-commit проекта их не видит. 13.09.2026 кириллическое имя переменной в
# USTANOVIT.sh уронило живой прогон установки — гейт молчал, потому что смотрел
# не туда.
проверка "кириллица-пакет" python3 scripts/check-cyrillic-in-names.py --пакет
проверка "вызов модели" python3 scripts/check-daemon-calls-model.py
проверка "вызов-самотест" python3 scripts/check-daemon-calls-model.py --selftest
проверка "обёртка демона" bash scripts/test_claude_demon.sh
проверка "обёртка демона: поток" bash scripts/test_demon_stream_json.sh
проверка "установка панели" python3 scripts/test_panel_install.py
проверка "установка-самотест" python3 scripts/test_panel_install.py --selftest
проверка "рубеж панели"   python3 scripts/check-panel-boundary.py
проверка "рубеж-самотест" python3 scripts/check-panel-boundary.py --selftest
проверка "сборщик рубежа" bash scripts/nginx-panel.sh --selftest
# Панель работает под своим пользователем: файл, который она показывает, но не
# может прочитать, даёт владельцу «нет данных» при живом и свежем файле.
проверка "права панели"   python3 scripts/check-panel-permissions.py
# Команда, напечатанная человеку, обязана вести к существующему файлу: после
# переименования каталогов семь документов звали scripts/возможность.sh —
# поймано живым прогоном установки в чистом контейнере.
проверка "команды в док."  python3 scripts/check-commands-in-docs.py
проверка "команды-самотест" python3 scripts/check-commands-in-docs.py --selftest
проверка "права-самотест" python3 scripts/check-panel-permissions.py --selftest
# Признак согласия владельца — сторож И-2 и полуавтомата: «делай деплой, да»
# не должно разрешать отправку, «выкат после 3 этапа» — не согласие вовсе.
проверка "согласие"       python3 scripts/test_deploy_guard_consent.py
# У пишущего пути обязан быть хозяин и потолок: «мусор» — один дефект, а не
# семь разных уборок (замечание владельца П-3).
проверка "удержание"      python3 scripts/check-retention.py
# Предложения ревизии памяти обязаны разбираться, а не копиться: демон без
# принуждения — половина механизма (замечание владельца П-5).
проверка "предложения"    python3 scripts/check-proposals.py
# Режим хакатон: пробы задачи идут в полных воротах; в быстрое подмножество
# (harness/config/gates-hackathon.yaml) они не входят.
проверка "хакатон" python3 scripts/test_hackathon.py
проверка "хакатон: коммит карты без трейлера" python3 scripts/test_devmap_commit_no_trailer.py
проверка "хакатон: карта" bash scripts/test_hackathon_map_gate.sh
проверка "хакатон: ворота" bash scripts/test_hackathon_gates.sh
проверка "хакатон: метка" bash scripts/test_hackathon_mark.sh
проверка "хакатон: ручка" python3 scripts/test_hackathon_switch.py
проверка "хакатон: меню" bash scripts/test_hackathon_menu.sh
проверка "маска секретов" bash scripts/test_check_secrets_mask.sh
проверка "секреты под маской" python3 scripts/test_security_secrets_masked.py
# Пачка «чистота и секреты» (опыт копии сети): режим --range как
# инструмент, гейт чистоты по прозвищам продукта, прозвище от установщика.
проверка "секреты по диапазону" bash scripts/test_check_secrets_range.sh
проверка "харнес чист: прозвища продукта" python3 scripts/test_harness_clean_aliases.py
проверка "установщик: прозвища продукта" bash scripts/test_installer_product_aliases.sh
# Пачка evo-deploy-door (находка копии сети): заготовка STACK_* из compose продукта.
проверка "заготовка STACK_* из compose" python3 scripts/test_stack_template.py
проверка "отчёт о неэффективных задачах" python3 scripts/test_task_efficiency.py
проверка "скорость: судья" python3 scripts/test_speed_mode.py
проверка "скорость: сторож" bash scripts/test_warden_speed.sh
проверка "скорость: диск и отказ" python3 scripts/test_speed_disk.py
проверка "сеть серверов: суд и дверь" python3 scripts/test_evolution_net.py
проверка "сеть серверов: опрос раз в минуту" python3 scripts/test_evolution_net_poll.py
проверка "сеть серверов: крючок письма" python3 scripts/test_evolution_net_hook.py

# Самотесты живут врозь от гейтов: они долгие, и на каждом коммите не нужны.
# Список явный — искать «кто понимает --selftest» грепом значило бы решать
# грепом, что именно проверяется; такое решение не читается и молча худеет.
#
# Проба восстановления — с 28.09.2026: её 20 проб были записаны в карточке
# задачи и в паспорте носителя, а гонять их не был обязан никто, то есть
# доказательство И-1 снова держалось на внимании (находка F-09 ревью Оси В).
#
# Приёмка и строитель проверок стоят здесь с 27.09.2026: их 26 проб не гонял
# НИКТО, а реестр при этом утверждал «проверяется: … путей» — утверждение без
# исполнителя ([[a-mechanism-that-needs-a-human-is-dead]], находка G-10 ревью).
if [ "${1:-}" = "--всё" ]; then
    REZHIM="всё"
    HEAVY_T0=$SECONDS
    echo "--- самотесты ---"
    for f in harness/demons/sentinel.sh harness/demons/session-warden.sh \
                harness/demons/backup.sh \
                harness/demons/acceptance-watch.sh \
                harness/demons/check-builder.sh harness/demons/panel-tunnel.sh \
                harness/demons/heartbeat-watch.sh harness/demons/task-closer.sh \
                harness/demons/memory-revision.sh \
                harness/demons/stack-watch.sh \
                harness/demons/update-watch.sh \
                harness/demons/nightly-mutations.sh \
                harness/demons/tokens-collector.sh scripts/tg-dispatcher.sh \
                scripts/start-agent.sh scripts/capability.sh \
                scripts/handover-check.sh scripts/check-secrets.sh \
                scripts/restore-probe.sh \
                scripts/model-for.sh; do
        # Демоны берут код из PROJECT_DIR (окружение старше паспорта): без
        # него их самотесты в прогоне по снимку гоняли бы живое дерево.
        PROJECT_DIR="$ROOT" проверка "$(basename "$f" .sh)" bash "$f" --selftest
    done
    # Свои механизмы копии: этот файл у копии только для чтения, и её самопроверок не звал никто.
    проверка "механизмы копии" python3 scripts/verify-mechanisms.py --слой-копии
    проверка "механизмы копии: слой виден воротам" python3 scripts/test_copy_mechanisms.py
    # Свежесть стека: замер и гейт реестра (Ф1); пробы сводки и демона идут через stack-watch.sh выше.
    проверка "свежесть стека" python3 scripts/stack_freshness.py --selftest
    # Обратный ход ревизии: у каждого правила — механизм, прибор и свежий след.
    # Строка без механизма важнее любой находки осмотра (замечание М-1).
    проверка "покрытие"       python3 scripts/invariant-coverage.py
    # Ф4 ревизии, класс 2: исход проверки решает механизм, а не окружение
    # хозяина. Гоняет каждую лёгкую проверку трижды — 9 минут на 126 проверок,
    # поэтому только здесь, за флагом --всё. Законное — данные
    # harness/config/host-independence.yaml.
    # Только у нашей установки (HOST_INDEPENDENCE_CHECK=1): копиям проверка
    # незачем. Блоком `if`, а не `&&` в строку: запись через && выпадает из
    # разбора СТРОКА_ПРОВЕРКИ, и данные прибора разошлись бы с воротами.
    # Второй круг гоняет только изменённое с метки — см. check-host-independence.py.
    if [ "${HOST_INDEPENDENCE_CHECK:-0}" = "1" ]; then
        проверка "хозяин машины"  python3 scripts/check-host-independence.py
    else
        gates_skip_by_key "хозяин машины"
    fi
    проверка "хозяин-самотест" python3 scripts/check-host-independence.py --selftest
    # Какой круг берёт прибор и что выключает ключ судит свой стенд, поэтому и у копий.
    проверка "хозяин-круг" python3 scripts/test_host_independence_scope.py
    # Ф5 ревизии: установка с нуля доказывается прогоном, а не памятью. Около
    # двух минут: поднимает свой контейнер, ставит харнес, судит по следам.
    проверка "установка с нуля" bash scripts/install-probe.sh
    проверка "установка-проба-самотест" bash scripts/install-probe.sh --selftest
    # Пул и кэш ворот: проба гонит свои стенды (около 40 с), полные ворота не трогает.
    проверка "ворота параллельно и с кэшем" python3 scripts/test_gates_parallel_cache.py
    проверка "ворота: пределы и вложенность" python3 scripts/test_gates_bounds.py
    # Автовходы кэша: свой стенд из семи проверок и пятнадцать прогонов ворот на нём.
    проверка "ворота: автовходы кэша" python3 scripts/test_gates_auto_inputs.py
    # Ставит из публичной сборки (в ней манифест слоя 1), а не из сырого пакета.
    проверка "установка ставит из сборки" python3 scripts/test_install_probe_built_tree.py
    # Живая проверка дозора позднего выхода: поднимает свою tmux-сессию,
    # убивает её и смотрит, поднял ли дозор преемника. Лежала среди демонов и
    # не запускалась никем (ревизия 10.09.2026).
    проверка "дозор выхода"   bash scripts/test_late_exit_watch.sh
    # Обвязка сторожа сессий целым прогоном на стенде: что из решений «работы
    # нет, смена у приглашения» доходит до канала и до панели. Поднимает свою
    # tmux-сессию, поэтому за флагом --всё, как дозор выхода.
    проверка "сторож у приглашения" bash scripts/test_warden_blocked_idle.sh
    # «Если пауза то пауза» (владелец 20.10): на паузе решение о ротации не
    # доходит до двери, явный --rotate-now идёт. Своя tmux-сессия — за --всё.
    проверка "пауза гасит ротацию" bash scripts/test_warden_pause_rotation.sh
    # Работа помощников — это работа (25.10.2026): судья, сторож целиком, дверь
    # канала и limit-watch на стенде. Своя tmux-сессия — за --всё.
    проверка "работа помощников" bash scripts/test_warden_subagent_work.sh
    # Лимит подписки держится — сторож в панель молчит (30.10.2026): единый судья
    # и сторож целиком на записанном хвосте транскрипта. Своя tmux-сессия — за --всё.
    проверка "тишина в лимите" bash scripts/test_warden_limit_silence.sh
    # Пульс сторожа слышен владельцу (03.11.2026): судья лимита не держит ложную метку,
    # сторож сам шлёт статус, «молчу» пишется в лог с причиной. Своя tmux-сессия — за --всё.
    проверка "пульс сторожа" bash scripts/test_warden_pulse.sh
    # Пульс не пинает смену, которой нечего сообщить: отпечаток состояния и
    # тревога метки конца хода. Своя tmux-сессия — за --всё.
    проверка "пульс без движения" bash scripts/test_warden_pulse_idle.sh
    # Сторож без транскриптов и журнал панели агента: свои tmux-сессии на стенде — за --всё.
    проверка "сторож без транскриптов" bash scripts/test_warden_no_transcripts.sh
    проверка "журнал панели агента" bash scripts/test_agent_pane_log.sh
    # Отказ подписки (403): сторож сам говорит владельцу; своя tmux-сессия — за --всё.
    проверка "отказ подписки" bash scripts/test_warden_access_refusal.sh
    # Уборка стендов проб диспетчера (04.11.2026): прерванная проба не оставляет
    # диспетчеров-сирот. Гоняет пять проб с настоящим диспетчером — минуты, за --всё.
    проверка "уборка стендов проб" bash scripts/test_probe_stand_sweep.sh
    # Третье состояние гейта (жёлтый, код 77) — механизм обкатки: без него
    # новый гейт обязан молчать, а краснящий зря — отключают.
    проверка "жёлтый в pre-commit" bash scripts/pre-commit-gate.sh --selftest-yellow
    проверка "жёлтый в pre-commit: боевой журнал цел" bash scripts/test_precommit_yellow_live_log.sh
    # Коммит судит снимок индекса, а не общее дерево: настоящие git commit на клоне. Обе половины
    # очередь берёт по задетым файлам (release-train.yaml → входы_проб_очереди), шардами. Полный прогон
    # ворот по расписанию на установке может быть выключен: другого судьи у хука коммита нет.
    проверка "коммит судит снимок индекса" bash scripts/test_pre_commit_snapshot.sh --узкие
    проверка "коммит судит снимок индекса: полный набор" bash scripts/test_pre_commit_snapshot.sh --полные
    проверка "жёлтый в воротах"    bash scripts/gates.sh --selftest
    # Секунды каждой проверки пишутся в gates-timing.jsonl: долгую видно
    # числом, а не догадкой. Проба гоняет ворота на стенде — за --всё.
    проверка "секунды проверок" python3 scripts/test_gates_timing.py
    # Прогон по снимку: правка живого дерева не меняет итог, снимок убирается.
    проверка "прогон по снимку" bash scripts/test_gates_snapshot.sh
    # Пять бумажных гейтов хука до коммита одним проходом: проба строит свой
    # репозиторий с текстом настоящего хука — за --всё.
    проверка "предварительная проверка коммита" python3 scripts/test_precheck.py
    # Слово владельца «да» тратится ПРОХОДОМ ворот, а выкат идёт дальше:
    # упади он на секретах или смоуке — согласие сгорело на действии, которого
    # не было. Проба поднимает свой стенд и судит состояние согласия.
    проверка "возврат согласия" bash scripts/test_deploy_consent_return.sh
    # Объявленный продукт выкатывается только через deploy.sh: отказ при пустой
    # секции STACK_*, тег и секреты по репозиторию продукта, откат при красном health.
    проверка "выкат продукта"   bash scripts/test_deploy_product.sh
    # Граница продукт/харнес: выкат продукта не судит и не пишет харнес (спека §5.4).
    проверка "граница выката"   bash scripts/test_deploy_boundary.sh
    # Пробы — на общем стенде (lib/probe_stand.sh); под меткой проб deploy.sh не пускает паспорт машины.
    проверка "стенд проб и ограда двери" bash scripts/test_probe_stand.sh
    проверка "образ выката и откат" bash scripts/test_deploy_artifact.sh
    # Откат — только на образ «был живым» (находка sample-35 10.12): запись после зелёного health
    # и смоука, откат читает её, сторож не даёт удалить этот образ.
    проверка "откат на образ «был живым»" bash scripts/test_deploy_live_digest.sh
    # Одна цепочка выката (спека §5.1): тесты продукта до лока и ворот, --проверка, потолки шагов
    # прода, отказ STACK_RUN_AS root. Разбор файла проверок и тестовый этап — две пробы к ней.
    проверка "этапы выката"     bash scripts/test_deploy_stages.sh
    # Живость под потолком и с фазой, подъём отката с живостью, сверка служб выката с compose
    # (письма копий sample-35 и sample-11 21–22.11): исправный выкат не виснет и не зовётся аварией.
    проверка "живость и службы выката" bash scripts/test_deploy_liveness.sh
    проверка "разбор файла проверок продукта" python3 scripts/test_server_checks_lib.py
    проверка "тестовый этап двери" bash scripts/test_door_checks.sh
    проверка "наборы двери разом" bash scripts/test_door_checks_parallel.sh
    # Код ветки против хоста двери: ссылки из контейнера, права, пределы из файла ветки — на настоящем docker.
    проверка "граница набора и хоста двери" bash scripts/test_door_checks_isolation.sh
    # С10-D: выкат ждёт свободы продукта (STACK_BUSY_CMD) и хоста до тега и дампа.
    проверка "занятость продукта и нагрузка хоста у выката" bash scripts/test_deploy_product_busy.sh
    # Части набора, флейк, память, диск и очередь двери — на настоящем docker; удалённый (API) режим — по той же логике.
    проверка "части набора двери" bash scripts/test_door_checks_parts.sh
    проверка "дверь через API"    bash scripts/test_door_checks_remote_api.sh
    # Наборы второго сервера — сразу и рядом с местными; первый красный любого вида снимает другой.
    проверка "одновременность наборов двери" bash scripts/test_door_checks_concurrent.sh
    проверка "ключ набора по его входам" bash scripts/test_door_checks_inputs.sh
    проверка "память зелёных шагов набора" bash scripts/test_door_checks_memo.sh
    проверка "предел набора по зависанию" bash scripts/test_door_checks_stall.sh
    # Случаи плагина идут при pytest: образ RETRY_IMAGE, python RETRY_PYTHON или хоста; нет — названы пропущенными.
    проверка "повтор упавших тестов" bash scripts/test_door_checks_retry.sh
    # Этапы D/I: скан образа до ворот, политика critical-fixable | warn, «скан не прочитан» не зелёное.
    проверка "скан образа при выкате" bash scripts/test_deploy_scan.sh
    проверка "разбор вывода сканера" python3 scripts/test_scan_verdict_lib.py
    # Дампы всех баз перед выкатом и права копий (опыт копии сети):
    # backup.sh --базы-в, umask 077, ротация перед-выкатом; проба восстановления
    # заливает в psql только дамп PostgreSQL.
    проверка "дампы баз и права копий" bash scripts/test_backup_dumps_into.sh
    # Создатель артефакта диска и его уборщик — одна маска из retention.yaml.
    проверка "реестр создателей артефактов диска" bash scripts/test_retention_creators.sh
    проверка "проба восстановления берёт дамп PostgreSQL" bash scripts/test_restore_probe_pick_dump.sh
    # База продукта в ночной копии при пустом BACKUP_DBS, двоичный дамп -Fc;
    # проба восстановления судит строки, а не таблицы.
    проверка "база продукта в ночной копии" bash scripts/test_backup_product_db.sh
    проверка "проба восстановления судит строки" bash scripts/test_restore_probe_row_check.sh
    # Пробы правок с соседней установки (18.10.2026): каждая судит свой механизм
    # на стенде, больной случай первым.
    проверка "дверь-демонов"    bash scripts/test_demon_channel_door.sh
    # Пять сторожей волны 1 заводят задачу модели и гасят её на зелёном; идёт ~4 минуты.
    проверка "сторожа-задачи"   bash scripts/test_watchers_wave2.sh
    # Семь сторожей волны 3 (приёмка, строитель, расширения, ревизия памяти,
    # здоровье, страж, сторож сессий) — то же; сторож сессий на своём tmux, ~6 минут.
    проверка "сторожа-задачи-3" bash scripts/test_watchers_wave3.sh
    # Предел ночного прогона: настоящий timeout на стенде, ~1 минута.
    проверка "ночной-предел"    bash scripts/test_nightly_gates_ceiling.sh
    # Правка ночного демона на ходу не роняет прогон; выход без итога назван, ~15 с.
    проверка "ночной-правка"    bash scripts/test_nightly_gates_live_edit.sh
    # Ночной по снимку: живое отдельно, писатель стоп-линии, сводная red без карточки; стенд, ~10 с.
    проверка "ночной: стоп-линия" bash scripts/test_nightly_gates_stop_line.sh
    проверка "недельный полный прогон" python3 scripts/test_weekly_gates.py
    # Пробный LOG_DIR под боевым — отказ, в боевом пусто; равен боевому — как прежде; стенд, секунды.
    проверка "ночной: LOG_DIR под боевым" bash scripts/test_nightly_gates_log_dir_under_live.sh
    # Мутации идут отдельным недельным запуском со своим пределом; проба на стенде, ~1 минута.
    проверка "ночные-мутации"  bash scripts/test_nightly_mutations.sh
    # Замок и очередь недельного прогона: флаг .want, ожидание, весть «не стартовал»; стенд, доли минуты.
    проверка "замок-мутаций"  bash scripts/test_nightly_mutations_lock.sh
    # Пределы самой пробы: таймаут запуска, мягкая остановка, выпавшие записи; настоящий прибор на стенде, ~10 с.
    проверка "пределы-мутаций"  bash scripts/test_mutation_probe_limits.sh
    проверка "тревога-диска"    python3 scripts/test_disk_report.py
    проверка "диск-полон"       python3 scripts/test_disk_chain.py
    проверка "опись-диска"      python3 scripts/test_disk_owners.py
    проверка "уборка /tmp"      python3 scripts/test_tmp_sweep.py
    проверка "уборка /var/tmp"  python3 scripts/test_persistent_tmp_sweep.py
    проверка "коммит карты"     bash scripts/test_devmap_selfheal.sh
    проверка "самопочинка: негодное закрытие не срывает коммит карты" python3 scripts/test_devmap_selfheal_closing.py
    проверка "stop-хук"         bash scripts/hooks/test_stop_reminder.sh
    проверка "ответ в канал"    bash scripts/hooks/test_channel_reply_guard.sh
    проверка "вид работы"       bash scripts/test_model_for.sh
    проверка "имена-задачи"     python3 scripts/test_check_file_names.py
    проверка "спутник отказов"  python3 scripts/test_inbox_digest.py
    проверка "дверь заплат пакета" python3 scripts/test_package_patch.py
    проверка "остатки-проба"    python3 scripts/test_package_leftovers.py
    проверка "ключи-проба"      python3 scripts/test_sample_config_keys.py
    проверка "голосовые"        bash scripts/test_install_voice.sh
    проверка "вердикт-согласия" python3 scripts/test_patterns_verdict.py
    проверка "одобрение-спеки"  python3 scripts/test_spec_approval_forms.py
    проверка "набор-памяти"     python3 scripts/test_memory_to_package.py
    проверка "отправители-ход"  python3 scripts/test_owner_senders.py
    проверка "сводка ресурсов"  python3 scripts/test_resource_report.py
    # Пробы, которых не звал никто: без строки здесь «кто зовёт» и «население кода»
    # краснят, а проба выглядит живой. Окно перезагрузки идёт ~8 минут, прочие — до 2,5.
    проверка "порог ревизии памяти" bash scripts/test_memory_revision_threshold.sh
    проверка "страж: решение"   python3 scripts/test_sentinel_resolve.py
    проверка "квитанции принял" bash scripts/test_ack_receipts.sh
    проверка "очередь ротации"  python3 scripts/hooks/test_rotation_queue_guard.py
    проверка "сторож: своё окружение" python3 scripts/hooks/test_guard_shell_env.py
    проверка "рестарт при помощниках" python3 scripts/hooks/test_guard_bash_restart_helpers.py
    проверка "окно перезагрузки" bash scripts/test_server_restart_window.sh
    проверка "ротация ждёт помощников" bash scripts/test_warden_rotation_waits_helpers.sh
    проверка "сторож: поезд стоит" bash scripts/test_warden_train_stall.sh
    проверка "сторож: ключи и справка" bash scripts/test_warden_keys.sh
    проверка "сторож: вопрос доживающей смены" python3 scripts/test_pane_question.py
    # Ротация с преемником, виджет статуса v2 и ведение карты: в реестре «в воротах»,
    # а строки здесь не было — «кто зовёт» краснел.
    проверка "преемник: сторож" bash scripts/test_rotation_successor_warden.sh
    проверка "переход при лимите" bash scripts/test_limit_switch_e2e.sh
    проверка "слепок смены" bash scripts/test_shift_snapshot.sh
    проверка "преемник: доводка" bash scripts/test_rotation_successor_finishing.sh
    проверка "преемник: стоп юнита" bash scripts/test_rotation_successor_unit_stop.sh
    проверка "преемник: guard_bash" python3 scripts/test_rotation_successor_guard_bash.py
    проверка "преемник: очередь" python3 scripts/test_rotation_successor_queue.py
    проверка "преемник: поручения прежних" python3 scripts/test_delegations.py
    проверка "преемник: скорость" python3 scripts/test_rotation_successor_speed.py
    проверка "преемник: обновление" python3 scripts/test_rotation_successor_update.py
    проверка "виджет статуса" python3 scripts/test_status_widget.py
    проверка "виджет статуса: без сирот" python3 scripts/test_widget_orphans.py
    проверка "статус картинкой по задачам" python3 scripts/test_status_picture.py
    проверка "ведение карты" python3 scripts/test_devmap_keeper.py
    проверка "упаковка git" python3 scripts/test_git_pack.py
    проверка "принудительный выход отвечает на диалог" bash scripts/test_warden_forced_exit_confirm.sh
    проверка "сервер поднялся"  python3 scripts/test_boot_check.py
    проверка "страж после перезагрузки" python3 scripts/test_sentinel_after_restart.py
    проверка "журналы реестра"  bash scripts/test_check_registry_logs.sh
    проверка "уборка диска-самотест" bash scripts/test_disk_cleanup_selftest.sh
    проверка "пауза копит"      bash scripts/test_dispatcher_pause_accumulate.sh
    проверка "замок живой проверки" python3 scripts/test_live_check_flock.py
    проверка "карта из сообщения" python3 scripts/test_map_from_message_chapter.py
    проверка "ночь сломана: гашение" bash scripts/test_nightly_gates_broken_resolve.sh
    проверка "пинок окна"       bash scripts/test_pane_kick_confirm.sh
    проверка "пинок в открытый вопрос" bash scripts/test_pane_question_guard.sh
    проверка "подтверждение модели" bash scripts/test_model_switch_question.sh
    проверка "лимит одним числом" bash scripts/test_warden_limit_one_number.sh
    # Паспорта этих проб обещают ворота: без строки здесь обещание пусто. Секунды
    # соло — от 1 до 180 (кнопка согласия), поэтому только за флагом --всё.
    проверка "библиотека-гейт"  python3 scripts/test_process_library_gate.py
    проверка "библиотека процессов-проба" python3 scripts/test_process_library.py
    проверка "сборка расписания" python3 scripts/test_build_system_jobs.py
    проверка "служба проверок"  python3 scripts/test_checks_service.py
    проверка "согласие кнопкой" python3 scripts/test_consent_button_only.py
    проверка "двери согласия"   python3 scripts/test_consent_doors.py
    проверка "слово владельца: носитель" python3 scripts/test_owner_word_carrier.py
    проверка "признаки просьбы" python3 scripts/test_consent_ask_signs.py
    проверка "полосы очереди"   python3 scripts/test_work_queue_lanes.py
    проверка "пачки очереди"    python3 scripts/test_work_queue_batches.py
    проверка "запас без общих файлов" python3 scripts/test_work_queue_disjoint.py
    проверка "страница процессов" python3 harness/panel/test_processes_page.py
    проверка "состояние процессов" python3 scripts/test_process_state.py
    проверка "сводка сторожа меток" python3 scripts/test_heartbeat_held_line.py
    проверка "след вне репозитория" python3 scripts/test_live_check_trace_outside_repo.py
    проверка "карта: три исхода" python3 scripts/test_map_from_message_three_outcomes.py
    проверка "карта: запасной путь" python3 scripts/test_map_from_message_fallback.py
    проверка "карта: место задачи" python3 scripts/test_map_from_message_element.py
    проверка "потолок разбора сообщений" python3 scripts/test_owner_message_ceiling.py
    проверка "области ревизии: пакет" python3 scripts/check-revision-coverage.py --пакет
    проверка "типовая копия-проба" python3 scripts/test_typical_copy.py
    проверка "типовая копия: мера стенда" python3 scripts/test_typical_copy_timing.py
    проверка "типовая копия: до достаточного" python3 scripts/test_typical_copy_short.py
    проверка "образец продукта-проба" python3 scripts/test_sample_product.py
    проверка "свои записи при закрытом слое" python3 scripts/test_layout_carry_own_refusal.py
    проверка "шаг мутаций"      python3 scripts/test_mutations_step.py
    проверка "показ диспетчера" python3 scripts/test_process_dispatcher_v2.py
    проверка "ревью спеки"      python3 scripts/test_spec_review.py
    проверка "суть спеки"       python3 scripts/test_spec_human_block.py
    проверка "актуальный RFC"   python3 scripts/test_standard_current.py
    проверка "фоновая обёртка"  bash scripts/test_run_background.sh
    проверка "режимы харнеса"   python3 scripts/test_harness_modes.py
    проверка "режим на панели"   python3 scripts/test_panel_mode.py
    проверка "один переключатель режима" python3 scripts/test_one_mode_switch.py
    проверка "скорость от режима харнеса" python3 scripts/test_speed_mode_by_harness_mode.py
    проверка "один переключатель на панели" python3 harness/panel/test_one_mode_switch_panel.py
    проверка "перенос режима на копиях" python3 scripts/test_update_mode_migration.py
    проверка "показ режима процессов"   python3 scripts/test_process_mode_view.py
    проверка "порт после смены" bash scripts/test_shift_leftover_port.sh
    проверка "порты стендов" python3 scripts/test_stand_local_port.py
    проверка "пинок сторожа"    bash scripts/test_warden_kick.sh
    проверка "начало сторожа"   bash scripts/test_warden_pane_flag.sh
    проверка "кнопка будит смену" python3 scripts/test_button_press_wakes_shift.py
    # Все на своих стендах; дольше всех диспетчер при выключенном харнесе (~40 с соло).
    проверка "диспетчер: харнес выключен" bash scripts/test_dispatcher_harness_off.sh
    проверка "один судья двух смен" python3 scripts/test_finishing_shift_judges.py
    проверка "тревога входа runner" python3 scripts/test_runner_entry_alarm.py
    проверка "два слоя runner" python3 scripts/test_runner_two_layers.py
    проверка "коробка runner" python3 scripts/test_runner_sandbox.py
    проверка "находка обновления: дверь сети" python3 scripts/test_update_finding_door.py
    проверка "обновление: новые ключи образца" python3 scripts/test_update_config_keys.py
    проверка "выключатель модуля" python3 scripts/test_module_switch.py
    проверка "хранилище ответов git" python3 scripts/test_git_store.py
    проверка "история задачи" python3 scripts/test_task_history.py
    проверка "режим в вести обновления" python3 scripts/test_update_mode_line.py
    проверка "обновление: обрыв постановки" python3 scripts/test_update_interrupted.py
    проверка "обновление: повтор красного" python3 scripts/test_update_retry_red.py
    проверка "секреты: значение, не имя" bash scripts/test_check_secrets_letters.sh
    проверка "секреты в логах: все env" python3 scripts/test_secret_in_logs_env_sources.py
    проверка "окно компакта агента" bash scripts/test_start_agent_window.sh
    for f in scripts/work-queue.py scripts/compare-with-package.py \
                scripts/download_attachment.py scripts/orders.py \
                scripts/check-cyrillic-in-names.py \
                scripts/check-failure-under-set-e.py \
                scripts/check-login-expiry.py \
                scripts/check-channel-messages.py \
                scripts/pipeline.py \
                scripts/check-file-names.py \
                scripts/check-pipeline.py \
                scripts/check-tests-first.py \
                scripts/attention-word.py scripts/check-harness-clean.py \
                scripts/acceptance.py; do
        проверка "$(basename "$f" .py)" python3 "$f" --selftest
    done
fi

gates_run_project_own
gates_wait_all
# Стена тяжёлой части: от входа в раздел --всё до конца ожидания пула (хвост лёгких из
# пула входит). Очередь берёт строку в «тяжёлых_с».
[ -n "${HEAVY_T0:-}" ] && echo "  секунды тяжёлой части: $((SECONDS - HEAVY_T0))"
gates_recheck_reds
YELLOW_TAIL=""
[ "$YELLOW" -gt 0 ] && YELLOW_TAIL=", жёлтых $YELLOW (обкатка)"
gates_dev_skipped_line
gates_except_skipped_line
gates_internal_skipped_line
gates_unrun_report
gates_save_reds
echo "=== итог: зелёных $GREEN, красных $RED$YELLOW_TAIL$(gates_flakes_tail) ==="
# Суд карантина (scripts/gates-quarantine.py): красные известных поломок под
# годной записью не краснят ворота, красны только новые и беды карантина.
# Нет файла или пуст список — суд молчит и отдаёт RED, как до карантина.
QUAR_OUT=$(python3 "$ROOT/scripts/gates-quarantine.py" \
    --карантин "$ROOT/harness/config/gates-quarantine.yaml" --карта "$ROOT/dev-map.yaml" \
    --журнал "${GATES_TIMING_DIR:-$LOG_DIR}/gates-timing.jsonl" --прогон "$GATES_RUN" --красных "$RED")
QUAR_RC=$?
# Код выборки: новые красные плюс не прогнанные имена (потолок 255, как у суда карантина).
QUAR_RC=$((QUAR_RC + GATES_UNRUN_N)); [ "$QUAR_RC" -gt 255 ] && QUAR_RC=255
[ -n "$QUAR_OUT" ] && printf '%s\n' "$QUAR_OUT"
QUAR_NEW=$RED; QUAR_HELD=0
QUAR_LINE=$(printf '%s\n' "$QUAR_OUT" | grep '^=== карантин' | tail -1)
if [ -n "$QUAR_LINE" ]; then
    QUAR_NEW=$(printf '%s' "$QUAR_LINE" | sed -n 's/.*новых красных \([0-9]\+\).*/\1/p')
    QUAR_HELD=$(printf '%s' "$QUAR_LINE" | sed -n 's/.*в карантине \([0-9]\+\),.*/\1/p')
fi
# Итог — строкой в журнал: витрина панели показывает владельцу, когда ворота
# гонялись в последний раз и чем кончились. Без этой строки она честно говорит
# «нет данных», но владелец так и не видит состояния проверок (находка I6
# ревью спеки панели). Отказ записи не роняет ворота: журнал — наблюдение.
# Режим — в записи, иначе полный прогон и обычный в журнале НЕОТЛИЧИМЫ:
# 28.09.2026 приёмка не смогла судить карточку, требующую «--всё», по следу
# ворот именно поэтому ([[freshness-by-mtime-is-false]] того же класса —
# след есть, а сказать по нему нечего).
# «прогон» связывает итог с проверками того же прогона по id, а не по зазору
# времени: хвост --всё после последней проверки бывает дольше 5 минут.
# Выборка — свой режим: её «красных 0» не годится за итог полного прогона.
[ -n "$ONLY_CHECKS" ] && REZHIM="выборка"
printf '{"ts":"%s","режим":"%s","зелёных":%s,"красных":%s,"новых":%s,"в_карантине":%s,"флейков":%s,"sha":"%s","чисто":%s,"код":%s,"прогон":"%s"}\n' \
    "$(date -Is)" "$REZHIM" "$GREEN" "$RED" "${QUAR_NEW:-$RED}" "${QUAR_HELD:-0}" "$FLAKES" "$GATES_SHA" "$(gates_clean_at_end)" "$QUAR_RC" "$GATES_RUN" \
    >> "$ITOG_LOG" 2>/dev/null || true
exit "$QUAR_RC"
