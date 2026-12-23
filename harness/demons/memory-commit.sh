#!/usr/bin/env bash
# memory-commit.sh — правки памяти (панели, агента, механизмов) попадают в репозиторий.
#
# Что держит: память — часть кода, а не база. Владелец правит запись в браузере
# (11.09.2026: «Нужна возможность работать с памятью»), файл меняется сразу, но
# без коммита он живёт только на этой машине и исчезнет при первой же раскладке
# пакета. Решение, требующее «чтобы агент потом не забыл закоммитить», решением
# не является — поэтому коммит делает демон.
#
# Почему личный индекс от HEAD, а не общий: агент в этот момент может собирать
# свой коммит, и общий индекс увёл бы в него чужие файлы (грабля «параллельный
# стейджинг при идущем коммите»). Коммит — обёрткой git-commit-locked.sh, как у
# оркестратора: замок коммита, отказ кодом 5 на ушедшем HEAD, сведение общего
# индекса по путям коммита.
#
# Чем доказывается: `bash scripts/test_memory_commit.sh` — свой репозиторий,
# свой канал, своя доска. Судья ОДИН: второй самотест внутри демона мерил бы то
# же самое своей меркой, и через месяц они разошлись бы в правилах.
#
# Гейты pre-commit работают как обычно: правка памяти проходит те же ворота,
# что и любая другая. Не прошла — демон говорит об этом в лог и в канал, а не
# пытается обойти.
set -euo pipefail


# Путь к загрузчику — от САМОГО файла, а не через $PROJECT_DIR: его демон
# читает ИЗ КОНФИГА ниже, а cron окружения не даёт, и под `set -u` строка
# роняла демона каждые десять минут (поймано живым прогоном 21.09.2026 —
# в журнале три подряд «PROJECT_DIR: unbound variable»).
# shellcheck disable=SC1091
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"
CONF="${HARNESS_INSTALL_CONF:-$(konf_koren)/install.conf}"
# Пороги — из общего загрузчика, а не числом в коде (находка ревью M-09).
# Окружение СТАРШЕ файла: так проба задаёт свой порог, не трогая боевой.
konf_zagruzit MEMORY_COMMIT_FAILS_MAX MEMORY_COMMIT_LOCK_MAX DAEMON_OWNED_PATHS \
    MEMORY_SERVICE_COMMIT_MIN MEMORY_OWNER_WAIT_MIN
# Значение конфига — до комментария: строка «PROJECT_DIR="…"   # каталог кода»
# без этой обрезки приезжала в cd целиком (поймано первым же прогоном).
znachenie() { grep -E "^$1=" "$CONF" 2>/dev/null | head -1 | cut -d= -f2- \
    | sed 's/[[:space:]]*#.*$//' | tr -d '"' | xargs || true; }
PROJECT_DIR="$(znachenie PROJECT_DIR)"
PROJECT_DIR="${PROJECT_DIR:?пуст PROJECT_DIR — не прочитан паспорт установки}"
LOG_DIR="$(znachenie LOG_DIR)"
# Места, не названные паспортом, берутся ОТ КОРНЯ установки — общим загрузчиком,
# а не зашитым «/var/log/harness»: на чужой машине его нет.
KOREN="$(konf_koren)"
STATE_DIR="${STATE_DIR:-$(znachenie STATE_DIR)}"
STATE_DIR="${STATE_DIR:-$KOREN/state}"
LOG_DIR="${LOG_DIR:-$KOREN/log}"
HEARTBEAT_DIR="${HEARTBEAT_DIR:-$(znachenie HEARTBEAT_DIR)}"
HEARTBEAT_DIR="${HEARTBEAT_DIR:-$STATE_DIR/heartbeat}"
MEMORY_SUBDIR="память"


