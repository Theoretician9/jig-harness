#!/usr/bin/env bash
# Проба Stop-хука stop_reminder.sh: «изменённых файлов без коммита» не считает
# файлы, которые пишут ДЕМОНЫ.
#
# Беда (3.4 отчёта соседней установки, 18.10.2026): хук горел каждый ход, потому
# что считал работой без коммита `память/.tasks-triaged` и `docs/приёмка/*` —
# их пишет и коммитит демон, смене там делать нечего. Сигнал, который горит
# всегда, учит себя не читать ([[a-signal-that-does-not-discriminate]]).
#
# Правило: пути демонов — ДАННЫЕ, ключ DAEMON_OWNED_PATHS в harness.conf
# (через пробел; путь, кончающийся «/», — каталог целиком). Нет ключа —
# считается всё, как раньше.
#
# Стенд: свой git-репозиторий, свои install.conf и harness.conf, свой LOG_DIR;
# PROJECT_DIR и LOG_DIR заданы и в окружении — скрипт читает конфиг ПОСЛЕ
# окружения ([[the-probe-played-on-production]]). Каждый случай — свежий
# каталог mktemp -d.
#
# Дверь для мутаций: STOP_REMINDER_UNDER_TEST — путь к испорченной копии.
#
#   bash scripts/hooks/test_stop_reminder.sh
set -uo pipefail

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
HOOK="${STOP_REMINDER_UNDER_TEST:-$HERE/stop_reminder.sh}"
[ -f "$HOOK" ] || { echo "ПРОБА СЛОМАНА: нет $HOOK"; exit 1; }

# Хук берёт конфиг только своей дверью (АР-3): HARNESS_CONF/HARNESS_INSTALL_CONF из
# окружения он не слушает, а настоящий файл хука пошёл бы на паспорт машины и её LOG_DIR.
# Поэтому зовём КОПИЮ хука вне PROJECT_DIR машины (с lib/ и deploy_guard.py рядом, как в
# раскладке) и называем паспорт стенда HARNESS_DOOR_STAND_HOME. HARNESS_INSTALL_CONF и
# HARNESS_CONF стенда остаются в окружении для детей хука (work-queue.py и др.).
SRC_SCRIPTS="$HERE/.."
[ -d "$SRC_SCRIPTS/lib" ] || SRC_SCRIPTS="$HERE/../scripts"
HOOK_SRC="$HOOK"
door_copy() {  # $1 — каталог копии: hooks/stop_reminder.sh, lib/, deploy_guard.py
    mkdir -p "$1/hooks"
    cp -r "$SRC_SCRIPTS/lib" "$1/lib"
    cp "$SRC_SCRIPTS/deploy_guard.py" "$1/"
    # Единый судья класса путей (ревью ЕЖ п. 6) лежит рядом, как в раскладке; пока его
    # нет, копировать нечего — случаи судьи ниже красные.
    [ -f "$SRC_SCRIPTS/service-only-diff.py" ] && cp "$SRC_SCRIPTS/service-only-diff.py" "$1/"
    cp "$HOOK_SRC" "$1/hooks/stop_reminder.sh"
}
DOOR_COPY=$(mktemp -d)
door_copy "$DOOR_COPY"
HOOK="$DOOR_COPY/hooks/stop_reminder.sh"
STAND_HOOK=""   # своя копия хука стенда (ворота-заглушка рядом с ней); пусто — общая

DIRTY_WORDS="изменённых файлов без коммита"
bad=0
total=0
STANDS=()
cleanup() {
    local d
    for d in "${STANDS[@]}"; do rm -rf "$d"; done
    rm -rf "$DOOR_COPY"
}
trap cleanup EXIT

# Стенд в главной оболочке: из $(…) список STANDS не вернулся бы.
# $1 — строка ключа для harness.conf (пусто — ключа нет вовсе).
new_stand() {
    T=$(mktemp -d)
    STANDS+=("$T")
    STAND_HOOK=""
    local R="$T/repo"
    mkdir -p "$R/память" "$R/docs/приёмка" "$R/docs/приёмка-старая" "$R/scripts" "$T/log"
    printf 'разобрано\n' > "$R/память/.tasks-triaged"
    printf 'очередь\n' > "$R/docs/приёмка/очередь-владельца.md"
    printf 'старое\n' > "$R/docs/приёмка-старая/запись.md"
    printf 'true\n' > "$R/scripts/work.sh"
    git -C "$T" init -q -b master repo
    git -C "$R" config user.name стенд
    git -C "$R" config user.email stand@example.invalid
    git -C "$R" add -A
    git -C "$R" commit -q -m 'стенд'
    printf 'PROJECT_DIR="%s"\nLOG_DIR="%s/log"\n' "$R" "$T" > "$T/install.conf"
    printf '%s\n' "${1:-}" > "$T/harness.conf"
}

touch_file() { printf 'правка\n' >> "$T/repo/$1"; }

# Прогон хука: печатает stderr, код — в $T/rc.
# Направление закреплено за линией карты стенда (h): хук зовёт work-queue.py, а тот
# под чужим HARNESS_ACTIVE_LINE («продукт») искал бы задачи вне стенда и молчал.
run_hook() {
    local rc=0 out in="${PAYLOAD:-}"
    [ -n "$in" ] || in='{}'
    out=$(cd "$T" && printf '%s' "$in" | env -u HANDOVER_MAX_AGE_MIN -u DEVMAP_TRACE_FRESH_MIN \
            -u STOP_REMINDER_REPEAT_MIN -u STOP_REMINDER_COUNT_STEP \
            HARNESS_ACTIVE_LINE=h HARNESS_DOOR_STAND_HOME="$T" \
            HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
            PROJECT_DIR="$T/repo" LOG_DIR="$T/log" \
            timeout 60 bash "${STAND_HOOK:-$HOOK}" 2>&1 >/dev/null) || rc=$?
    printf '%s' "$rc" > "$T/rc"
    printf '%s' "$out"
}

verdict() {  # $1 = 1 (верно) / 0, $2 = имя, $3 = подробность
    total=$((total + 1))
    if [ "$1" = 1 ]; then
        echo "  ок    $2"
    else
        echo "  ПЛОХО $2${3:+ — $3}"
        bad=$((bad + 1))
    fi
}

