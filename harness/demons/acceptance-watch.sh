#!/usr/bin/env bash
#
# acceptance-watch.sh — приёмку задач делает механизм, а не список для владельца.
#
# Владелец 11.09.2026: «Нужен механизм фильтрации <…> там где большая
# уверенность, проверено тобой конкретно что точно работает, то там сам
# закрывай проверку»; «Я не хочу лично все проверять, в этом и смысл, надо
# только то, чего машина проверить не может».
#
# Модель здесь НЕ ЗОВЁТСЯ. Прогон команд из поля `проверка:` — работа скрипта
# (находка C6 ревью спеки: у харнеса нет способа поднять второго агента, а
# заводить его ради запуска команд — лишняя цена и лишний риск). Агент нужен
# только строителю проверок, и это отдельный демон.
#
# Что делает: зовёт acceptance.py --применить, кладёт отчёт в docs/приёмка/ и
# шлёт владельцу ЧИСЛА — закрыто, провалилось, доказать нечем, и отдельно —
# сколько задач ждут ЛИЧНО его. Ничего не чинит.
#
# Запуск: cron. Служебное: --selftest, --сухой (посчитать, ничего не менять).
set -uo pipefail

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/channel_send.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-$(konf_koren)/install.conf}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit

PROJECT_DIR="${PROJECT_DIR:?пуст PROJECT_DIR — не прочитан паспорт установки}"
OTCHET_DIR="$PROJECT_DIR/docs/приёмка"
CARDS="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/cards.py"

# shellcheck disable=SC2034,SC1091
SAY_TAG=acceptance-watch
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"

# Числа из вывода приёмки: первая строка — JSON со сводом.
chisla() {  # вывод приёмки на stdin → «принято=N провал=M нечем=K»
    # Программа идёт аргументом -c, а НЕ heredoc-ом: «python3 - <<PY» отдаёт
    # стандартный ввод под текст программы, и разбираемый вывод до неё не
    # доходит — самотест поймал это первой же пробой (11.09.2026).
    python3 -c '
import json, sys
свод = {}
for строка in sys.stdin.read().splitlines():
    if строка.startswith("{"):
        try:
            свод = json.loads(строка).get("итог", {})
        except ValueError:
            свод = {}
        break
print("принято=%d провал=%d нечем=%d врёт=%d владельцу=%d" % (
    свод.get("доказано", 0),
    свод.get("провал", 0),
    свод.get("доказать-нечем", 0),
    свод.get("проверка-врёт", 0),
    свод.get("ждёт-владельца", 0)))
'
}

# Число из строки чисел: «владельцу=7» → 7. Пустое значение — ноль, иначе
# арифметика ниже молча превратится в синтаксическую ошибку bash.
chislo_iz() {  # <имя> <строка чисел>
    local vyshlo
    vyshlo=$(printf '%s' "$2" | sed -n "s/.*$1=\([0-9]*\).*/\1/p")
    printf '%s' "${vyshlo:-0}"
}