# «Коммитить нечего» — отдельное РЕШЕНИЕ, и судится оно пробой (находка ревью
# M-08: инвариант «нечего коммитить — владельцу не писать» был без пробы, и
# мутация «if false» оставляла стенд зелёным). Отличать это от красного гейта
# обязательно: 13.09.2026 владелец получил тревогу «не прошли проверки», когда
# файл пробы исчез между обходом и коммитом, а все гейты прошли.
nechego_kommitit() {  # $1 — вывод git commit
    printf '%s' "${1:-}" | grep -q \
        "no changes added to commit\|nothing to commit\|nothing added to commit"
}

# Файл вывода коммита — в СВОЁМ каталоге журналов, а не в общем /tmp (ревью
# 27.09, M-06): прежний путь был зашит буквой, и прогон стенда затирал его под
# боевым сторожем — совпади он с обходом cron, владелец услышал бы про
# «красный гейт проба_гейта», которого нет.
VYVOD="${MEMORY_COMMIT_OUT:-$LOG_DIR/memory-commit.вывод}"
# Счёт неудач подряд: ОДИН литерал на все пути (M-10) и объявление ВЫШЕ всех
# веток выхода — функция, вызванная до своего определения, в bash молча
# пустеет (память: функция-вызвана-до-определения).
FAILS_FILE="$LOG_DIR/memory-commit.неудач"
GATES_FILE="$FAILS_FILE.gates"   # имена гейтов серии — живут и гаснут вместе со счётом
# Занятый индекс ведёт СВОЙ счёт: в счёт гейтов блокировка не идёт.
LOCK_FILE="$LOG_DIR/memory-commit.индекс-занят"
zabyt_neudachi() { rm -f "$FAILS_FILE" "$GATES_FILE" "$LOCK_FILE" || say "счёт неудач не снят: $FAILS_FILE"; }
# Время первого «отложил» правки владельца (mtime): по нему судится потолок ожидания.
DEFERRED_FILE="$LOG_DIR/memory-commit.отложено"
pulse() { mkdir -p "$HEARTBEAT_DIR" && : > "$HEARTBEAT_DIR/memory-commit"; }

# ── пауза владельца: демон, который ПИШЕТ, на паузе молчит ──────────────────
# Ревью спеки остановки 21.09.2026 (CRITICAL 4): владелец нажал «стоп», а
# фоновая механика продолжала менять репозиторий — коммитить память и заводить
# карточки чужой рукой. Пауза обязана останавливать не только смену.
if python3 "$PROJECT_DIR/scripts/pause.py" --идёт-ли 2>/dev/null; then
    say "владелец поставил паузу — не трогаю репозиторий"
    # Метка — про ПРОГОН, а не про работу: демон проснулся и принял решение.
    # 23–26.09.2026 владелец стоял на паузе, демон честно выходил здесь — и
    # сводка четверо суток звала мёртвым живого ([[a-sign-true-while-work-stands-still]]).
    mkdir -p "$HEARTBEAT_DIR" && : > "$HEARTBEAT_DIR/memory-commit"
    exit 0
fi

cd "$PROJECT_DIR"

# Прополка указаний — ПЕРЕД сверкой изменений: она сама может их создать.
# Файл указаний упирался в потолок (7888 из 8000 знаков 13.09.2026), а
# держался ручной прополкой посреди другой работы — вниманием, а не
# механизмом. Прополка работает только при переполнении и ничего не теряет:
# длинная цитата уезжает в свою запись памяти, в указаниях остаётся начало и
# ссылка. Отказ прополки не мешает коммиту: память важнее её объёма.
# Скрипт зовётся через python3, бит запуска ему не нужен: проверка `-x` на
# файле с правами 644 молча отключала прополку.
if [ -f "$PROJECT_DIR/scripts/weed-the-orders.py" ]; then
    python3 "$PROJECT_DIR/scripts/weed-the-orders.py" 2>&1 | sed 's/^/    /' || \
        say "прополка указаний отказала — продолжаю коммит"
else
    say "прополки нет: $PROJECT_DIR/scripts/weed-the-orders.py"
fi