KEY='DAEMON_OWNED_PATHS="память/.tasks-triaged docs/приёмка/"'

# ── БОЛЬНОЙ СЛУЧАЙ: изменён только файл демона ─────────────────────────────
new_stand "$KEY"
touch_file "память/.tasks-triaged"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS" && echo 0 || echo 1)" \
    "БОЛЬНОЙ 3.4: изменён только память/.tasks-triaged (пишет демон) — не «работа без коммита»" \
    "хук сказал: $(printf '%s' "$out" | grep "$DIRTY_WORDS")"
verdict "$([ "$(cat "$T/rc")" = 0 ] && echo 1 || echo 0)" \
    "БОЛЬНОЙ 3.4: других хвостов нет — ход закончен (код 0)" "код $(cat "$T/rc")"

# ── БОЛЬНОЙ СЛУЧАЙ: каталог демона (кириллический путь — git его экранирует) ─
new_stand "$KEY"
touch_file "docs/приёмка/очередь-владельца.md"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS" && echo 0 || echo 1)" \
    "БОЛЬНОЙ 3.4: файл каталога docs/приёмка/ — не «работа без коммита»" \
    "хук сказал: $(printf '%s' "$out" | grep "$DIRTY_WORDS")"

# ── сосед: правка смены считается, как раньше ──────────────────────────────
new_stand "$KEY"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS: 1\$" && echo 1 || echo 0)" \
    "правка смены (scripts/work.sh) — «изменённых файлов без коммита: 1»" \
    "хук сказал: ${out:-ничего}"

# ── сосед: смесь — считается только правка смены ──────────────────────────
new_stand "$KEY"
touch_file "память/.tasks-triaged"
touch_file "docs/приёмка/очередь-владельца.md"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS: 1\$" && echo 1 || echo 0)" \
    "смесь из двух файлов демонов и правки смены — счёт 1" \
    "хук сказал: $(printf '%s' "$out" | grep "$DIRTY_WORDS")"

# ── сосед: каталог по префиксу, а не по началу строки ──────────────────────
new_stand "$KEY"
touch_file "docs/приёмка-старая/запись.md"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS: 1\$" && echo 1 || echo 0)" \
    "docs/приёмка-старая/ — не каталог docs/приёмка/, считается" \
    "хук сказал: ${out:-ничего}"

# ── сосед: список — данные; ключа нет — не исключается ничего ──────────────
new_stand ""
touch_file "память/.tasks-triaged"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS: 1\$" && echo 1 || echo 0)" \
    "ключа DAEMON_OWNED_PATHS нет — файл считается, список не вшит в код" \
    "хук сказал: ${out:-ничего}"

# ── Е.1: служебные отметки разбора — в классе ключа настоящего harness.conf ──
# Спека тяжёлых прогонов, раздел Е.1: отметки разбора пишут механизмы, коммитит
# демон памяти пачкой. Ловит поломку «ключ в harness.conf не дополнен»: тогда демон
# коммитил бы их как правку владельца, а stop-хук звал бы их работой смены. Ключ
# берётся из НАСТОЯЩЕГО конфига проекта (в пакете — harness/config рядом с hooks/).
REAL_CONF="$HERE/../../harness/config/harness.conf"
[ -f "$REAL_CONF" ] || REAL_CONF="$HERE/../config/harness.conf"
REAL_KEY=$(grep -m1 '^DAEMON_OWNED_PATHS=' "$REAL_CONF" 2>/dev/null || true)
for mark in .orders-processed .details-triaged .указания-разобрано; do
    new_stand "$REAL_KEY"
    printf 'отметка\n' > "$T/repo/память/$mark"
    git -C "$T/repo" add -- "память/$mark"
    git -C "$T/repo" commit -q -m "отметка $mark"
    touch_file "память/$mark"
    out=$(run_hook)
    verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS" && echo 0 || echo 1)" \
        "Е.1: память/$mark в DAEMON_OWNED_PATHS настоящего harness.conf — не «работа без коммита»" \
        "ключ: ${REAL_KEY:-нет}; хук сказал: $(printf '%s' "$out" | grep "$DIRTY_WORDS")"
done

# ── Е/Ж: класс путей судит ОДИН судья — service-only-diff.py --путь (ревью ЕЖ п. 6) ──
# Поломка: хук держит свой разбор ключа (встроенный python), а memory-commit.sh и
# Ж — свои; правило класса расходится молча. Стенд: копия хука с подставным судьёй,
# который отвечает НАОБОРОТ ключу (scripts/work.sh — в классе, .tasks-triaged — нет)
# и пишет каждый вызов. Хук со своим разбором ключа красит оба случая; хук, который
# зовёт судью, — нет. Правильность самого судьи судит scripts/test_service_only_diff.py.
JUDGE_DOOR=$(mktemp -d)
STANDS+=("$JUDGE_DOOR")
door_copy "$JUDGE_DOOR"
cat > "$JUDGE_DOOR/service-only-diff.py" <<'PY'
import os, sys
args = sys.argv[1:]
paths = [p for p in sys.stdin.read().split("\0") if p] if args == ["--пути"] else args[1:]
with open(os.path.join(os.environ["LOG_DIR"], "judge-calls.txt"), "a", encoding="utf-8") as fh:
    fh.write(" ".join([args[0], *paths]) + "\n")
if os.path.exists(os.path.join(os.environ["LOG_DIR"], "judge-broken")):
    sys.exit(1)
foreign = [p for p in paths if p != "scripts/work.sh"]
sys.stdout.write("".join(p + "\0" for p in foreign))
sys.exit(1 if foreign else 0)
PY
new_stand "$KEY"
STAND_HOOK="$JUDGE_DOOR/hooks/stop_reminder.sh"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS" && echo 0 || echo 1)" \
    "судья: scripts/work.sh, который судья назвал классом, — не «работа без коммита»" \
    "хук сказал: $(printf '%s' "$out" | grep "$DIRTY_WORDS")"
verdict "$(grep -qxF -- '--пути scripts/work.sh' "$T/log/judge-calls.txt" 2>/dev/null && echo 1 || echo 0)" \
    "судья: хук спросил судью «--пути» о scripts/work.sh" \
    "вызовы судьи: $(tr '\n' ';' < "$T/log/judge-calls.txt" 2>/dev/null || echo нет)"