if [ "${1:-}" = "--selftest" ]; then
    ok=1
    T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
    # БОЛЬНОЙ СЛУЧАЙ: пустой вывод не должен давать пустых чисел молча — все
    # три числа обязаны быть названы, иначе отчёт владельцу ни о чём.
    got=$(printf '' | chisla)
    if [ "$got" = "принято=0 провал=0 нечем=0 врёт=0 владельцу=0" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: пустой вывод даёт нули, а не пустоту"
    else echo "  ПЛОХО пустой вывод дал «$got»"; ok=0; fi
    got=$(printf '{"задач в test": 3, "итог": {"доказано": 2, "провал": 1}}\n' | chisla)
    if [ "$got" = "принято=2 провал=1 нечем=0 врёт=0 владельцу=0" ]; then
        echo "  ок    числа берутся из свода"
    else echo "  ПЛОХО свод разобран как «$got»"; ok=0; fi
    # БОЛЬНОЙ СЛУЧАЙ 27.09.2026: очередь ВЛАДЕЛЬЦА не имела своего числа и
    # считалась вместе с долгом механизма — сказать ему «тебя ждут семь» было
    # нечем. Его слова: «надо именно мне их все проверять?».
    got=$(printf '{"итог": {"ждёт-владельца": 7, "доказать-нечем": 12, "проверка-врёт": 8}}\n' | chisla)
    if [ "$got" = "принято=0 провал=0 нечем=12 врёт=8 владельцу=7" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: очередь владельца названа своим числом"
    else echo "  ПЛОХО очередь владельца разобрана как «$got»"; ok=0; fi
    # БОЛЬНОЙ СЛУЧАЙ 15–20.09.2026: при «принято=0 провал=0» демон не говорил
    # НИЧЕГО — семь дней молчания ровно там, где долг был наибольшим. Условие
    # обязано срабатывать и на непустую очередь владельца.
    # БОЛЬНОЙ СЛУЧАЙ 27.09.2026: владельцу уходило ЧИСЛО, а он просил список с
    # пояснениями «что проверить и как». Проба зовёт сборщик списка живьём.
    if [ "$(chislo_iz владельцу 'принято=0 провал=0 нечем=12 врёт=8 владельцу=7')" = "7" ] \
       && [ "$(chislo_iz принято 'мусор')" = "0" ]; then
        echo "  ок    число из строки берётся, а пустое даёт ноль"
    else echo "  ПЛОХО разбор числа из строки"; ok=0; fi
    got=$(printf 'мусор не json\n' | chisla)
    if [ "$got" = "принято=0 провал=0 нечем=0 врёт=0 владельцу=0" ]; then
        echo "  ок    битый вывод не валит демона"
    else echo "  ПЛОХО битый вывод дал «$got»"; ok=0; fi
    # ── СТЕНД: демон проходит БОЕВЫМ путём, и проба судит ФАКТ ──
    # Находка G-08 ревью 27.09.2026: шесть путей из тринадцати грепали текст
    # собственного файла, и три мутации (мёртвая ветка очереди, ослабленный
    # порог падения судьи, утёкший лок) оставались зелёными. Ни один путь не
    # проверял то, ради чего смена делалась: уходит ли владельцу сообщение и
    # уходит ли список.
    stend="$T/стенд"
    mkdir -p "$stend/scripts/lib" "$stend/docs/приёмка" "$T/лог" "$T/метки"
    cp "$PROJECT_DIR/scripts/acceptance.py" "$stend/scripts/"
    cp "$PROJECT_DIR/scripts/lib/"*.py "$stend/scripts/lib/"
    printf '#!/usr/bin/env bash\nexit 0\n' > "$stend/scripts/pre-commit-gate.sh"
    printf '#!/usr/bin/env python3\nprint("закрытых задач: 0")\n' \
        > "$stend/scripts/archive-map.py"
    # Подставной канал: пишет, ЧТО ушло, и слушается переключателя отказа.
    cat > "$stend/scripts/tg_send.sh" <<'KANAL'
#!/usr/bin/env bash
[ -n "${KANAL_OTKAZ:-}" ] && exit 1
printf '%s\n' "$*" >> "${OTPRAVLENO:?}"
exit 0
KANAL
    cat > "$stend/dev-map.yaml" <<'KARTA'
version: 1
lines:
  - id: harness
    layer: infra
    name: "Ядро"
    tasks:
      - id: t.первая-владельцу
        status: test
        title: "Первая для владельца"
        summary: "x"
        проверить_владельцу: "вид на экране"
        как_проверить: "открой панель и посмотри на карту"
      - id: t.вторая-владельцу
        status: test
        title: "Вторая для владельца"
        summary: "x"
        проверить_владельцу: "удобство"
        как_проверить: "нажми кнопку паузы и убедись, что смена встала"
KARTA
    OTPRAVLENO="$T/отправлено.log"
    : > "$OTPRAVLENO"
    # [1 — канал отказывает] [2 — свой каталог меток] [3 — режим: пусто = боевой]
    # Боевой режим нужен для проб про список очереди владельца: судья пишет его
    # только при `--применить`, и сухой прогон не мог отправить файл НИКОГДА
    # (две пробы были красными с 27.09.2026 и не видны обычным воротам —
    # самотест демона живёт за флагом `--всё`).
    stend_progon() {
        local metki="${2:-$T/метки}" rezhim="${3---сухой}"
        mkdir -p "$metki"
        env PROJECT_DIR="$stend" LOG_DIR="$T/лог" HEARTBEAT_DIR="$metki" \
            HARNESS_ACTIVE_LINE=harness OTPRAVLENO="$OTPRAVLENO" \
            KANAL_OTKAZ="${1:-}" bash "$0" $rezhim >> "$T/прогон.log" 2>&1
    }

    stend_progon
    if grep -q "владельцу=2" "$OTPRAVLENO"; then
        echo "  ок    БОЕВОЙ ПУТЬ: владельцу ушло число его очереди"
    else echo "  ПЛОХО сообщение с очередью владельца не ушло: «$(cat "$OTPRAVLENO")»"; ok=0; fi
    # БОЛЬНОЙ СЛУЧАЙ G-01 (critical): условие свежести сравнивало список с
    # отчётом, который пишется ПОЗЖЕ него, — список не уходил ни разу.
    # Прогон БОЕВОЙ: список пишет судья только при `--применить`. След прежнего
    # состава очереди уносим в свой каталог журнала: иначе второй прогон считает
    # очередь «не новой» и списка не отправляет — состав же не менялся.
    : > "$OTPRAVLENO"
    stend_progon_boevoj() {
        mkdir -p "$T/лог-боевой" "$T/метки-боевой"
        env PROJECT_DIR="$stend" LOG_DIR="$T/лог-боевой" \
            HEARTBEAT_DIR="$T/метки-боевой" HARNESS_ACTIVE_LINE=harness \
            OTPRAVLENO="$OTPRAVLENO" bash "$0" >> "$T/прогон.log" 2>&1
    }
    : > "$OTPRAVLENO"
    stend_progon_boevoj
    if grep -q -- "--file" "$OTPRAVLENO" && grep -q "очередь-владельца.md" "$OTPRAVLENO"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: список задач ушёл владельцу файлом"
    else echo "  ПЛОХО файл со списком владельцу не ушёл"; ok=0; fi
    if grep -q "Как проверить" "$stend/docs/приёмка/очередь-владельца.md" 2>/dev/null; then
        echo "  ок    список говорит владельцу, ЧТО открыть и что увидеть"
    else echo "  ПЛОХО список собран без шагов для владельца"; ok=0; fi

    # Второй прогон тем же составом: повтора быть не должно. Прогоны боевые:
    # сухой состава не запоминает.
    : > "$OTPRAVLENO"
    stend_progon_boevoj
    if [ ! -s "$OTPRAVLENO" ]; then
        echo "  ок    тот же состав очереди второй раз не шлётся"
    else echo "  ПЛОХО повтор: «$(cat "$OTPRAVLENO")»"; ok=0; fi

    # БОЛЬНОЙ СЛУЧАЙ G-03: состав сменился, а ЧИСЛО прежнее — прежняя метка по
    # длине очереди этого не замечала, и новая задача входила молча.
    sed -i 's/t.вторая-владельцу/t.третья-владельцу/' "$stend/dev-map.yaml"
    : > "$OTPRAVLENO"
    stend_progon_boevoj
    if grep -q "владельцу=2" "$OTPRAVLENO"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: подмена задачи при том же числе замечена"
    else echo "  ПЛОХО смена состава очереди прошла молча"; ok=0; fi

    # БОЛЬНОЙ СЛУЧАЙ G-02: канал отказал — состав НЕ запоминается, иначе
    # молчание навсегда при живой очереди.
    sed -i 's/t.третья-владельцу/t.четвёртая-владельцу/' "$stend/dev-map.yaml"
    : > "$OTPRAVLENO"
    KANAL_OTKAZ=1 stend_progon_boevoj
    metka_posle_otkaza=$(cat "$T/лог-боевой/priyomka.последняя-очередь-владельцу" 2>/dev/null || echo "нет")
    : > "$OTPRAVLENO"
    stend_progon_boevoj
    if grep -q "владельцу=2" "$OTPRAVLENO"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: после отказа канала весть повторяется"
    else echo "  ПЛОХО отказ канала запомнился как сказанное: метка «$metka_posle_otkaza»"; ok=0; fi

    # Чистка — второй шаг того же действия: закрыл задачу, унеси её из карты.
    # Проба на то, что механизм переноса на месте и зелёный.
    # БОЛЬНОЙ СЛУЧАЙ ревью (I5): метка присмотра писалась даже когда судья
    # падал — сломанный механизм выглядел здоровым и молчал.
    # Судим ПОВЕДЕНИЕ, а не текст: до 28.09.2026 здесь стоял `grep` по своему же
    # файлу, и проба зеленела от наличия строки в коде — даже если условие
    # перевёрнуто (§6 ревизии, класс «проба судит текст своего файла»).
    # Больной случай: подставной судья падает кодом 3 (битая карта, нет yaml).
    mkdir -p "$stend/scripts"
    SUDYA_ZHIVOJ=""
    [ -f "$stend/scripts/acceptance.py" ] && SUDYA_ZHIVOJ=$(cat "$stend/scripts/acceptance.py")
    printf '%s\n' '#!/usr/bin/env python3' 'import sys' \
        'print("битая карта: судья упал")' 'sys.exit(3)' \
        > "$stend/scripts/acceptance.py"
    : > "$T/прогон-падение.log"
    PROGON_LOG_PREZHNIJ="$T/прогон.log"
    stend_progon "" "$T/метки-падение"
    if grep -q "ОТКАЗ: приёмка упала" "$PROGON_LOG_PREZHNIJ"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: падение судьи названо словом «ОТКАЗ»"
    else echo "  ПЛОХО падение судьи (код 3) прошло как обычный прогон"; ok=0; fi
    if [ ! -e "$T/метки-падение/acceptance-watch" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: при падении судьи метка присмотра НЕ ставится"
    else echo "  ПЛОХО метка поставлена при упавшем судье — сторож промолчит"; ok=0; fi
    if [ -n "$SUDYA_ZHIVOJ" ]; then
        printf '%s' "$SUDYA_ZHIVOJ" > "$stend/scripts/acceptance.py"
    else
        : > "$stend/scripts/acceptance.py"
    fi
    # БОЛЬНОЙ СЛУЧАЙ: зависшие мутации долга не должны отнимать итог и метку жизни.
    # Подставной судья на `--мутации-долга` виснет, остальное отдаёт настоящему.
    mv "$stend/scripts/acceptance.py" "$stend/scripts/acceptance-real.py"
    cat > "$stend/scripts/acceptance.py" <<'HANG'
import os, runpy, sys, time
if "--мутации-долга" in sys.argv:
    open(os.environ["LOG_DIR"] + "/срок-мутаций", "w").write(os.environ.get("MUTATION_DEADLINE_TS", ""))
    time.sleep(120)
    sys.exit(0)
sys.argv[0] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acceptance-real.py")
runpy.run_path(sys.argv[0], run_name="__main__")
HANG
    rm -f "$T/прогон-завис.log"; rm -rf "$T/метки-завис"; mkdir -p "$T/метки-завис" "$T/лог-завис"
    # Ключа нет: мутации службы не запускаются; приёмка идёт с низшим приоритетом. Диск судится
    # тоже: nice 19 бывает уже у самого прогона (heavy-slot.sh), и по нему одному поломка не видна.
    mkdir -p "$T/лог-выкл"
    mv "$stend/scripts/acceptance-real.py" "$stend/scripts/acceptance-real2.py"
    printf '%s\n' 'import os, runpy, subprocess, sys' \
        'disk = subprocess.run(["ionice", "-p", str(os.getpid())], capture_output=True, text=True).stdout.strip()' \
        'open(os.environ["LOG_DIR"] + "/приоритет", "w").write(f"{os.nice(0)} {disk}")' \
        'sys.argv[0] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acceptance-real2.py")' \
        'runpy.run_path(sys.argv[0], run_name="__main__")' > "$stend/scripts/acceptance-real.py"
    env -u ACCEPTANCE_MUTATIONS PROJECT_DIR="$stend" LOG_DIR="$T/лог-выкл" HEARTBEAT_DIR="$T/метки-завис" \
        HARNESS_CONF="$T/нет-конфига" HARNESS_ACTIVE_LINE=harness OTPRAVLENO="$OTPRAVLENO" \
        ACCEPTANCE_MUTATIONS_TIMEOUT=3 bash "$0" >> "$T/прогон-выкл.log" 2>&1
    if [ ! -e "$T/лог-выкл/срок-мутаций" ] && grep -q "мутации долга: выключены" "$T/прогон-выкл.log"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: без ключа ACCEPTANCE_MUTATIONS мутации долга не запускаются"
    else echo "  ПЛОХО мутации долга запущены без ключа"; ok=0; fi
    if [ "$(cat "$T/лог-выкл/приоритет" 2>/dev/null)" = "19 best-effort: prio 7" ]; then
        echo "  ок    приёмка идёт с низшим приоритетом"
    else echo "  ПЛОХО приоритет приёмки «$(cat "$T/лог-выкл/приоритет" 2>/dev/null)», ждали «19 best-effort: prio 7»"; ok=0; fi
    mv "$stend/scripts/acceptance-real2.py" "$stend/scripts/acceptance-real.py"
    hang_started=$(date +%s)
    env PROJECT_DIR="$stend" LOG_DIR="$T/лог-завис" HEARTBEAT_DIR="$T/метки-завис" \
        HARNESS_ACTIVE_LINE=harness OTPRAVLENO="$OTPRAVLENO" \
        ACCEPTANCE_MUTATIONS=1 ACCEPTANCE_MUTATIONS_TIMEOUT=3 bash "$0" >> "$T/прогон-завис.log" 2>&1
    hang_duration=$(( $(date +%s) - hang_started ))
    if grep -q "acceptance-watch: принято=" "$T/прогон-завис.log" && [ -s "$T/метки-завис/acceptance-watch" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: зависшие мутации не отнимают ни итог, ни метку жизни"
    else echo "  ПЛОХО при зависших мутациях нет итога или метки жизни"; ok=0; fi
    if [ -s "$T/лог-завис/срок-мутаций" ]; then
        echo "  ок    проходу долга дан мягкий срок: недогнанное печатается и не теряет тревог"
    else echo "  ПЛОХО проход долга без мягкого срока — предел обрывает его без итога"; ok=0; fi
    if grep -q "мутации долга: не уложились" "$T/прогон-завис.log" && [ "$hang_duration" -lt 60 ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: мутации оборваны по пределу и названы в журнале (${hang_duration} с)"
    else echo "  ПЛОХО мутации не оборваны по пределу за ${hang_duration} с"; ok=0; fi
    # Каждый выход — строкой: занятый лок мутаций называет причину.
    flock -n "$T/лог-завис/locks/services/acceptance-mutations.lock" sleep 15 &
    sleep 1
    env PROJECT_DIR="$stend" LOG_DIR="$T/лог-завис" HEARTBEAT_DIR="$T/метки-завис" \
        HARNESS_ACTIVE_LINE=harness OTPRAVLENO="$OTPRAVLENO" \
        ACCEPTANCE_MUTATIONS=1 bash "$0" >> "$T/прогон-лок.log" 2>&1
    if grep -q "мутации долга: прошлый прогон ещё идёт" "$T/прогон-лок.log" 2>/dev/null; then
        echo "  ок    занятый лок мутаций назван в журнале, второй прогон не стартует"
    else echo "  ПЛОХО отказ по локу мутаций прошёл молча"; ok=0; fi
    wait
    mv "$stend/scripts/acceptance-real.py" "$stend/scripts/acceptance.py"

    # БОЛЬНОЙ СЛУЧАЙ 12.09.2026: лок утекал в агента, тот держал его до 15
    # минут после нашего выхода, и следующий прогон уходил ни с чем — цикл
    # отработал шестнадцать кругов за секунду, все впустую.
    if grep -q '9>&-' "$PROJECT_DIR/harness/demons/check-builder.sh"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: лок закрыт у потомков строителя"
    else echo "  ПЛОХО лок утечёт в агента строителя"; ok=0; fi
    if python3 "$PROJECT_DIR/scripts/archive-map.py" --selftest >/dev/null 2>&1; then
        echo "  ок    перенос в архив на месте и зелёный"
    else echo "  ПЛОХО механизм переноса в архив красный или не найден"; ok=0; fi
    # Валидатор карты доступен демону: без него дубль ключа прошёл бы молча.
    if bash "$PROJECT_DIR/scripts/pre-commit-gate.sh" --devmap-only "$PROJECT_DIR/dev-map.yaml" >/dev/null 2>&1; then
        echo "  ок    валидатор карты доступен демону и карта здорова"
    else echo "  ПЛОХО валидатор карты недоступен или карта больна"; ok=0; fi
    if python3 "$PROJECT_DIR/scripts/acceptance.py" --selftest >/dev/null 2>&1; then
        echo "  ок    судья приёмки на месте и зелёный"
    else echo "  ПЛОХО судья приёмки красный или не найден"; ok=0; fi
    [ "$ok" = 1 ] && { echo "SELFTEST: зелёный (23 пути, из них семь — боевой путь на стенде)"; exit 0; }
    echo "SELFTEST: КРАСНЫЙ"; exit 1
fi

# Каждый прогон начинается строкой в журнале: демон, который завис, не должен
# быть неотличим от демона, которого не запускали.
say "старт"

# Лока два. Свой (fd 9) — от второго такого же прогона. Общий лок карты берётся
# только на запись: исходы под ним пишет сам судья, перенос в архив — раздел ниже.
# Держать его весь прогон нельзя: проверки идут десятки минут, и всё это время
# карту не мог бы поправить никто (23.12.2026 — 47 минут).
LOCKS="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}"
LOK="$LOCKS/dev-map.lock"
mkdir -p "$LOCKS"
exec 9>"$LOCKS/acceptance-watch.lock"
mkdir -p "$LOG_DIR" "$HEARTBEAT_DIR" "$OTCHET_DIR"
if ! flock -n 9; then
    # Честный отказ — демон жив и сказал почему, поэтому метка ставится:
    # иначе сторож метки поднимет тревогу «демон умер» на живого.
    say "прошлый прогон приёмки ещё идёт — выхожу, повторю по расписанию"
    date -Is > "$HEARTBEAT_DIR/acceptance-watch"
    exit 0
fi

# Зелёное гасит задачу модели. Писателя может не быть (раскладка неполна) —
# сторож от этого не падает. Лок карты занят другим — писатель законно
# откладывает намерение, а донос делает sentinel.
# Сухой прогон тревог не заводит и не гасит: карточка — это запись в карту.
alert_task() {  # $@ = доводы писателя: --key … --title … --text … | --resolve <ключ>
    [ -n "$REZHIM" ] || return 0
    [ -f "$PROJECT_DIR/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1 || true
}

REZHIM="--применить"
[ "${1:-}" = "--сухой" ] && REZHIM=""

# Проверки задач идут часами: процессор и диск они берут последними, после служб и выпуска.
low_priority() { nice -n 19 ionice -c2 -n7 "$@"; }

NACHALO_PROGONA=$(date +%s)
VYVOD=$(cd "$PROJECT_DIR" && low_priority python3 scripts/acceptance.py $REZHIM 2>&1)
SUDYA_RC=$?
printf '%s\n' "$VYVOD" | grep '^пропущено: ' | while IFS= read -r stroka; do say "$stroka"; done
# 75 — проверки прошли, а лок карты за отведённое время не освободился. Демон жив
# и сказал почему, поэтому метка ставится, а «упала» владельцу не идёт.
if [ "$SUDYA_RC" -eq 75 ]; then
    say "лок карты занят другим писателем ($LOK) — исходы не записаны, повторю по расписанию"
    date -Is > "$HEARTBEAT_DIR/acceptance-watch"
    exit 0
fi
# Записанное судья называет сам: вердикт — ещё не запись. Нет этой строки в
# боевом прогоне — исходы до карты не дошли, какой бы код он ни вернул.
ZAPISANO=$(printf '%s\n' "$VYVOD" | sed -n 's/^записано в карту: принято \([0-9]*\),.*/\1/p' | tail -1)
if [ -n "$REZHIM" ] && [ -z "$ZAPISANO" ] && [ "$SUDYA_RC" -le 1 ]; then
    say "судья не назвал записанное в карту (код $SUDYA_RC)"
    SUDYA_RC=3
fi
# Код 1 у судьи — это «есть провалы», работа состоялась. Всё, что больше, —
# сам судья упал: битая карта, нет yaml, любая беда. Тогда метку присмотра
# писать НЕЛЬЗЯ: сломанный механизм со свежей меткой неотличим от здорового и
# молчит (находка I5 ревью кода 11.09.2026).
if [ "$SUDYA_RC" -gt 1 ]; then
    say "ОТКАЗ: приёмка упала (код $SUDYA_RC) — метку не ставлю, карточка смене"
    printf '%s\n' "$VYVOD" | tail -5
    [ -n "$REZHIM" ] || exit "$SUDYA_RC"   # весть об аварии заводит карточку
    HARNESS_SENDER=harness/demons/acceptance-watch.sh bash "$PROJECT_DIR/scripts/tg_send.sh" \
        "Приёмка задач упала и не отработала. Метка присмотра не обновлена — сторож это увидит." \
        --вид служебное --task acceptance-watch:crash >/dev/null 2>&1 || true
    exit "$SUDYA_RC"
fi
ITOG=$(printf '%s\n' "$VYVOD" | chisla)
[ -z "$ZAPISANO" ] || ITOG=$(printf '%s' "$ITOG" | sed "s/принято=[0-9]*/принято=$ZAPISANO/")

OTCHET="$OTCHET_DIR/$(date +%Y-%m-%d).md"
{
    printf '# Приёмка задач: %s\n\n' "$(date '+%d.%m.%Y %H:%M')"
    printf 'Итог: %s\n\n' "$ITOG"
    printf 'Проверка идёт по полю `проверка:` в карточке задачи: команда и то,\n'
    printf 'что обязано быть в её выводе. Нет поля — «доказать нечем», и это\n'
    printf 'работа строителю проверок, а не повод закрыть задачу.\n\n'
    printf '```\n%s\n```\n' "$VYVOD"
} > "$OTCHET"

# Закрыл задачу — унеси её из карты. Владелец 11.09.2026: «Один агент пишет
# проверки, другой проверки делает и отмечает что задача проверена, разве он
# не может по логике чистить?» — может и должен: чистка это второй шаг того же
# действия, а не чужая работа. Карта и архив пишутся вместе (И-1).
UBRANO=0
REZHIM_ARHIVA="$REZHIM"
KARTA_GATE() {
    bash "$PROJECT_DIR/scripts/pre-commit-gate.sh" --devmap-only "$PROJECT_DIR/dev-map.yaml" 2>&1
}
if [ "$REZHIM" = "--применить" ]; then
    exec 7>"$LOK"
    if ! flock -w "${HARNESS_MAP_LOCK_WAIT:-1200}" 7; then
        say "лок карты занят другим писателем ($LOK) — перенос в архив сделает следующий прогон"
        REZHIM_ARHIVA=""
    fi
fi
if [ "$REZHIM_ARHIVA" = "--применить" ]; then
    # Копии карты и архива и вердикт валидатора берутся ДО переноса: после него
    # «карта красная» без этого не отличить от «перенос сломал здоровую карту»
    # (20.11.2026, копия сети: вывод валидатора ушёл в /dev/null, карта и
    # архив остались записанными, причину не восстановить).
    KOPII=$(mktemp -d)
    cp -p "$PROJECT_DIR/dev-map.yaml" "$KOPII/dev-map.yaml" 2>/dev/null || true
    cp -p "$PROJECT_DIR/docs/dev-map-archive.yaml" "$KOPII/dev-map-archive.yaml" 2>/dev/null || true
    KARTA_DO_RC=0
    KARTA_GATE >/dev/null || KARTA_DO_RC=$?
    UBRANO=$(cd "$PROJECT_DIR" && python3 scripts/archive-map.py --перенести 2>&1 \
             | sed -n 's/.*закрытых задач: \([0-9]*\).*/\1/p')
    UBRANO="${UBRANO:-0}"
    if [ "$UBRANO" != "0" ]; then
        KARTA_VYVOD=$(KARTA_GATE)
        KARTA_PO_RC=$?
        if [ "$KARTA_PO_RC" -ne 0 ]; then
            say "ТРЕВОГА: после переноса в архив карта не проходит валидатор"
            printf '%s\n' "$KARTA_VYVOD"
            KARTA_HVOST=$(printf '%s\n' "$KARTA_VYVOD" | tail -8)
            if [ "$KARTA_DO_RC" -eq 0 ]; then
                [ -f "$KOPII/dev-map.yaml" ] \
                    && python3 "$CARDS" --записать-карту "$PROJECT_DIR/dev-map.yaml" < "$KOPII/dev-map.yaml"
                [ -f "$KOPII/dev-map-archive.yaml" ] \
                    && python3 "$CARDS" --записать-карту "$PROJECT_DIR/docs/dev-map-archive.yaml" < "$KOPII/dev-map-archive.yaml"
                say "перенос откачен: карта и архив возвращены из копий"
                TEKST="Приёмка убрала закрытые задачи в архив, и карта перестала проходить проверку — перенос откачен, карта и архив как были. Работа остановлена — нужен разбор. Причина:
$KARTA_HVOST"
            else
                TEKST="Карта красная до переноса (проверка не проходила и до приёмки), перенос не откатывался. Работа остановлена — нужен разбор. Ошибки проверки:
$KARTA_HVOST"
            fi
            exec 7>&-   # карточку аварии писатель заводит под тем же локом
            HARNESS_SENDER=harness/demons/acceptance-watch.sh bash "$PROJECT_DIR/scripts/tg_send.sh" "$TEKST" \
                --вид служебное --task acceptance-watch:crash >/dev/null 2>&1 || true
            rm -rf "$KOPII"
            exit 1
        fi
    fi
    rm -rf "$KOPII"
fi
exec 7>&-

say "$ITOG убрано-в-архив=$UBRANO · отчёт: $OTCHET"

# Владельцу — числа, а не простыня: сам отчёт лежит файлом.
PROVAL=$(chislo_iz провал "$ITOG")
PRINYATO=$(chislo_iz принято "$ITOG")
VLADELCU=$(chislo_iz владельцу "$ITOG")
NECHEM=$(chislo_iz нечем "$ITOG")
VRYOT=$(chislo_iz врёт "$ITOG")

# БОЛЬНОЙ СЛУЧАЙ 15–20.09.2026: условие сообщения смотрело ТОЛЬКО на принято и
# провал, поэтому семь дней из шестнадцати канал молчал — ровно в те дни, когда
# «нечем» было 38, то есть долг перед владельцем был наибольшим. Он 27.09:
# «куча всего лежит в статусе тест а я даже об этом не знаю и не понимаю».
#
# Теперь поводов два, и очередь владельца среди них — но с анти-повтором по
# ЧИСЛУ: пока оно не изменилось, второй раз то же самое не шлётся (улика того
# же дня — 14 пар одинаковых сообщений за три часа).
SLED="$LOG_DIR/priyomka.последняя-очередь-владельцу"
BYLO=$(cat "$SLED" 2>/dev/null || echo "нет")
DVIZHENIE=0
{ [ "$PRINYATO" != "0" ] || [ "$PROVAL" != "0" ]; } && DVIZHENIE=1
# Метка — по СОСТАВУ очереди, а не по её длине: подмена одной задачи другой
# оставляет число прежним, и новая задача входила в очередь владельца молча
# (находка G-03 ревью 27.09.2026). Состав берётся из строк отчёта судьи.
SOSTAV=$(printf '%s\n' "$VYVOD" | awk '/^  ждёт-владельца/{print $2}' \
         | sort | sha1sum | cut -c1-12)
# Сухой прогон состав не запоминает: списка он не шлёт, и боевой счёл бы очередь
# старой и тоже не послал бы.
remember_queue() {
    [ -z "$REZHIM" ] || printf '%s' "$SOSTAV" > "$SLED"
}
OCHERED_NOVA=0
{ [ "$VLADELCU" != "0" ] && [ "$SOSTAV" != "$BYLO" ]; } && OCHERED_NOVA=1

# Выше потолка очередь — работа строителя проверок, и владельцу не уходит ничего:
# ни числа, ни списка (23.12.2026: «владельцу 880» при потолке 5 и файл вдогонку).
POTOLOK="${OWNER_QUEUE_MAX:-5}"
if [ "$VLADELCU" -gt "$POTOLOK" ]; then
    say "очередь владельца: $VLADELCU выше потолка $POTOLOK — владельцу не пишу, карточка строителю проверок"
    alert_task --key acceptance-watch:owner-queue \
        --title "Очередь личной проверки владельца выше потолка — построить машинные проверки" \
        --text "Ждут владельца: $VLADELCU, потолок $POTOLOK. Список: docs/приёмка/очередь-владельца.md. Дать поле «проверка» всему, что доказывает машина."
    DVIZHENIE=0
    OCHERED_NOVA=0
else
    alert_task --resolve acceptance-watch:owner-queue
fi

if [ "$DVIZHENIE" = 1 ] || [ "$OCHERED_NOVA" = 1 ]; then
    # Сигнал обязан называть РАБОТУ, а не задавать владельцу вопрос: «нечем» —
    # это порция строителю проверок, и решать тут нечего
    # ([[early-signal-must-name-the-work]]).
    HVOST="Твоя очередь: $VLADELCU (доказать может только человек)."
    [ "$NECHEM" != "0" ] && HVOST="$HVOST Без способа проверки: $NECHEM — работа строителя."
    # «Врёт» — команда прошла, а обещанного в выводе нет: механизм здоров,
    # неверно обещание. Владельцу тут решать нечего, это порция строителю.
    [ "$VRYOT" != "0" ] && HVOST="$HVOST Проверки обещают не то, что печатают: $VRYOT — их переписывает строитель."
    # Число запоминается ТОЛЬКО если сообщение УШЛО. Прежде метка писалась
    # безусловно, и один отказ канала (429, отказ сторожа канала, нет сети)
    # означал молчание навсегда — тот самый класс, который этот механизм и
    # чинит ([[api-failures-counted-as-work]], находка G-02 ревью 27.09.2026).
    # Отказ правил канала (4) — дефект текста: тот же состав следующим прогоном
    # получил бы тот же отказ, поэтому он запоминается, как и доставка.
    # Провал — авария, новая очередь ждёт владельца — вопрос; «принято» без них — под капот.
    ITOG_KIND=отчёт
    [ "$OCHERED_NOVA" = 0 ] || ITOG_KIND=вопрос
    [ "$PROVAL" = 0 ] || ITOG_KIND=авария
    SEND_RC=0
    channel_send harness/demons/acceptance-watch.sh "Приёмка: $ITOG. $HVOST Отчёт в docs/приёмка/." --вид "$ITOG_KIND" || SEND_RC=$?
    case "$SEND_RC" in
        0) remember_queue ;;
        "$CHANNEL_RULES_REFUSED")
           remember_queue
           say "ОТКАЗ правил канала: текст не годится, состав запомнен, отказ записан событием" ;;
        *) say "ОТКАЗ канала: состав очереди не запоминаю, скажу в следующий прогон" ;;
    esac
    # Число мало: владелец 27.09.2026 — «Мне нужен конкретный список с
    # пояснениями что мне нужно проверит и как». Список уходит ФАЙЛОМ, потому
    # что семь задач с шагами не влезают в потолок сообщения, а путь в тексте
    # он не откроет (правило канала 4).
    if [ "$OCHERED_NOVA" = 1 ]; then
        # Файл пишет САМ прогон судьи из своих вердиктов (второй прибор на тот
        # же факт разъехался бы с числом в сообщении). Демон проверяет, что
        # файл написан ЭТИМ прогоном — не старше его начала.
        #
        # Сравнивать с отчётом нельзя: отчёт пишется ПОСЛЕ судьи, поэтому
        # «список новее отчёта» не выполнялось никогда и список не уходил ни
        # разу (находка G-01 ревью 27.09.2026, critical).
        SPISOK_FILE="$OTCHET_DIR/очередь-владельца.md"
        if [ -s "$SPISOK_FILE" ] \
           && [ "$(stat -c %Y "$SPISOK_FILE" 2>/dev/null || echo 0)" -ge "$NACHALO_PROGONA" ]; then
            HARNESS_SENDER=harness/demons/acceptance-watch.sh bash "$PROJECT_DIR/scripts/tg_send.sh" --file "$SPISOK_FILE" \
                --caption "Список того, что проверить вам: $VLADELCU задач, у каждой написано как" --вид вопрос \
                >/dev/null 2>&1 || true
        else
            say "ОТКАЗ: список очереди владельца не собран прогоном (файл пуст или старее отчёта) — владельцу не шлю"
        fi
    fi
fi

alert_task --resolve acceptance-watch:crash
date -Is > "$HEARTBEAT_DIR/acceptance-watch"

# Мутации задач с долгом до принятия (pipeline.yaml, «шаги_приёмки») идут ПОСЛЕ
# приёмки, под своим замком и пределом времени: долгий прогон не должен держать
# приёмку от отчёта и метки жизни. Недоделанное не теряется: задача, чьи мутации не прошли, остаётся с долгом и
# берётся следующей ночью.
[ "$REZHIM" = "--применить" ] || exit 0
# Мутации — только по слову владельца: ключ выключен, долг остаётся в карточках.
if [ "${ACCEPTANCE_MUTATIONS:-0}" != 1 ]; then
    say "мутации долга: выключены (ACCEPTANCE_MUTATIONS) — долг цел, ждёт запроса"
    exit 0
fi
exec 9>&-   # у мутаций свой лок: следующая приёмка не ждёт их часами
MUT_LOK="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}/acceptance-mutations.lock"
exec 8>"$MUT_LOK"
if ! flock -n 8; then
    say "мутации долга: прошлый прогон ещё идёт (лок $MUT_LOK) — не запускаю второй, продолжу ночью"
    exit 0
fi
MUT_LIMIT="${ACCEPTANCE_MUTATIONS_TIMEOUT:-14400}"
# Мягкий срок до предела: новый механизм не начинается, готовое отдаёт итог и тревоги.
export MUTATION_DEADLINE_TS=$(( $(date +%s) + MUT_LIMIT - ${MUTATION_SOFT_STOP_MIN_BEFORE:-15} * 60 ))
(cd "$PROJECT_DIR" && low_priority timeout -k 30 "$MUT_LIMIT" python3 scripts/acceptance.py --мутации-долга 8>&-)
MUT_RC=$?
case "$MUT_RC" in
    0)   say "мутации долга: прогон закончен" ;;
    124) say "мутации долга: не уложились в $MUT_LIMIT с — остаток долга берётся следующим прогоном" ;;
    *)   say "мутации долга: прогон упал (код $MUT_RC) — долг остаётся открытым" ;;
esac
exit 0