# Что изменилось в памяти: и правки, и новые записи.
# Тот же quotepath: без него имя записи кириллицей приезжает в кавычках и
# октальными escape'ами — и сообщение коммита называло бы «\320\277…md»
# вместо имени записи, а сверка состава не нашла бы названного файла.
# -uall: целиком неотслеженный каталог иначе приходит одной строкой «?? память/»,
# и сверка состава коммита ищет в нём файл с именем каталога.
CHANGED="$(git -c core.quotepath=false status --porcelain -uall -- "$MEMORY_SUBDIR" 2>/dev/null || true)"
if [ -z "$CHANGED" ]; then
    say "правок памяти нет"
    zabyt_neudachi        # не отказ гейта — счёт начинается заново (M-02)
    rm -f "$DEFERRED_FILE"
    python3 "$PROJECT_DIR/scripts/board.py" --снять память-индекс-занят >/dev/null 2>&1 || true
    # Память закоммитила смена или файл вернули: беды нет, карточка не нужна.
    if [ -f "$PROJECT_DIR/scripts/alert-task.py" ]; then
        python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve memory-commit:blocked </dev/null >/dev/null 2>&1 || true
    fi
    mkdir -p "$HEARTBEAT_DIR"
    : > "$HEARTBEAT_DIR/memory-commit"
    exit 0
fi

COUNT="$(printf '%s\n' "$CHANGED" | grep -c . || true)"
say "правок памяти: $COUNT"
printf '%s\n' "$CHANGED" | sed 's/^/    /'

# ── Когда коммитить: не под замком очереди и служебное — пачкой ────────────
# Коммит сдвигает master. Под слиянием или публикацией (они держат замок очереди)
# сдвиг даёт повтор ворот или отказ кодом 6 (17.11: 1 повтор и 2 отказа). Служебные
# отметки разбора (класс DAEMON_OWNED_PATHS) пишут механизмы каждые минуты; по
# коммиту на каждую — 19 из 23 коммитов демона за 17.11. Правка владельца — сразу,
# отметки едут с ней. Класс судит тот же судья, что и stop-хук.
JUDGE="$PROJECT_DIR/scripts/service-only-diff.py"
OWNER_PATHS=0
skip_next=0
while IFS= read -r -d '' entry; do
    [ "$skip_next" = 1 ] && { skip_next=0; continue; }
    [ "${#entry}" -ge 4 ] || continue
    case "${entry:0:1}" in R|C) skip_next=1 ;; esac
    # Нет судьи — путь считается правкой владельца: коммит сразу, как до класса.
    [ -f "$JUDGE" ] && python3 -I "$JUDGE" --путь "${entry:3}" >/dev/null 2>&1 && continue
    OWNER_PATHS=$((OWNER_PATHS + 1))
done < <(git -c core.quotepath=false status --porcelain -z -uall -- "$MEMORY_SUBDIR" 2>/dev/null || true)

# Серия отказов гейта — о правке владельца. Правки больше нет, а память после
# последнего отказа закоммитил кто-то другой — серия кончилась без коммита демона.
# 29.11 смена в 17:24 довела ORDERS.md с архивом прополки, а демон, отложенный
# замком очереди, до коммита не дошёл: «20 неудач» и карточка висели 11 часов.
if [ "$OWNER_PATHS" = 0 ] && [ -f "$FAILS_FILE" ] && [ "$(git log -1 --format=%ct \
    -- "$MEMORY_SUBDIR" 2>/dev/null || echo 0)" -gt "$(stat -c %Y "$FAILS_FILE")" ]; then
    say "серия отказов гейта снята: правку памяти довёл в гит другой коммит"
    zabyt_neudachi
    python3 "$PROJECT_DIR/scripts/board.py" --снять память-не-коммитится >/dev/null 2>&1 \
        || say "доска не сняла долг памяти"
    python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve memory-commit:blocked </dev/null >/dev/null 2>&1 || true
fi