new_stand "$KEY"
STAND_HOOK="$JUDGE_DOOR/hooks/stop_reminder.sh"
touch_file "память/.tasks-triaged"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -q "$DIRTY_WORDS: 1\$" && echo 1 || echo 0)" \
    "судья: память/.tasks-triaged, который судья назвал не классом, — «изменённых без коммита: 1»" \
    "хук сказал: ${out:-ничего}"

# Судья падает без ответа — считается всё: молчание сломанного судьи не прячет работу.
new_stand "$KEY"
STAND_HOOK="$JUDGE_DOOR/hooks/stop_reminder.sh"
: > "$T/log/judge-broken"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$(grep -q "$DIRTY_WORDS: 1\$" <<< "$out" && echo 1 || echo 0)" \
    "судья сломан: ответа нет — файл считается" "хук сказал: ${out:-ничего}"

# Беда: судья запускался на каждый изменённый файл, и при сотнях файлов хук убивал
# срок settings.json раньше метки конца хода. Судятся запуски, а не секунды: секунды
# меряли бы машину.
new_stand "$KEY"
STAND_HOOK="$JUDGE_DOOR/hooks/stop_reminder.sh"
for i in $(seq 300); do printf 'x\n' > "$T/repo/scripts/много $i.sh"; done
git -C "$T/repo" add -A
git -C "$T/repo" commit -q -m 'много файлов'
for i in $(seq 300); do printf 'правка\n' >> "$T/repo/scripts/много $i.sh"; done
out=$(run_hook)
calls=$(grep -c '' "$T/log/judge-calls.txt" 2>/dev/null)
verdict "$([ "$calls" = 1 ] && echo 1 || echo 0)" \
    "300 изменённых файлов — судья запущен один раз" "запусков: ${calls:-0}"
verdict "$(grep -q "$DIRTY_WORDS: 300\$" <<< "$out" && echo 1 || echo 0)" \
    "300 изменённых файлов — сосчитаны все" "хук сказал: $(printf '%s' "$out" | grep "$DIRTY_WORDS")"

# ══ «СЛЕДУЮЩАЯ РАБОТА» не называет сделанную задачу (п.6 отчёта чужого сервера 25.10) ══
# Беда: хук после каждого хода писал «<id> — внимание владельца: «первым
# делом» — бери её» про карточку в test (выкачена, ждёт проверки владельца).
# За смену ~20 раз. Сигнал истинен и у здоровой системы — сведений не несёт
# ([[a-signal-that-does-not-discriminate]]).
# Правило: test без провала проверки хук «бери её» не называет — даже со
# словом владельца и незакрытыми пунктами чеклиста; wip, plan и test с
# провалом проверки — называет.
# Стенд: копия прибора очереди (work-queue.py + lib/) в scripts/ стенда — хук
# зовёт его оттуда; своя карта, свой журнал внимания в LOG_DIR стенда.
# Дверь для мутаций: STOP_REMINDER_QUEUE_UNDER_TEST — путь к копии прибора.
QUEUE_SRC="${STOP_REMINDER_QUEUE_UNDER_TEST:-}"
if [ -z "$QUEUE_SRC" ]; then
    for cand in "$HERE/../work-queue.py" "$HERE/../scripts/work-queue.py"; do
        [ -f "$cand" ] && { QUEUE_SRC="$cand"; break; }
    done
fi
QUEUE_LIB="$(dirname "$(readlink -f "$HERE/../work-queue.py" 2>/dev/null || true)")/lib"
[ -d "$QUEUE_LIB" ] || QUEUE_LIB="$HERE/../scripts/lib"
[ -f "$QUEUE_SRC" ] && [ -d "$QUEUE_LIB" ] \
    || { echo "ПРОБА СЛОМАНА: нет прибора очереди ($QUEUE_SRC) или lib ($QUEUE_LIB)"; exit 1; }

ATTENTION_ID="1790000000.5"

# $1 — YAML карточки (одна задача, отступ 4). Стенд с картой, закоммиченной,
# чтобы хвост «изменённых файлов без коммита» не смешивался со случаем.
queue_stand() {
    new_stand ""
    local R="$T/repo"
    cp "$QUEUE_SRC" "$R/scripts/work-queue.py"
    cp -r "$QUEUE_LIB" "$R/scripts/lib"
    # Байткод не коммитим: прибор перепишет .pyc, и «без коммита» смешается со случаем.
    rm -rf "$R/scripts/lib/__pycache__"
    printf 'queue: []\nlines:\n- id: h\n  tasks:\n%s\n' "$1" > "$R/dev-map.yaml"
    printf '{"id": "%s", "слово": "первым делом"}\n' "$ATTENTION_ID" > "$T/log/внимание.jsonl"
    git -C "$R" add -A
    git -C "$R" commit -q -m 'карта стенда'
}

card() {  # $1 id, $2 status, $3 доп. строки (уже с отступом)
    printf '  - id: %s\n    status: %s\n    источник: "inbox:%s"\n    checklist:\n    - label: выкатить\n      done: false\n    - label: проверить на живом\n      done: false\n%s' \
        "$1" "$2" "$ATTENTION_ID" "${3:-}"
}

names_it() {  # $1 вывод, $2 id → 1 если хук велит «бери её» про эту карточку
    printf '%s' "$1" | grep -F -- "$2" | grep -qF "бери её" && echo 1 || echo 0
}

# ── БОЛЬНОЙ СЛУЧАЙ п.6: test, слово владельца «первым делом», пункты открыты ─
queue_stand "$(card pr.vykachena test)"
out=$(run_hook)
verdict "$([ "$(names_it "$out" pr.vykachena)" = 0 ] && echo 1 || echo 0)" \
    "БОЛЬНОЙ п.6: задача в test (ждёт проверки владельца) — «бери её» нет" \
    "хук сказал: $(printf '%s' "$out" | grep -F pr.vykachena)"

# ── тот же test без слова владельца — тоже молчит ─────────────────────────
queue_stand "$(card pr.vykachena test)"
: > "$T/log/внимание.jsonl"
out=$(run_hook)
verdict "$([ "$(names_it "$out" pr.vykachena)" = 0 ] && echo 1 || echo 0)" \
    "задача в test без слова владельца — «бери её» нет" \
    "хук сказал: $(printf '%s' "$out" | grep -F pr.vykachena)"