# Замок держим до конца git commit: «проверил и отпустил» оставил бы очереди окно
# на время pre-commit (~70 с). Файл замка есть всегда — судит только flock.
QUEUE_LOCK="$(python3 -I "$PROJECT_DIR/scripts/lib/queue_lock.py" path "$LOG_DIR" 2>&1)" && [ -n "$QUEUE_LOCK" ] \
    || { say "путь замка очереди не получен: ${QUEUE_LOCK:-пустой ответ}"; pulse; exit 1; }
exec 9>>"$QUEUE_LOCK"
# MERGE_QUEUE_LOCK_HELD — зовёт сама очередь под своим замком в начале пачки: пачки подряд
# иначе держали бы коммит памяти без конца.
if [ "${MERGE_QUEUE_LOCK_HELD:-}" != "$QUEUE_LOCK" ] && ! flock -n 9; then
    # Потолок нужен и одним отметкам: очередь держит замок часами подряд, и без
    # него они не уходили бы в git никогда. Их потолок — срок пачки: чаще раза в
    # срок отметки master не сдвигают и под замком.
    WAIT_MIN="${MEMORY_OWNER_WAIT_MIN:-30}"
    [ "$OWNER_PATHS" -gt 0 ] || WAIT_MIN="${MEMORY_SERVICE_COMMIT_MIN:-60}"
    if [ -n "$(find "$DEFERRED_FILE" -mmin +"$WAIT_MIN" 2>/dev/null)" ]; then
        say "замок очереди слияния ($QUEUE_LOCK) занят дольше $WAIT_MIN мин — коммичу память мимо замка"
    else
        [ -f "$DEFERRED_FILE" ] || : > "$DEFERRED_FILE"
        say "замок очереди слияния ($QUEUE_LOCK) занят — слияние или публикация; отложил коммит до следующего обхода"
        pulse
        exit 0
    fi
elif [ "$OWNER_PATHS" = 0 ]; then
    # Срок пачки — по последнему коммиту ЛЮБОГО пути класса под памятью: время HEAD
    # двигает любой чужой коммит, и отметки откладывались бы без конца.
    CLASS_PATHS=()
    for owned in ${DAEMON_OWNED_PATHS:-}; do
        case "$owned" in "$MEMORY_SUBDIR"/*) CLASS_PATHS+=("$owned") ;; esac
    done
    LAST_CT="$(git log -1 --format=%ct -- "${CLASS_PATHS[@]}" 2>/dev/null || true)"
    PERIOD_MIN="${MEMORY_SERVICE_COMMIT_MIN:-60}"
    if [ -n "$LAST_CT" ] && [ $(( $(date +%s) - LAST_CT )) -lt $(( PERIOD_MIN * 60 )) ]; then
        say "только служебные отметки, прошлый их коммит $(( ($(date +%s) - LAST_CT) / 60 )) мин назад — коммичу пачкой раз в $PERIOD_MIN мин"
        pulse
        exit 0
    fi
fi

# Индекс коммита — личный, от HEAD, и в нём ТОЛЬКО пути памяти. `git commit -o`
# строил свой индекс от HEAD на старте и держал общий .git/index.lock все минуты
# гейтов: чужой коммит за это время сдвигал HEAD, гейт сверял старое дерево с
# новым HEAD, а чужой post-commit не мог свести общий индекс. Общий индекс демон
# не трогает: чужие staged-файлы смены остаются как есть.
# `add -A` берёт и НОВЫЕ записи: без них коммит называл бы в сообщении файл,
# которого в гите нет — преемник по [[…]] не нашёл бы ничего.
BASE="$(git rev-parse HEAD)"
OWN_INDEX_DIR="$(mktemp -d "$LOG_DIR/memory-commit.index.XXXXXX")"
trap 'rm -rf "$OWN_INDEX_DIR"' EXIT
OWN_INDEX="$OWN_INDEX_DIR/index"
GIT_INDEX_FILE="$OWN_INDEX" git read-tree "$BASE"
GIT_INDEX_FILE="$OWN_INDEX" git add -A -- "$MEMORY_SUBDIR"

# Что сохраняется — человеческими словами: подпись и канал говорят «указания
# владельца (ORDERS.md)», а не голое имя. Источника правки демон НЕ знает —
# файлы памяти правят и панель, и агент, и механизмы разбора, — поэтому слова
# «с панели» нет: владелец 16.11 на подпись коммита 5e58e5ac «Правка памяти с
# панели: .tasks-triaged, ORDERS.md…» спросил «что туда сохранилось», панелью он
# ничего не правил. Таблица названий — данные: новый вид файла — одна строка.
ljudskie_imena() {  # stdin — имена файлов по одному; stdout — «название (имя), …»
    while IFS= read -r imya; do
        [ -n "$imya" ] || continue
        case "$imya" in
            ORDERS.md)                  printf 'указания владельца (%s)\n' "$imya" ;;
            MEMORY.md)                  printf 'оглавление памяти (%s)\n' "$imya" ;;
            .tasks-triaged)             printf 'отметки разбора сообщений (%s)\n' "$imya" ;;
            .details-triaged)           printf 'отметки разбора подробностей (%s)\n' "$imya" ;;
            .orders-processed|.указания-разобрано)
                                        printf 'отметки разбора указаний (%s)\n' "$imya" ;;
            owner-*-verbatim.md)        printf 'дословные слова владельца (%s)\n' "$imya" ;;
            orders-weed-*.md)           printf 'указания из прополки (%s)\n' "$imya" ;;
            *)                          printf 'запись памяти (%s)\n' "$imya" ;;
        esac
    done | paste -sd, - | sed 's/,/, /g'
}

# Сообщение коммита называет ИМЕНА файлов: по истории видно, что менялось.
# Разделитель — одна запятая: список «, » у paste чередует символы, и с третьего
# имени пара имён склеивалась пробелом в одно, сверка состава жаловалась на «беду».
NAMES="$(printf '%s\n' "$CHANGED" | awk '{print $NF}' | xargs -n1 basename 2>/dev/null \
    | paste -sd, - | sed 's/,/, /g' || true)"
LJUDSKI="$(printf '%s\n' "$NAMES" | tr ',' '\n' | sed 's/^ *//' | ljudskie_imena || true)"
MSG="Сохранил в git файлы памяти: ${LJUDSKI:-записи}

Файлы памяти изменены в рабочем дереве (панелью, агентом или механизмами);
демон memory-commit переносит их в репозиторий, потому что память — часть
кода, а не база.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"

COMMIT_RC=0
printf '%s\n' "$MSG" | GIT_INDEX_FILE="$OWN_INDEX" bash "$PROJECT_DIR/scripts/git-commit-locked.sh" \
    --base "$BASE" -F - >"$VYVOD" 2>&1 9>&- || COMMIT_RC=$?