# ── соседи: начатая и плановая работа называются ──────────────────────────
queue_stand "$(card pr.nachata wip)"
out=$(run_hook)
verdict "$(names_it "$out" pr.nachata)" \
    "задача в wip — хук называет её «бери её»" "хук сказал: ${out:-ничего}"

queue_stand "$(card pr.v-plane plan)"
out=$(run_hook)
verdict "$(names_it "$out" pr.v-plane)" \
    "задача в plan — хук называет её «бери её»" "хук сказал: ${out:-ничего}"

# ── сосед: test с провалом проверки — починка за сменой, называется ────────
queue_stand "$(card pr.provalena test '    провал_проверки: "смоук красный"
')"
out=$(run_hook)
verdict "$(names_it "$out" pr.provalena)" \
    "задача в test с провалом проверки — хук называет её «бери её»" "хук сказал: ${out:-ничего}"

# ══ wip со свежим следом — «идёт», а не «доведи до test» ══════════════════════
# Беда: хук требовал «доведи до test или назови блокер» и «бери её» от задачи,
# по которой смена только что закоммитила, — сигнал горел каждый ход.
# Правило: след (коммит с трейлером Dev-Map: <id> или правка
# .tasks/<id>/журнал.md) не старше DEVMAP_TRACE_FRESH_MIN (умолчание 120) —
# строка «· идёт: <id>, последний след N мин назад»; поле blocked — строка
# «· ждёт: <id> — <текст>»; без следа и блокера — «доведи до test». Строки «·»
# ход не держат: код 0.
NOTE_RE='· идёт: %s, последний след [0-9]+ мин назад'

journal_aged() {  # $1 id, $2 возраст правки журнала в секундах
    mkdir -p "$T/repo/.tasks/$1"
    printf 'шаг\n' > "$T/repo/.tasks/$1/журнал.md"
    touch -d "@$(( $(date +%s) - $2 ))" "$T/repo/.tasks/$1/журнал.md"
}

# Вердикт «идёт»: строка «идёт» есть, «доведи» и «бери её» про задачу нет, код 0.
judge_active() {  # $1 вывод, $2 id, $3 имя случая
    # shellcheck disable=SC2059
    verdict "$(printf '%s' "$1" | grep -qE "$(printf "$NOTE_RE" "$2")" && echo 1 || echo 0)" \
        "$3 — «· идёт: $2, последний след N мин назад»" "хук сказал: ${1:-ничего}"
    verdict "$(printf '%s' "$1" | grep -qF "доведи до test" && echo 0 || echo 1)" \
        "$3 — нет «доведи до test»" "хук сказал: $(printf '%s' "$1" | grep -F "доведи")"
    verdict "$([ "$(names_it "$1" "$2")" = 0 ] && echo 1 || echo 0)" \
        "$3 — нет «бери её»" "хук сказал: $(printf '%s' "$1" | grep -F "бери её")"
    verdict "$([ "$(cat "$T/rc")" = 0 ] && echo 1 || echo 0)" \
        "$3 — только строки «·», ход закончен (код 0)" "код $(cat "$T/rc"), хук сказал: ${1:-ничего}"
}

judge_abandoned() {  # $1 вывод, $2 id, $3 имя случая
    verdict "$(printf '%s' "$1" | grep -qF "1 задач(и) в статусе wip — доведи до test или назови блокер" && echo 1 || echo 0)" \
        "$3 — «доведи до test или назови блокер»" "хук сказал: ${1:-ничего}"
    verdict "$(printf '%s' "$1" | grep -qF "идёт: $2" && echo 0 || echo 1)" \
        "$3 — строки «идёт» нет" "хук сказал: $(printf '%s' "$1" | grep -F "идёт:")"
    verdict "$([ "$(cat "$T/rc")" = 2 ] && echo 1 || echo 0)" \
        "$3 — ход держится (код 2)" "код $(cat "$T/rc")"
}

# ── свежий коммит с трейлером Dev-Map ─────────────────────────────────────
queue_stand "$(card pr.idet wip)"
git -C "$T/repo" commit -q --allow-empty -m 'шаг работы' -m 'Dev-Map: pr.idet'
judge_active "$(run_hook)" pr.idet "свежий коммит с трейлером Dev-Map"

# ── свежая правка журнала без коммита ─────────────────────────────────────
queue_stand "$(card pr.idet wip)"
journal_aged pr.idet 300
judge_active "$(run_hook)" pr.idet "журнал задачи правлен 5 мин назад, коммита нет"

# ── граница порога: след ровно 120 мин назад — ещё идёт ───────────────────
queue_stand "$(card pr.idet wip)"
journal_aged pr.idet $(( 120 * 60 + 20 ))
judge_active "$(run_hook)" pr.idet "граница: след 120 мин назад (порог 120)"

# ── за границей: 121 мин — брошена ────────────────────────────────────────
queue_stand "$(card pr.idet wip)"
journal_aged pr.idet $(( 121 * 60 + 20 ))
judge_abandoned "$(run_hook)" pr.idet "за границей: след 121 мин назад"

# ── брошенная: следа нет вовсе ────────────────────────────────────────────
queue_stand "$(card pr.broshena wip)"
judge_abandoned "$(run_hook)" pr.broshena "брошенная wip без следа"

# ── порог — данные: DEVMAP_TRACE_FRESH_MIN=10, след 30 мин — брошена ──────
queue_stand "$(card pr.idet wip)"
printf 'DEVMAP_TRACE_FRESH_MIN=10\n' > "$T/harness.conf"
journal_aged pr.idet $(( 30 * 60 ))
judge_abandoned "$(run_hook)" pr.idet "порог из конфига 10 мин, след 30 мин"

# ── блокер в карточке — «ждёт», ход не держится ───────────────────────────
queue_stand "$(card pr.zhdet wip '    blocked: "ждёт ответа владельца"
')"
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -qF "· ждёт: pr.zhdet — ждёт ответа владельца" && echo 1 || echo 0)" \
    "блокер — «· ждёт: pr.zhdet — ждёт ответа владельца»" "хук сказал: ${out:-ничего}"