if [ "$COMMIT_RC" = 0 ]; then
    flock -u 9
    rm -f "$DEFERRED_FILE"
    say "закоммичено: $(git log --oneline -1)"
    # И-4 на своём же коммите: сообщение НАЗЫВАЕТ файлы, и они обязаны в нём
    # быть. Молчаливое расхождение и было бедой bf91834 — имя в истории,
    # файла нет. Судим по составу коммита, а не по своему списку.
    V_KOMMITE="$(git -c core.quotepath=false show --name-only --format= HEAD 2>/dev/null \
        | while IFS= read -r fajl; do [ -n "$fajl" ] && basename "$fajl"; done)"
    POTERYANO=""
    printf '%s\n' "$NAMES" | tr ',' '\n' | while IFS= read -r imya; do
        imya="$(printf '%s' "$imya" | xargs || true)"
        [ -n "$imya" ] || continue
        printf '%s\n' "$V_KOMMITE" | grep -qxF "$imya" || printf '%s\n' "$imya"
    done > "$VYVOD.назвал-не-внёс"
    # `grep -c` при нуле ПЕЧАТАЕТ 0 и выходит единицей: с «|| echo 0» в
    # переменной оказывалось «0\n0», и сверка жаловалась на здоровом коммите.
    POTERYANO="$(grep -c . "$VYVOD.назвал-не-внёс" 2>/dev/null || true)"
    case "$POTERYANO" in ""|*[!0-9]*) POTERYANO=0 ;; esac
    if [ "$POTERYANO" != 0 ]; then
        say "БЕДА: коммит назвал файлы, которых в нём нет ($POTERYANO):"
        sed 's/^/    /' "$VYVOD.назвал-не-внёс"
        mkdir -p "$HEARTBEAT_DIR" && : > "$HEARTBEAT_DIR/memory-commit"
        exit 1
    fi
    # Счёт неудач подряд обнуляется, долг с доски снимается: висящая запись о
    # беде, которой больше нет, стоит внимания смены столько же, сколько
    # настоящая. Обе уборки НЕ роняют сторожа (M-04): отказ `rm` под set -e
    # обрывал его после успешного коммита, метка пульса не ставилась, и сторож
    # пульса называл живого мёртвым.
    zabyt_neudachi
    python3 "$PROJECT_DIR/scripts/board.py" --снять память-не-коммитится >/dev/null 2>&1 || true
    python3 "$PROJECT_DIR/scripts/board.py" --снять память-индекс-занят >/dev/null 2>&1 || true
    # Карточка о той же беде гаснет там же, где снят долг с доски; нет писателя —
    # сторож не падает.
    if [ -f "$PROJECT_DIR/scripts/alert-task.py" ]; then
        python3 "$PROJECT_DIR/scripts/alert-task.py" --resolve memory-commit:blocked </dev/null >/dev/null 2>&1 || true
    fi