verdict "$(printf '%s' "$out" | grep -qF "доведи до test" && echo 0 || echo 1)" \
    "блокер — нет «доведи до test»" "хук сказал: $(printf '%s' "$out" | grep -F "доведи")"
verdict "$([ "$(cat "$T/rc")" = 0 ] && echo 1 || echo 0)" \
    "блокер — только строки «·», код 0" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ══ Неотправленные коммиты: напоминание судят ворота, согласие — только кнопка ══
# Слово владельца 05.11.2026: «все вопросы по поводу моего Да должны приходить
# кнопками в телегу». Хук спрашивает ворота без --просить (кнопку просит только
# дверь) и при отказе ведёт к ask-consent, а не к «спроси да» текстом.
# Ворота стенда — заглушка: пишет свои доводы, отвечает кодом из файла. Хук зовёт ворота
# рядом с СОБОЙ (readlink -f), поэтому заглушка лежит в своей копии хука стенда.
push_stand() {  # $1 = код ворот стенда
    new_stand "$KEY"
    local R="$T/repo"
    door_copy "$T/door"
    cat > "$T/door/deploy_guard.py" <<'PYEOF'
import pathlib, sys
стенд = pathlib.Path(__file__).resolve().parents[1]
(стенд / "guard-args").write_text(" ".join(sys.argv[1:]), encoding="utf-8")
sys.exit(int((стенд / "guard-rc").read_text()))
PYEOF
    STAND_HOOK="$T/door/hooks/stop_reminder.sh"
    printf '%s' "$1" > "$T/guard-rc"
    git init -q --bare -b master "$T/remote.git"
    git -C "$R" remote add origin "$T/remote.git"
    git -C "$R" push -q -u origin master 2>/dev/null
    git -C "$R" commit -q --allow-empty -m 'неотправленный'
}

push_stand 1
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -qF 'нужна кнопка «Да» владельца' \
        && printf '%s' "$out" | grep -qF 'ask-consent.py --вид пуш' && echo 1 || echo 0)" \
    "пуш: ворота закрыты — напоминание ведёт к кнопке через ask-consent" "хук сказал: ${out:-ничего}"
verdict "$(printf '%s' "$out" | grep -qF 'сторож выката: можно' && echo 0 || echo 1)" \
    "пуш: ворота закрыты — «можно» не сказано" "хук сказал: ${out:-ничего}"
verdict "$([ "$(cat "$T/guard-args" 2>/dev/null)" = "--действие push --только-согласие" ] && echo 1 || echo 0)" \
    "пуш: ворота спрошены без --просить — хук кнопку не просит" "доводы: $(cat "$T/guard-args" 2>/dev/null || echo 'ворота не спрошены')"

push_stand 0
out=$(run_hook)
verdict "$(printf '%s' "$out" | grep -qF '1 коммит(ов) — git push (сторож выката: можно)' && echo 1 || echo 0)" \
    "пуш: ворота открыты — «git push (сторож выката: можно)»" "хук сказал: ${out:-ничего}"

# ── БОЛЬНОЙ СЛУЧАЙ 19.11 18:30: ротация в ходу — хук хода не держит ─────────
# «/clear» ждёт тишины панели; хвосты хука (здесь — правка без коммита) держали бы
# ход открытым и звали к следующей работе поперёк поручения ротации.
rotation_line() {  # $1 = событие, $2 = секунд назад
    printf '{"ts":"%s","event":"%s","session":"s1","detail":"стенд"}\n' \
        "$(date -Is -d "@$(( $(date +%s) - $2 ))")" "$1" >> "$T/log/rotation.jsonl"
}
new_stand "$KEY"
touch_file "scripts/work.sh"
rotation_line rotate_command 60
out=$(run_hook)
verdict "$([ "$(cat "$T/rc")" = 0 ] && echo 1 || echo 0)" \
    "БОЛЬНОЙ 19.11: ротация в ходу — хук хода не держит (код 0)" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
verdict "$([ -s "$T/log/turn-end.stamp" ] && echo 1 || echo 0)" \
    "БОЛЬНОЙ 19.11: ротация в ходу — метка конца хода для сторожа стоит" "метки $T/log/turn-end.stamp нет"
# Сосед: ротация отменена дверью — хвосты снова держат ход.
new_stand "$KEY"
touch_file "scripts/work.sh"
rotation_line rotate_command 300
rotation_line rotate_refused 60
out=$(run_hook)
verdict "$([ "$(cat "$T/rc")" = 2 ] && printf '%s' "$out" | grep -q "$DIRTY_WORDS" && echo 1 || echo 0)" \
    "ротация отменена дверью — хвосты держат ход, как без ротации (код 2)" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Метка конца хода по сессии (спека 14): две смены — две метки ──────────
# Сторож судит дорабатывающую по turn-end.<sid>.stamp: общая метка одной смены
# подтвердила бы конец хода другой. Имя файла не берётся из ввода как есть.
new_stand "$KEY"
out=$(PAYLOAD='{"session_id":"5e55-abc_1"}' run_hook)
verdict "$([ "$(cat "$T/rc")" = 0 ] && [ -s "$T/log/turn-end.5e55-abc_1.stamp" ] && echo 1 || echo 0)" \
    "метка конца хода пишется по сессии (turn-end.<sid>.stamp)" "код $(cat "$T/rc"), в log: $(ls "$T/log" | tr '\n' ' ')"
verdict "$([ -s "$T/log/turn-end.stamp" ] && echo 1 || echo 0)" \
    "общая метка конца хода остаётся рядом с меткой сессии" "метки $T/log/turn-end.stamp нет"
new_stand "$KEY"
out=$(PAYLOAD='{"session_id":"../../x"}' run_hook)
verdict "$(find "$T" -name '*x.stamp' -o -name 'x' -o -name 'turn-end.*.*.stamp' | grep -q . && echo 0 || echo 1)" \
    "session_id «../../x» в имя метки не попадает" "найдено: $(find "$T" -name '*x.stamp' -o -name 'x' | tr '\n' ' ')"
verdict "$([ "$(ls "$T/log" | grep -c '^turn-end\.')" = 1 ] && [ -s "$T/log/turn-end.stamp" ] && echo 1 || echo 0)" \
    "негодный session_id — только общая метка" "в log: $(ls "$T/log" | tr '\n' ' ')"

# ══ Повтор без нового — молчание (Г-2, отдел оптимизации токенов) ════════════
# Беда (замер 28.11.2026): хук возвращал «=== перед завершением ===» с теми же
# пунктами ~73 раза в сутки; каждый ответ смены на него — полный шаг ~365 тыс.
# контекста: 107 шагов, 9,1 $/сутки. Повтор уже сказанного сведений не несёт
# ([[a-signal-that-does-not-discriminate]]).
# Правило: хук МОЛЧИТ (код 0, ни строки), если набор пунктов по существу тот же,
# что он уже сказал. Говорит снова, когда: появился пункт нового вида (ключ —
# строка с числами, заменёнными на «#»); счётчик хвоста («N коммит(ов)», «без
# коммита: N», «N задач(и) в wip») вырос от сказанного не меньше чем на
# STOP_REMINDER_COUNT_STEP (harness.conf, умолчание 5); со дня сказанного прошло
# STOP_REMINDER_REPEAT_MIN минут (умолчание 60). Протухшая передача говорит
# ВСЕГДА. Метка сказанного — $LOG_DIR/stop-reminder.seen, время сказанного — её
# mtime; хвостов нет вовсе — метка снимается. Молчание — конец хода: метка
# turn-end.stamp для сторожа ставится.
# Дверь для мутаций прежняя: STOP_REMINDER_UNDER_TEST.
SEEN_NAME="stop-reminder.seen"
HEADER="=== перед завершением ==="

says() {  # $1 вывод → 1, если хук сказал и держит ход (код 2, заголовок)
    [ "$(cat "$T/rc")" = 2 ] && printf '%s' "$1" | grep -qF "$HEADER" && echo 1 || echo 0
}
silent() {  # $1 вывод → 1, если хук молчит: код 0 и ни строки
    [ "$(cat "$T/rc")" = 0 ] && [ -z "$1" ] && echo 1 || echo 0
}
seen_aged() {  # $1 — сколько секунд назад хук «сказал» (mtime метки)
    touch -d "@$(( $(date +%s) - $1 ))" "$T/log/$SEEN_NAME" 2>/dev/null
}

# ── БОЛЬНОЙ Г-2: тот же набор второй раз — молчит ─────────────────────────
new_stand "$KEY"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$(says "$out")" "Г-2: первый показ хвоста — говорит (код 2)" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
rm -f "$T/log/turn-end.stamp"
out=$(run_hook)
verdict "$(silent "$out")" \
    "БОЛЬНОЙ Г-2: тот же набор второй раз — молчит (код 0, ни строки)" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
verdict "$([ -s "$T/log/turn-end.stamp" ] && echo 1 || echo 0)" \
    "Г-2: молчание — конец хода, метка turn-end.stamp для сторожа стоит" "метки $T/log/turn-end.stamp нет"

# ── Г-2: метка сказанного — в своём каталоге стенда, не в дереве, не на машине ─
REAL_SEEN="/var/log/harness/$SEEN_NAME"
real_before=$(stat -c %Y "$REAL_SEEN" 2>/dev/null || echo нет)
new_stand "$KEY"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$([ -s "$T/log/$SEEN_NAME" ] && echo 1 || echo 0)" \
    "Г-2: метка сказанного — \$LOG_DIR стенда/$SEEN_NAME" "в log: $(ls "$T/log" | tr '\n' ' ')"
verdict "$([ "$(git -C "$T/repo" status --porcelain | wc -l)" = 1 ] && echo 1 || echo 0)" \
    "Г-2: метка не в дереве проекта — в git status только правка смены" \
    "git status: $(git -C "$T/repo" status --porcelain | tr '\n' ';')"
verdict "$([ "$(stat -c %Y "$REAL_SEEN" 2>/dev/null || echo нет)" = "$real_before" ] && echo 1 || echo 0)" \
    "Г-2: метка машины $REAL_SEEN не тронута стендом" "было $real_before, стало $(stat -c %Y "$REAL_SEEN" 2>/dev/null || echo нет)"

# ── Г-2: новый пункт — говорит ────────────────────────────────────────────
push_stand 0
out=$(run_hook)
verdict "$(says "$out")" "Г-2 новый пункт: первый показ (1 коммит) — говорит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
out=$(run_hook)
verdict "$(silent "$out")" "Г-2 новый пункт: тот же набор — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$([ "$(says "$out")" = 1 ] && printf '%s' "$out" | grep -qF "$DIRTY_WORDS: 1" && echo 1 || echo 0)" \
    "Г-2 новый пункт: появилась правка без коммита — говорит, пункт назван" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Г-2: счётчик коммитов вырос на 1 — молчит (умолчание шага 5) ───────────
push_stand 0
out=$(run_hook)
git -C "$T/repo" commit -q --allow-empty -m 'ещё неотправленный'
out=$(run_hook)
verdict "$(silent "$out")" \
    "Г-2 счётчик: 1 → 2 коммит(ов), шаг по умолчанию 5 — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Г-2: шаг счётчика — данные (STOP_REMINDER_COUNT_STEP=2) ────────────────
push_stand 0
printf 'STOP_REMINDER_COUNT_STEP=2\n' >> "$T/harness.conf"
out=$(run_hook)
git -C "$T/repo" commit -q --allow-empty -m 'н2'
git -C "$T/repo" commit -q --allow-empty -m 'н3'
out=$(run_hook)
verdict "$([ "$(says "$out")" = 1 ] && printf '%s' "$out" | grep -qF '3 коммит(ов)' && echo 1 || echo 0)" \
    "Г-2 счётчик: шаг 2 из harness.conf, 1 → 3 — говорит «3 коммит(ов)»" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
git -C "$T/repo" commit -q --allow-empty -m 'н4'
out=$(run_hook)
verdict "$(silent "$out")" \
    "Г-2 счётчик: точка отсчёта — сказанное (3), 3 → 4 при шаге 2 — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Г-2: прошло N минут — говорит; меньше N — молчит ─────────────────────