else
    # «Коммитить нечего» и «гейты покраснели» — РАЗНЫЕ вещи, и владельцу их
    # нельзя называть одинаково. Живой случай 13.09.2026 в 00:20: демон увидел
    # временный файл пробы, взялся его коммитить, файл к тому моменту убрали —
    # и владелец получил тревогу «не прошли проверки», хотя все гейты прошли.
    # Его внимание — расходуемый ресурс (правило владельца 12.09), и тратить
    # его на исчезнувший файл нельзя.
    if nechego_kommitit "$(cat "$VYVOD" 2>/dev/null || true)"; then
        say "коммитить нечего: правка исчезла между обходом и коммитом — владельцу не пишу"
        # Счёт обнуляется и здесь (ревью 27.09, M-02): он копился только в
        # ветке отказа, а снимался только в ветке удачи. Любой другой выход
        # оставлял счёт выше порога, и о СЛЕДУЮЩЕМ, совсем новом отказе
        # владелец не узнавал никогда: ни «первое сообщение», ни «уже час».
        zabyt_neudachi
        sed 's/^/    /' $VYVOD | tail -5
        mkdir -p "$HEARTBEAT_DIR"
        : > "$HEARTBEAT_DIR/memory-commit"
        exit 0
    fi
    # Имя красного гейта — СМЕНЕ (доска, журнал): владельцу оно ничего не говорит
    # (16.11: «прополка_без_потерь» в канале), ему — что не сохранено и почему.
    # sed, а не grep|sed: пустой результат (отказ не гейтом) для grep — код 1,
    # и под set -e с pipefail он ронял сторожа до метки пульса.
    GATE_NAME="$(sed -n '/GATE FAIL/{s/.*GATE FAIL: //;p;q}' "$VYVOD")"
    # Сначала красный гейт: его текст может содержать слово index.lock (X2), и
    # тогда это всё равно гейт. Занятым индекс считается, только если гейт не
    # назван и git сказал свой точный текст отказа блокировки. Второй признак того
    # же «git занят другим процессом»: за время гейтов чужой коммит сдвинул HEAD,
    # и git отказывает «cannot lock ref 'HEAD'» — правка цела, повтор её донесёт.
    # HEAD ушёл от базы индекса — занятость и при названном гейте: гейт судил
    # дерево старой базы против нового HEAD (12.12 04:34 «карта_теряет_задачи»).
    # Обёртка: 4 — замок коммита занят, 5 — HEAD ушёл до замка.
    if [ "$COMMIT_RC" = 4 ] || [ "$COMMIT_RC" = 5 ] || [ "$(git rev-parse HEAD)" != "$BASE" ] \
        || { [ -z "$GATE_NAME" ] && grep -qE "index.lock': File exists|cannot lock ref 'HEAD'" "$VYVOD" 2>/dev/null; }; then
        # Отказ не гейта: счёт гейтов и их тревога не при чём, но
        # блокировка, которую никто не снимет, не должна молчать вечно.
        LOCK_ROW=$(cat "$LOCK_FILE" 2>/dev/null || echo 0)
        case "$LOCK_ROW" in ""|*[!0-9]*) LOCK_ROW=0 ;; esac
        LOCK_ROW=$((LOCK_ROW + 1))
        LOCK_MAX="${MEMORY_COMMIT_LOCK_MAX:-6}"
        printf '%s\n' "$LOCK_ROW" > "$LOCK_FILE" || say "счёт занятых индексов не записался"
        say "git занят другим процессом ($LOCK_ROW) — не отказ гейта, повторю на следующем обходе"
        if [ "$LOCK_ROW" -ge "$LOCK_MAX" ]; then
            python3 "$PROJECT_DIR/scripts/board.py" --сказать память-индекс-занят \
                "правка памяти не уходит в гит: индекс занят ${LOCK_ROW} обходов подряд" \
                >/dev/null 2>&1 || say "доска не приняла запись о долге"
            if [ "$LOCK_ROW" = "$LOCK_MAX" ] && [ -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
                HARNESS_SENDER=harness/demons/memory-commit.sh bash "$PROJECT_DIR/scripts/tg_send.sh" \
                    "Файлы памяти (${LJUDSKI:-записи}) не сохраняются в git: git занят другим процессом ${LOCK_ROW} обходов подряд. Долг записан смене на доску." --вид авария >/dev/null 2>&1 || true
            fi
        fi
        mkdir -p "$HEARTBEAT_DIR" && : > "$HEARTBEAT_DIR/memory-commit"
        exit 0
    fi
    say "коммит НЕ прошёл (гейты) — подробности ниже"
    sed 's/^/    /' $VYVOD | tail -20
    # Серия может состоять из РАЗНЫХ гейтов: владелец и доска слышат все, без
    # повторов — «a, a» читается как два отказа.

    # Счёт неудач ПОДРЯД. Владелец 27.09.2026 о прежнем тексте: «И написано
    # "разберусь". В итоге это доходит то того что разбираешься?» — не
    # доходило: за словом не стояло ни задачи в карте, ни второй попытки, и
    # если смена не читала канал, не разбирался никто.
    #
    # Правда в том, что вторая попытка ЕСТЬ: демон ходит каждые десять минут и
    # повторит сам, правка никуда не делась. Про это и говорим. А вот отказ,
    # который держится дольше порога, — уже беда: он виден смене на доске и
    # назван владельцу ОДИН раз, а не каждые десять минут (13 отказов за месяц
    # по журналу — редкость, но час красного гейта дал бы шесть сообщений).
    # Форма счёта проверяется ДО арифметики (M-03): `$(( "1 2" + 1 ))` — не
    # ошибка значения, а синтаксическая ошибка bash: она обрывает весь
    # составной if, сторож проскакивает свой exit 1, ставит метку пульса и
    # выходит нулём. Правка памяти при этом не в гите, а по метке и коду
    # возврата сторож выглядит здоровым — каждые десять минут.
    FAILS_ROW=$(cat "$FAILS_FILE" 2>/dev/null || echo 0)
    case "$FAILS_ROW" in ""|*[!0-9]*) FAILS_ROW=0 ;; esac
    FAILS_ROW=$((FAILS_ROW + 1))
    # Умолчание НИЖЕ загрузчика: стоя выше, оно сделало бы ключ мёртвым
    # ([[default-above-loader-kills-setting]]).
    FAILS_MAX="${MEMORY_COMMIT_FAILS_MAX:-6}"
    # Запись счёта не должна вставать МЕЖДУ отказом и словом владельцу:
    # нечитаемый файл (скажем, созданный однажды из-под root) ронял сторожа
    # под set -e до отправки, и владелец молчал обход за обходом (M-03).
    printf '%s\n' "$FAILS_ROW" > "$FAILS_FILE" || say "счёт неудач не записался"

    # Новая серия (в том числе после повреждённого счёта) — имена прежней не
    # наследует.
    [ "$FAILS_ROW" = 1 ] && rm -f "$GATES_FILE"
    if [ -n "$GATE_NAME" ] && ! grep -qxF "$GATE_NAME" "$GATES_FILE" 2>/dev/null; then
        printf '%s\n' "$GATE_NAME" >> "$GATES_FILE" || say "имя гейта не записалось"
    fi
    GATES_LIST="$(paste -sd, "$GATES_FILE" 2>/dev/null | sed 's/,/, /g' || true)"

    # Первый отказ — под капот: повтор уже назначен, владельцу решать нечего. Карточка —
    # прямо писателю: ключ --task дверь берёт только у аварии.
    if [ "$FAILS_ROW" = 1 ]; then
        FIRST_FAIL="Не сохранил в git файлы памяти: ${LJUDSKI:-записи} — их не пропустила проверка перед коммитом. Файлы целы, повторю сам на следующем обходе — делать ничего не нужно."
        [ ! -f "$PROJECT_DIR/scripts/alert-task.py" ] \
            || python3 "$PROJECT_DIR/scripts/alert-task.py" --key memory-commit:blocked --title "${FIRST_FAIL:0:110}" \
                --text "$FIRST_FAIL" </dev/null >/dev/null 2>&1 || say "карточка memory-commit:blocked: код $?"
        [ ! -x "$PROJECT_DIR/scripts/tg_send.sh" ] \
            || HARNESS_SENDER=harness/demons/memory-commit.sh bash "$PROJECT_DIR/scripts/tg_send.sh" "$FIRST_FAIL" --вид служебное >/dev/null 2>&1 || true
    fi

    if [ "$FAILS_ROW" -ge "$FAILS_MAX" ]; then
        # Долг на доску: стартовый отчёт смены её читает, и преемник увидит
        # беду, даже если канал никто не открывал.
        python3 "$PROJECT_DIR/scripts/board.py" --сказать память-не-коммитится \
            "правка памяти не уходит в гит ${FAILS_ROW} обходов подряд, красный гейт${GATES_LIST:+ «$GATES_LIST»}" \
            >/dev/null 2>&1 || say "доска не приняла запись о долге"
        if [ "$FAILS_ROW" = "$FAILS_MAX" ] && [ -x "$PROJECT_DIR/scripts/tg_send.sh" ]; then
            HARNESS_SENDER=harness/demons/memory-commit.sh bash "$PROJECT_DIR/scripts/tg_send.sh" \
                "Файлы памяти (${LJUDSKI:-записи}) не сохраняются в git уже ${FAILS_ROW} обходов подряд: проверка перед коммитом их не пропускает и сама не чинится. Долг записан смене на доску." --вид авария >/dev/null 2>&1 || true
        fi
    fi
    # Метка — про ПРОГОН, а не про удачу (M-05): обход состоялся и решение
    # принято. Без неё сторож пульса объявлял мёртвым живого сторожа уже на
    # двадцатой минуте красного гейта, и владелец получал два противоположных
    # сообщения об одном и том же.
    mkdir -p "$HEARTBEAT_DIR" && : > "$HEARTBEAT_DIR/memory-commit"
    exit 1
fi

mkdir -p "$HEARTBEAT_DIR"
: > "$HEARTBEAT_DIR/memory-commit"