new_stand "$KEY"
printf 'STOP_REMINDER_REPEAT_MIN=5\n' >> "$T/harness.conf"
touch_file "scripts/work.sh"
out=$(run_hook)
seen_aged $(( 6 * 60 ))
out=$(run_hook)
verdict "$(says "$out")" \
    "Г-2 срок: STOP_REMINDER_REPEAT_MIN=5, сказано 6 мин назад — говорит снова" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
seen_aged $(( 4 * 60 ))
out=$(run_hook)
verdict "$(silent "$out")" \
    "Г-2 срок: STOP_REMINDER_REPEAT_MIN=5, сказано 4 мин назад — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
new_stand "$KEY"
touch_file "scripts/work.sh"
out=$(run_hook)
seen_aged $(( 59 * 60 ))
out=$(run_hook)
verdict "$(silent "$out")" \
    "Г-2 срок: ключа нет (умолчание 60), сказано 59 мин назад — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
seen_aged $(( 61 * 60 ))
out=$(run_hook)
verdict "$(says "$out")" \
    "Г-2 срок: ключа нет (умолчание 60), сказано 61 мин назад — говорит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Г-2: хвост закрыт и вернулся — говорит (метка снята на чистом ходе) ────
new_stand "$KEY"
touch_file "scripts/work.sh"
out=$(run_hook)
git -C "$T/repo" commit -q -am 'закрыл хвост'
out=$(run_hook)
verdict "$([ "$(cat "$T/rc")" = 0 ] && [ ! -e "$T/log/$SEEN_NAME" ] && echo 1 || echo 0)" \
    "Г-2: хвостов нет — код 0, метка сказанного снята" "код $(cat "$T/rc"), в log: $(ls "$T/log" | tr '\n' ' ')"
touch_file "scripts/work.sh"
out=$(run_hook)
verdict "$(says "$out")" \
    "Г-2: тот же хвост вернулся после чистого хода — говорит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Г-2: «идёт: …, след N мин назад» — возраст следа не делает пункт новым ─
queue_stand "$(card pr.idet wip)"
journal_aged pr.idet 300
touch_file "scripts/work.sh"
out=$(run_hook)
journal_aged pr.idet 600
out=$(run_hook)
verdict "$(silent "$out")" \
    "Г-2: след «идёт» постарел 5 → 10 мин, остальное то же — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Г-2: новый блокер — говорит ───────────────────────────────────────────
queue_stand "$(card pr.zhdet wip '    blocked: "ждёт ответа владельца"
')"
touch_file "scripts/work.sh"
out=$(run_hook)
out=$(run_hook)
verdict "$(silent "$out")" "Г-2 блокер: тот же блокер и хвост второй раз — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
card pr.zhdet2 wip '    blocked: "ждёт ключа"
' >> "$T/repo/dev-map.yaml"
git -C "$T/repo" commit -q -m 'второй блокер' -- dev-map.yaml
out=$(run_hook)
verdict "$([ "$(says "$out")" = 1 ] && printf '%s' "$out" | grep -qF "ждёт: pr.zhdet2 — ждёт ключа" && echo 1 || echo 0)" \
    "Г-2 блокер: новый блокер pr.zhdet2 — говорит и называет его" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Г-2: обязательный случай — протухшая передача говорит ВСЕГДА ──────────
# Судья передачи стенда — заглушка scripts/handover-check.sh (код 1 = протухло).
handover_stale_stand() {
    new_stand "$KEY"
    printf '#!/usr/bin/env bash\necho "передача протухла: стенд, 300 мин"\nexit 1\n' > "$T/repo/scripts/handover-check.sh"
    chmod +x "$T/repo/scripts/handover-check.sh"
    git -C "$T/repo" add -A
    git -C "$T/repo" commit -q -m 'судья передачи стенда'
}
handover_stale_stand
out=$(run_hook)
verdict "$([ "$(says "$out")" = 1 ] && printf '%s' "$out" | grep -qF "передача протухла: стенд" && echo 1 || echo 0)" \
    "Г-2 обязательный: протухшая передача — первый раз говорит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
out=$(run_hook)
verdict "$([ "$(says "$out")" = 1 ] && printf '%s' "$out" | grep -qF "передача протухла: стенд" && echo 1 || echo 0)" \
    "БОЛЬНОЙ-сосед Г-2 обязательный: протухшая передача второй раз подряд — говорит снова" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
handover_stale_stand
touch_file "scripts/work.sh"
out=$(run_hook)
out=$(run_hook)
verdict "$([ "$(says "$out")" = 1 ] && printf '%s' "$out" | grep -qF "передача протухла: стенд" && echo 1 || echo 0)" \
    "Г-2 обязательный: передача протухла и хвост тот же — второй раз говорит про передачу" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"

# ── Отпечаток сказанного — по сессии ─────────────────────────────
# Общая метка глушила новую сессию: смена после /clear тех хвостов не видела, а
# хук молчал — «уже сказал» прежней. Две смены при ротации глушили бы друг друга.
# Метка — stop-reminder.<sid>.seen; нет sid или он негодный — общая.
queue_stand "$(card pr.ses wip '    blocked: "ждёт ответа владельца"
')"
touch_file "scripts/work.sh"
out=$(PAYLOAD='{"session_id":"sesA"}' run_hook)
verdict "$(says "$out")" "сессия: A первый показ — говорит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
verdict "$([ -s "$T/log/stop-reminder.sesA.seen" ] && [ ! -e "$T/log/$SEEN_NAME" ] && echo 1 || echo 0)" \
    "сессия: метка сказанного — stop-reminder.<sid>.seen, общей нет" "в log: $(ls "$T/log" | tr '\n' ' ')"
out=$(PAYLOAD='{"session_id":"sesA"}' run_hook)
verdict "$(silent "$out")" "сессия: A те же пометки второй раз — молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
out=$(PAYLOAD='{"session_id":"sesB"}' run_hook)
verdict "$(says "$out")" "БОЛЬНОЙ сессия: новая сессия B, те же пометки — говорит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
out=$(PAYLOAD='{"session_id":"sesA"}' run_hook)
verdict "$(silent "$out")" "сессия: показ B метку A не тронул — A молчит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
card pr.ses2 wip '    blocked: "ждёт ключа"
' >> "$T/repo/dev-map.yaml"
git -C "$T/repo" commit -q -m 'второй блокер' -- dev-map.yaml
out=$(PAYLOAD='{"session_id":"sesA"}' run_hook)
verdict "$([ "$(says "$out")" = 1 ] && printf '%s' "$out" | grep -qF "pr.ses2" && echo 1 || echo 0)" \
    "сессия: у A изменилась пометка — говорит" "код $(cat "$T/rc"), хук сказал: ${out:-ничего}"
new_stand "$KEY"
touch_file "scripts/work.sh"
out=$(PAYLOAD='{"session_id":"../../x"}' run_hook)
verdict "$([ -s "$T/log/$SEEN_NAME" ] && [ "$(ls "$T/log" | grep -c '^stop-reminder\.')" = 1 ] && echo 1 || echo 0)" \
    "сессия: негодный session_id — общая метка сказанного" "в log: $(ls "$T/log" | tr '\n' ' ')"

# ── большая карта разбирается не целиком ─────────────────────────
# Полный разбор карты дважды за ход под нагрузкой съедал срок хука, и напоминание снималось.
# Слово, подменённое в памяти карточек, хук повторяет, только если карточку не разбирал заново.
queue_stand ""
{ printf 'queue: []\nlines:\n  - id: h\n    tasks:\n'
  printf '      - id: pr.memory\n        status: wip\n        blocked: "слово-из-карты"\n'
  for n in $(seq 200); do printf '      - id: pr.closed%s\n        status: done\n' "$n"; done
} > "$T/repo/dev-map.yaml"
git -C "$T/repo" commit -q -m 'большая карта' -- dev-map.yaml
MEMORY="$T/log/parallel-tasks/cards.json"
queue_says() {
    HARNESS_ACTIVE_LINE=h HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" LOG_DIR="$T/log" \
        python3 "$T/repo/scripts/work-queue.py" "$T/repo/dev-map.yaml" 2>&1
}
out=$(queue_says)
verdict "$([ -s "$MEMORY" ] && grep -qF "слово-из-карты" <<< "$out" && echo 1 || echo 0)" \
    "большая карта: прибор очереди запоминает карточки" "в log: $(ls "$T/log" | tr '\n' ' '); сказал: $out"
[ ! -f "$MEMORY" ] || sed -i 's/слово-из-карты/слово-из-памяти/' "$MEMORY"
verdict "$(grep -qF "слово-из-памяти" <<< "$(queue_says)" && echo 1 || echo 0)" \
    "большая карта: прибор очереди берёт неизменную карточку из памяти"
out=$(run_hook)
verdict "$(grep -qF "ждёт: pr.memory — слово-из-памяти" <<< "$out" && echo 1 || echo 0)" \
    "большая карта: хук берёт неизменную карточку из памяти" "хук сказал: ${out:-ничего}"

# ── письма копий без ответа: строка есть, но хода не держит ────────────────
letters_stand() {  # $1 — тело заглушки счётчика писем
    new_stand "$KEY"
    printf '%s\n' "$1" > "$T/repo/scripts/evolution-net.py"
    git -C "$T/repo" add -- scripts/evolution-net.py
    git -C "$T/repo" commit -q -m 'счётчик писем' -- scripts/evolution-net.py
}
letters_stand 'import sys; print("⚠ письма копий без ответа: 2") if sys.argv[1:] == ["--без-ответа"] else None'
out=$(run_hook)
verdict "$(grep -qF "письма копий без ответа: 2" <<< "$out" && [ "$(cat "$T/rc")" = 0 ] && echo 1 || echo 0)" \
    "письма без ответа: названы, ход закончен (код 0)" "код $(cat "$T/rc"), сказал: ${out:-ничего}"
letters_stand 'raise SystemExit(1)'
out=$(run_hook)
verdict "$([ -z "$out" ] && [ "$(cat "$T/rc")" = 0 ] && echo 1 || echo 0)" \
    "счётчик писем упал — хук молчит, ход закончен" "код $(cat "$T/rc"), сказал: $out"
# Счёт писем и свод входящих — секунды; вставший в очередь за остальными шагами, он убивал хук сроком settings.json
# раньше метки конца хода. Судится одновременность, а не секунды: очередь работы ждёт начала обоих.
letters_stand 'import pathlib; (pathlib.Path(__file__).parents[2] / "began").touch(); print("⚠ письма копий без ответа: 3")'
printf 'import pathlib; (pathlib.Path(__file__).parents[2] / "digest-began").touch(); print("свод стенда")\n' \
    > "$T/repo/scripts/inbox-digest.py"
printf 'version: 1\n' > "$T/repo/dev-map.yaml"
cat > "$T/repo/scripts/work-queue.py" <<'PY'
import pathlib, time
stand = pathlib.Path(__file__).parents[2]
border = time.time() + 15
began = lambda: (stand / "began").exists() and (stand / "digest-began").exists()
while not began() and time.time() < border:
    time.sleep(0.05)
if began():
    (stand / "met").touch()
PY
git -C "$T/repo" add -A
git -C "$T/repo" commit -q -m 'карта и очередь'
out=$(run_hook)
verdict "$([ -e "$T/met" ] && grep -qF "письма копий без ответа: 3" <<< "$out" && grep -qF "свод стенда" <<< "$out" && echo 1 || echo 0)" \
    "письма и свод входящих считаются одновременно с остальными шагами хука" "в стенде: $(ls "$T" | tr '\n' ' '); сказал: ${out:-ничего}"
# Сообщение владельца не пропадает вместе со сводом: свод падает на битой карте, а под нагрузкой не укладывается в срок.
mkdir -p "$T/log/inbox"
printf 'останови выкат\n' > "$T/log/inbox/100.0.txt"
for sick in 'raise SystemExit(1)' 'import time; time.sleep(40)'; do
    printf '%s\n' "$sick" > "$T/repo/scripts/inbox-digest.py"
    rm -f "$T"/log/stop-reminder*.seen
    began_at=$SECONDS
    out=$(run_hook)
    verdict "$([ $((SECONDS - began_at)) -lt 30 ] && grep -qF "входящие владельца: 1 не разобрано" <<< "$out" && echo 1 || echo 0)" \
        "свод не вышел ($sick) — о сообщении владельца сказано" "за $((SECONDS - began_at)) с сказал: ${out:-ничего}"
done

echo
echo "всего путей: $total, неудач: $bad"
[ "$bad" = 0 ]
