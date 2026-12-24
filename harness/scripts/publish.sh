#!/usr/bin/env bash
#
# publish.sh — перенести ПРОВЕРЕННОЕ в публичную ветку харнеса.
#
# Задача владельца 11.09.2026: «мне нужно чтобы было две версии гита — ту
# которая проверена и я ее публично публикую, и та, которую я доделываю».
#
# Отсюда смысл двери: публичная ветка показывает людям то, что владелец
# ПРОВЕРИЛ. Поэтому здесь три замка, и каждый из них — про это:
#   1) ворота харнеса зелёные (иначе публикуем заведомо больное);
#   2) согласие владельца с предметом ПУБЛИКАЦИИ — не «выкатывай, да» и не
#      «на гит отправляй, да»: одно «да» — одно действие (правило владельца);
#   3) каждая задача, попадающая в публичную ветку, в dev-map.yaml имеет
#      статус `done` (проверено владельцем) либо `owner_testable: false`.
#      Это И-4 на витрине: непроверенное не выдаётся за проверенное.
#
# Имена веток — ДАННЫЕ (harness.conf): PUBLIC_BRANCH и PUBLIC_REMOTE. Своих
# умолчаний нет — схему выбирает владелец, а не код.
#
# Запуск:
#   bash scripts/publish.sh            # проверить и опубликовать
#   bash scripts/publish.sh --проверка # только проверить, ничего не менять
#   bash scripts/publish.sh [--проверка] --поезд [<sha пакета>]
#                                       # поезд: ворота по разнице с прошлым выпуском,
#                                       # согласие и публикация — срез пакета
#   bash scripts/publish.sh --selftest
#   bash scripts/publish.sh --переписать-историю <каталог-копии> --бэкап <файл.bundle>
#                                       # перепись публичной истории (см. ниже)
#
# Код возврата: 0 — опубликовано (или проверка прошла), 1 — отказ замка,
# 2 — не настроено.
set -uo pipefail

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/events.sh"
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/release_mark.sh"
# Судья среза — один у поезда и у очереди слияния (judge-slice.sh).
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/judge-slice.sh"
# PUBLIC_PASPORT — путь паспорта для сборщика: только от паспорта двери (ниже), не из окружения;
# самотест называет свой двор присваиванием уже ПОСЛЕ загрузки.
# Так же TYPICAL_COPY_CHECK — судья замка 6г: из окружения боевой запуск подменил бы его и прошёл замок.
konf_zagruzit_dveri STARTER_DIR PUBLIC_BRANCH PUBLIC_REMOTE PUBLIC_BUILD_DIR PUBLIC_COMMIT_EMAIL PUBLIC_PASPORT PAKET_SHA PREDMET_ZAMKA TYPICAL_COPY_CHECK MERGE_QUEUE_WAIT_MIN RUNNER_KINDS RUNNER_SHADOW TRAIN_TAKE_MASTER_GATES

# Судья слова владельца — рядом с этим скриптом, а не по окружению: путь от реального файла.
SCRIPTS_REAL="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
PROJECT_DIR="${PROJECT_DIR:?пуст PROJECT_DIR — не прочитан паспорт установки}"
# Имя агента — из паспорта: вшитое сюда, оно след НАШЕЙ установки.
PACKAGE_DIR="${STARTER_DIR:-/home/$(konf_iz_fajla AGENT_USER)/starter/STARTER-PACKAGE}"

# Голая строка без времени — иное поведение, чем у lib/say.sh (та ставит время в начало).
say() { printf '%s\n' "$*"; }

# ── Манифест слоя 1: что в выпуске личность и стандарты ────────────────────
# Эталон личности печатает root-скрипт self-seal по ЭТОМУ манифесту, поэтому
# манифест пишется тут, на выпуске, а не в момент печати. Слой 2 (instance.yaml)
# в манифест не входит: он у каждой установки свой. Прошлый манифест читается
# ДО записи нового — он может лежать там же, куда пишем.
# Строка, различная в старом и новом, — файл изменён, добавлен или удалён.
# $1=прошлый манифест (текст), $2=новый (текст).
сказать_смену_слоя1() {
    local changed
    changed="$(printf '%s\n%s\n' "$1" "$2" | grep . | LC_ALL=C sort | uniq -u \
        | sed 's/^[0-9a-f]\{64\}  //' | LC_ALL=C sort -u | paste -sd, | sed 's/,/, /g')"
    [ -z "$changed" ] || say "меняются личность/стандарты: $changed"
}

# Дверь для запроса согласия (ask-consent.py): считает и пишет манифест в пакет.
# Выпуск его не использует — манифест публичной сборки пишет build-public.py.
# $1=пакет, $2=прошлый манифест (нет файла — прошлого нет, названы все файлы).
layer1_sums() { # $1=каталог self → строки sha256sum слоя 1
    (cd "$1" && find . -type f ! -path ./MANIFEST.sha256 ! -path ./instance.yaml -printf '%P\n' \
        | LC_ALL=C sort | xargs -d '\n' -r sha256sum)
}

manifest_sloya1() {
    local self="$1/harness/self" prev="$2" old="" new
    [ -d "$self" ] || { say "ОТКАЗ: у пакета нет каталога $self"; return 1; }
    [ -f "$prev" ] && old="$(LC_ALL=C sort "$prev")"
    new="$(layer1_sums "$self")"
    [ -n "$new" ] || { say "ОТКАЗ: в $self нет файлов слоя 1"; return 1; }
    printf '%s\n' "$new" > "$self/.MANIFEST.sha256.new" && mv -f "$self/.MANIFEST.sha256.new" "$self/MANIFEST.sha256" \
        || { say "ОТКАЗ: манифест слоя 1 не записан в $self"; return 1; }
    сказать_смену_слоя1 "$old" "$new"
    return 0
}

# Срез поезда: слой 1 читается из коммита среза. Манифест в пакет не пишется — манифест
# пакета описывает его рабочее дерево (его сверяет check-self-manifest.py), а не срез.
# $1=пакет, $2=прошлый манифест, $3=sha среза.
manifest_sloya1_srez() {
    local view old="" new=""
    view=$(mktemp -d) || { say "ОТКАЗ: временный каталог среза не создан"; return 1; }
    if git -C "$1" archive "$3" harness/self 2>/dev/null | tar -x -C "$view" 2>/dev/null; then
        new="$(layer1_sums "$view/harness/self")"
    fi
    rm -rf "$view"
    [ -n "$new" ] || { say "ОТКАЗ: в срезе ${3:0:12} пакета нет файлов слоя 1"; return 1; }
    [ -f "$2" ] && old="$(LC_ALL=C sort "$2")"
    сказать_смену_слоя1 "$old" "$new"
}

# Дверь стоит ДО проверки веток: манифест не про публичную ветку, и запрос
# согласия зовёт её на каждую публикацию.
if [ "${1:-}" = "--манифест-слоя1" ]; then
    case "$#" in
        3) manifest_sloya1 "$2" "$3" || exit 1 ;;
        4) manifest_sloya1_srez "$2" "$3" "$4" || exit 1 ;;
        *) say "ОТКАЗ: нужно --манифест-слоя1 <пакет> <прошлый манифест> [<sha среза>]"; exit 1 ;;
    esac
    exit 0
fi

# ── Дверь замка 1: слово владельца на пропуск полного прогона ──────────────
# Замок «ворота зелёные» поставил владелец и вправе снять его на выпуск; снятие
# обязано быть законной дверью, а не обходом ([[a-guard-without-a-legal-door]]).
# Дверь — файл $LOG_DIR/publish-gates-waiver.json: дословная цитата, id входящего,
# причина, срок. Срок конечный (не больше 6 часов с выдачи): запись без срока — не
# дверь. Окружение дверью быть не может. Вместо полного прогона идёт быстрое
# подмножество, и пропуск пишется в журнал публикации.
# Просроченная запись — то же, что записи нет: слово владельца отслужило, и отказ
# на ней держал бы выпуск до ручной правки файла.
# Коды: 0 — дверь открыта (цитата в stdout), 3 — записи нет или она просрочена
# (строка о просрочке в stderr), 1 — запись негодна.
PRAVO_NA_PROPUSK_MAX=21600
proverit_zapis_propuska() { # $1=каталог журнала
    python3 -I - "$1/publish-gates-waiver.json" "$PRAVO_NA_PROPUSK_MAX" <<'PY'
import json, sys, time
from pathlib import Path
путь, потолок = Path(sys.argv[1]), int(sys.argv[2])
if not путь.is_file():
    sys.exit(3)
try:
    з = json.loads(путь.read_text(encoding="utf-8"))
    поля = [str(з.get(k) or "").strip() for k in ("слово", "id_входящего", "причина")]
    выдана, до = int(з["выдана"]), int(з["до"])
except (OSError, ValueError, KeyError, TypeError, AttributeError) as беда:
    print(f"запись о пропуске ворот нечитаема: {беда}", file=sys.stderr); sys.exit(1)
if not all(поля):
    print("в записи о пропуске пусты слово, id входящего или причина", file=sys.stderr); sys.exit(1)
if not 0 < до - выдана <= потолок:
    print(f"срок записи о пропуске вне 0..{потолок} с", file=sys.stderr); sys.exit(1)
if до < time.time():
    срок = time.strftime("%Y-%m-%d %H:%M", time.localtime(до))
    print(f"пропуск ворот просрочен (до {срок}) — как нет пропуска", file=sys.stderr); sys.exit(3)
print(поля[0])
PY
}
# Та же запись снимает и замок 3 (статусы задач): слово «без прогона полного»
# владелец сказал про выпуск целиком. Честность держится оглаской: журнал
# публикации и список непроверенных в канал владельцу, статус done не ставится.
# $1=каталог журнала, $2=список непроверенных; 0 — пропуск по записи, иначе 1.
# Владельцу непроверенное называют названиями задач, не номерами карточек: разбор один,
# в release_draft.py, им же пользуется поезд (release-train.py).
# Разбор названий упал — владельцу уходят номера карточек (первое слово строки): пустой хвост
# вести о непроверенном был бы молчаливой публикацией (И-4).
nazvaniya_neproverennyh() { # stdin=строки «id (статус …)» → «N — название; … и ещё K»
    local ids
    ids=$(cat)
    # -I не пускает каталог скрипта в путь: lib вставлен явно, чтобы release_draft нашёл release_notes.
    printf '%s\n' "$ids" | python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); import release_draft
sys.exit(release_draft.main([sys.argv[0], "waiting", *sys.argv[2:]]))' "$SCRIPTS_REAL/lib" "$PROJECT_DIR/dev-map.yaml" \
        "$PROJECT_DIR/docs/dev-map-archive.yaml" 10 2>/dev/null \
        || printf '%s\n' "$ids" | awk 'NF {printf "%s%s", sep, $1; sep=", "} END {print ""}'
}

propustit_statusy_po_slovu() {
    local katalog="$1" spisok="$2" slovo
    slovo=$(proverit_zapis_propuska "$katalog" 2>/dev/null) || return 1
    printf '%s статусы пропущены по слову владельца «%s»; непроверенных: %s\n' \
        "$(date -Is)" "$slovo" "$(printf '%s\n' "$spisok" | grep -c .)" >> "$katalog/publish.log"
    say "замок 3 · статусы пропущены по слову владельца «$slovo»; уезжает непроверенное — $(printf '%s\n' "$spisok" | grep -c .) задач(и):"
    printf '%s\n' "$spisok" | sed 's/^/  • /'
    [ "$CHECK_ONLY" = 1 ] && return 0
    HARNESS_SENDER=scripts/publish.sh bash "$SCRIPTS_REAL/tg_send.sh" "Публикую по твоему слову «$slovo». В публичную ветку уезжает непроверенное тобой: $(printf '%s\n' "$spisok" | nazvaniya_neproverennyh)" --вид ответ >/dev/null 2>&1 || true
}

# Полные ворота идут десятки минут; если последняя ПОЛНАЯ строка итога (режим
# «обычный» или «всё») снята на этом же sha чистого дерева, а дерево чисто и сейчас,
# второй прогон ничего не проверит нового. Правило то же, что у самих ворот: они
# выходят кодом суда карантина, красные под записью карантина ими приняты —
# принимает и замок. Строки хакатона и выборки полную не заслоняют; строка без
# «код» (старый формат) права не даёт.
# Строка на sha-предке HEAD годна, если с неё и в рабочем дереве легли только
# служебные отметки — добавленные строки в классе DAEMON_OWNED_PATHS под память/
# (судья service-only-diff.py): их пишут демоны, коды и проверки они не меняют.
# Печатает время итога; 0 — итог годен.
gates_summary_reusable() { # $1=каталог журнала
    local summary="$1/ворота-итог.jsonl" head found sha ts
    [ -s "$summary" ] || return 1
    head=$(git -C "$PROJECT_DIR" rev-parse HEAD 2>/dev/null) || return 1
    found=$(python3 -I - "$summary" "$head" "$PROJECT_DIR" <<'PY'
import json, subprocess, sys
try:
    lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
except OSError:
    sys.exit(1)
head, project = sys.argv[2], sys.argv[3]


def on_head_line(sha):
    return sha == head or subprocess.run(
        ["git", "-C", project, "merge-base", "--is-ancestor", sha, head],
        capture_output=True).returncode == 0


rows = []
for line in lines:
    try:
        row = json.loads(line)
    except ValueError:
        continue
    if isinstance(row, dict) and row.get("режим") in ("обычный", "всё") and row.get("sha"):
        rows.append(row)
last = next((row for row in reversed(rows) if on_head_line(str(row["sha"]))), None)
if last is None or not (last.get("код") == 0 and last.get("новых") == 0
                        and last.get("чисто") is True):
    sys.exit(1)
print(f'{last["sha"]}\t{last.get("ts", "?")}')
PY
) || return 1
    sha=${found%%$'\t'*}; ts=${found#*$'\t'}
    if [ "$sha" != "$head" ] || [ -n "$(git -C "$PROJECT_DIR" status --porcelain 2>/dev/null)" ]; then
        (cd "$PROJECT_DIR" && python3 -I "$SCRIPTS_REAL/service-only-diff.py" "$sha" --под память/ \
            >/dev/null 2>&1) || return 1
    fi
    printf 'итог от %s\n' "$ts"
}

# Путь «по слову» не гоняет check-secrets.sh сам: скан секретов в составе быстрых
# ворот держат данные gates-hackathon.yaml рядом со скриптами ворот. Нет файла или
# нет проверки, чей cmd зовёт check-secrets.sh, — публиковать без скана нельзя.
hackathon_gates_scan_secrets() { # $1=каталог скриптов ворот
    python3 -I - "$1/../harness/config/gates-hackathon.yaml" <<'PY'
import sys
try:
    import yaml
    checks = yaml.safe_load(open(sys.argv[1], encoding="utf-8")).get("checks") or []
    found = any(isinstance(c, dict) and "check-secrets.sh" in str(c.get("cmd", ""))
                for c in checks)
except (OSError, ValueError, AttributeError, ImportError):
    found = False
sys.exit(0 if found else 1)
PY
}

zamok_vorot() { # $1=каталог журнала [$2=каталог скриптов ворот] → 0 пустить, 1 отказ
    local katalog="$1" skripty="${2:-$SCRIPTS_REAL}" slovo rc itog err_file waiver_err
    # Свои файлы хода, не общие в /tmp: самотесты соседних ворот идут параллельно и
    # переписывали друг другу причину отказа и хвост ворот между записью и чтением.
    local gates_log="$katalog/publish-gates.log"
    err_file=$(mktemp -t publish-waiver-XXXXXX) || { say "ОТКАЗ: временный файл замка 1 не создан"; return 1; }
    slovo=$(proverit_zapis_propuska "$katalog" 2>"$err_file"); rc=$?
    waiver_err=$(cat "$err_file"); rm -f "$err_file"
    if [ "$rc" = 3 ]; then
        [ -n "$waiver_err" ] && say "замок 1 · $waiver_err"
        if itog=$(gates_summary_reusable "$katalog"); then
            say "замок 1 · ворота не гоняю: взят зелёный полный итог того же sha ($itog)"; return 0
        fi
        bash "$skripty/gates.sh" > "$gates_log" 2>&1 || {
            say "ОТКАЗ: ворота красные — публиковать нельзя. Хвост:"
            tail -5 "$gates_log"; return 1; }
        say "замок 1 · ворота зелёные"; return 0
    fi
    if [ "$rc" != 0 ]; then
        say "ОТКАЗ: $waiver_err"; return 1
    fi
    if ! hackathon_gates_scan_secrets "$skripty"; then
        say "ОТКАЗ: в составе быстрых ворот (gates-hackathon.yaml) нет проверки секретов — по слову публиковать нельзя"
        return 1
    fi
    if ! { bash "$skripty/gates.sh" --хакатон \
           && python3 -I "$skripty/build-public.py" --selftest; } \
           > "$gates_log" 2>&1; then
        say "ОТКАЗ: быстрые ворота красные — публиковать нельзя. Хвост:"
        tail -5 "$gates_log"; return 1
    fi
    printf '%s ворота пропущены по слову владельца «%s»; быстрое подмножество зелёное\n' \
        "$(date -Is)" "$slovo" >> "$katalog/publish.log"
    say "замок 1 · ворота пропущены по слову владельца «$slovo»; быстрое подмножество зелёное"
}

# ── Уборка на выходе: один обработчик на весь ход ──────────────────────────
# Шаг, заводящий временное, вписывает его сюда, а не ставит свой trap: второй
# trap на EXIT молча снимает первый.
CLEANUP_DIRS=()
# Вердикты 6г этого хода по ключу (typical_verdict): живут и умирают с ходом, между ходами не переходят.
TYPICAL_RUN_DIR=$(mktemp -d -t publish-typical-run-XXXXXX); CLEANUP_DIRS+=("$TYPICAL_RUN_DIR")
QUEUE_LOCK_HOLDER=""
cleanup_on_exit() {
    local rc=$?
    [ -z "${TYPICAL_BG_PID:-}" ] || typical_background_stop
    if [ "${TRAIN:-0}" = 1 ]; then train_record "${LOG_DIR:-}" "$rc"; fi
    train_slice_tree_remove
    release_train_lock
    release_merge_queue_lock
    drop_queue_yield_sign
    release_mark_drop
    local d
    for d in "${CLEANUP_DIRS[@]}"; do rm -rf "$d"; done
}
trap cleanup_on_exit EXIT

# ── Замок очереди слияния на всё время публикации ──────────────────────────
# Предмет согласия (замок 2) — HEAD пакета, а очередь слияния двигает его, пока идут
# ворота. Публикация берёт ТОТ ЖЕ файл flock, что take_lock в merge-queue.py, и держит
# его до выхода — очередь в это время ждёт.
# Замок держит отдельный процесс-держатель, а не дескриптор этой оболочки: дескриптор
# унаследовали бы ворота, судьи и tg_send, и их осиротевший потомок держал бы очередь
# после выхода публикации. Держатель — coproc: его трубу bash детям не передаёт, и
# держатель отпускает замок, как только трубу закрыл последний её владелец — эта
# оболочка, даже убитая без обработчика выхода.
# Знак ожидания: очередь, увидев его с живым pid, не начинает следующий прогон ворот и
# новую пачку, а отпускает замок — иначе деление красной пачки держит выпуск часами (30.11).
QUEUE_YIELD_SIGN=""
take_merge_queue_lock() { # $1=каталог журнала $2=предел ожидания, с → 0 взят, 1 отказ
    local otvet stroka
    # stderr держателя — в ту же трубу: чужой поток вывода он держал бы открытым, пока жив.
    coproc QUEUE_LOCK { exec python3 -I "$SCRIPTS_REAL/lib/queue_lock.py" hold "$1" "$2" 2>&1; }
    # bash снимает имена coproc, когда держатель выходит: номер и pid — в свои переменные.
    otvet=${QUEUE_LOCK[0]}
    QUEUE_LOCK_HOLDER=$QUEUE_LOCK_PID
    while read -r -u "$otvet" stroka; do
        case "$stroka" in
            взят) drop_queue_yield_sign; say "замок очереди слияния взят: слияния ждут конца публикации"; return 0 ;;
            занято) QUEUE_YIELD_SIGN="$1/merge-queue/выпуск-ждёт"; mkdir -p "$1/merge-queue"
                    echo "$BASHPID $(date +%s)" > "$QUEUE_YIELD_SIGN"
                    say "очередь слияния занята, жду до $2 с — знак «выпуск ждёт» положен…" ;;
            *) say "$stroka" ;;
        esac
    done
    drop_queue_yield_sign
    QUEUE_LOCK_HOLDER=""
    return 1
}
drop_queue_yield_sign() {
    [ -n "$QUEUE_YIELD_SIGN" ] && rm -f "$QUEUE_YIELD_SIGN"
    QUEUE_YIELD_SIGN=""
}
# Отпускает сразу, не дожидаясь закрытия трубы на выходе оболочки.
release_merge_queue_lock() {
    [ -n "$QUEUE_LOCK_HOLDER" ] || return 0
    kill "$QUEUE_LOCK_HOLDER" 2>/dev/null
    wait "$QUEUE_LOCK_HOLDER" 2>/dev/null
    QUEUE_LOCK_HOLDER=""
}

# ── Поезд выпусков (--поезд): ворота судят разницу с прошлым выпуском, предмет — срез ──
# Полные ворота судят всё дерево часами: старое красное держит выпуск, а пакет тем временем
# уходит вперёд и сжигает кнопку. Поезд режет срез — HEAD master проекта и HEAD пакета (или
# названный sha пакета) — и судит, собирает и публикует именно его; ворота — ядро из
# release-train.yaml и проверки gates.sh, задетые диапазоном «прошлый выпуск..срез».
TRAIN=0
TRAIN_JOURNAL="release-train.jsonl"
TRAIN_CONFIG="harness/config/release-train.yaml"
TRAIN_STATE=""
TRAIN_SLICE_PROJECT="" TRAIN_SLICE_PACKAGE="" TRAIN_PREV_TAG="" TRAIN_PREV_PROJECT="" TRAIN_PREV_LINK=""
TRAIN_REUSED=0 TRAIN_TO_RUN="" TRAIN_SELECTED="" TRAIN_SELECTED_NAMES="" TRAIN_RED="" TRAIN_RED_NAMES="" TRAIN_QUARANTINED=0 TRAIN_QUARANTINED_NAMES="" TRAIN_LIVE_QUARANTINED_NAMES="" TRAIN_CORE="" TRAIN_SEC_CORE="" TRAIN_SEC_SELECTION="" TRAIN_TAKEN_TS="" TRAIN_TAKEN_SELECTED="" TRAIN_TAKEN_QUARANTINED="" TRAIN_FINDINGS=""
TRAIN_GATES=""
TRAIN_LIVE_RED_NAMES=""
TRAIN_STARTED=0
TRAIN_TREE="" TRAIN_GATES_LOG=""
RELEASE_TAG=""
PACKAGE_VIEW=""

# Замок поезда: второй ход при идущем первом отказывает сразу, а не судит и не пишет вперемешку.
# Замок держит отдельный процесс, а не дескриптор оболочки — по той же причине, что у очереди
# (дескриптор унаследовали бы ворота). Держатель живёт, пока жив его родитель-оболочка: убитая
# без обработчика выхода, она замок не удержит.
TRAIN_LOCK_NAME="release-train.lock"
TRAIN_LOCK_HOLDER=""
read -r -d '' TRAIN_LOCK_HOLDER_PY <<'PY' || true
import fcntl, os, sys, time
path, owner = sys.argv[1], int(sys.argv[2])
try:
    lock = open(path, "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print("занято", flush=True); sys.exit(1)
except OSError as error:
    print(f"не открыт: {error}", flush=True); sys.exit(1)
print("взят", flush=True)
sys.stdout.close()
while os.getppid() == owner:
    time.sleep(0.2)
PY
take_train_lock() { # $1=каталог журнала → 0 взят, 1 отказ
    # BASHPID — до подстановки процесса: внутри неё он уже pid самого держателя.
    local fd answer owner=$BASHPID
    exec {fd}< <(exec python3 -I -c "$TRAIN_LOCK_HOLDER_PY" "$1/$TRAIN_LOCK_NAME" "$owner" 2>&1)
    TRAIN_LOCK_HOLDER=$!
    read -r -u "$fd" answer
    exec {fd}<&-
    [ "$answer" = взят ] && return 0
    TRAIN_LOCK_HOLDER=""
    case "$answer" in
        занято) say "ОТКАЗ: поезд уже идёт — замок $1/$TRAIN_LOCK_NAME занят другим ходом" ;;
        *) say "ОТКАЗ: замок поезда $1/$TRAIN_LOCK_NAME ${answer:-не взят}" ;;
    esac
    return 1
}
release_train_lock() {
    [ -n "$TRAIN_LOCK_HOLDER" ] || return 0
    kill "$TRAIN_LOCK_HOLDER" 2>/dev/null
    wait "$TRAIN_LOCK_HOLDER" 2>/dev/null
    TRAIN_LOCK_HOLDER=""
}

# Значения журнала поезда не охраняются, а идут в git и в bash -c ядра: годен только коммит проекта.
train_commit_ok() { # $1=значение → 0 — 40 hex и коммит проекта
    [[ "$1" =~ ^[0-9a-f]{40}$ ]] && git -C "$PROJECT_DIR" cat-file -e "$1^{commit}" 2>/dev/null
}

# Ворота судят срез в своём дереве: живое дерево проекта очередь двигает, пока они идут.
train_slice_tree() { # → TRAIN_TREE; 1 — отказ
    local where="$PROJECT_DIR/.claude/worktrees"
    if ! { mkdir -p "$where" && TRAIN_TREE=$(mktemp -d "$where/release-train-XXXXXX"); }; then
        TRAIN_TREE=""; say "ОТКАЗ: каталог дерева среза в $where не создан"; return 1
    fi
    git -C "$PROJECT_DIR" worktree add -q --detach "$TRAIN_TREE" "$TRAIN_SLICE_PROJECT" > /dev/null 2>&1 && return 0
    say "ОТКАЗ: дерево проекта на срезе ${TRAIN_SLICE_PROJECT:0:12} не создано"
    train_slice_tree_remove
    return 1
}
train_slice_tree_remove() {
    [ -n "$TRAIN_TREE" ] || return 0
    git -C "$PROJECT_DIR" worktree remove --force "$TRAIN_TREE" > /dev/null 2>&1 \
        || rmdir "$TRAIN_TREE" 2> /dev/null
    TRAIN_TREE=""
}
# Ход, убитый KILL, ловушку выхода не исполняет, и его дерево среза остаётся. Под замком поезда
# другого живого хода нет, поэтому каждое release-train-* — сирота: снять его и регистрации без каталога.
train_sweep_trees() {
    local tree
    for tree in "$PROJECT_DIR/.claude/worktrees"/release-train-*; do
        [ -e "$tree" ] || continue
        git -C "$PROJECT_DIR" worktree remove --force "$tree" > /dev/null 2>&1 || rmdir "$tree" 2> /dev/null
    done
    git -C "$PROJECT_DIR" worktree prune > /dev/null 2>&1
}

# Наибольшая длина хода (секунды.всего) среди последних пяти ходов поезда этого скрипта: чем
# мерить, переживёт ли запись пропуска следующий поезд. Нет журнала или записей — 0.
train_journal_longest_sec() { # $1=журнал → секунды
    python3 -I - "$1" <<'PY'
import json, sys
наибольшее, ходы = 0, []
try:
    строки = open(sys.argv[1], encoding="utf-8").read().splitlines()
except OSError:
    строки = []
for строка in строки:
    try:
        з = json.loads(строка)
        if з["event"] == "train.step" and з["src"] == "scripts/publish.sh":
            ходы.append(з["data"]["секунды"]["всего"])
    except (ValueError, KeyError, TypeError):
        continue
for секунд in ходы[-5:]:
    if isinstance(секунд, (int, float)):
        наибольшее = max(наибольшее, секунд)
print(int(наибольшее))
PY
}

# Прошлый выпуск — последний тег публичной ветки; коммит проекта, из которого он собран, —
# по записи поезда, а выпуски до поезда пары не записали: тогда последний master проекта до
# времени тега. Судья один на publish.sh и release-train.py (lib/train_journal.py), копии нет.
train_previous_release() { # $1=каталог журнала → TRAIN_PREV_*; 1 — прошлого выпуска нет
    local found
    found=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" previous "$1/$TRAIN_JOURNAL" "$PROJECT_DIR" \
        "${PUBLIC_BUILD_DIR:-}" "${PUBLIC_REMOTE:-}" "${PUBLIC_BRANCH:-}") || return 1
    IFS='|' read -r TRAIN_PREV_TAG TRAIN_PREV_PROJECT _ TRAIN_PREV_LINK <<< "$found"
    [ -n "$TRAIN_PREV_TAG" ] && [ -n "$TRAIN_PREV_PROJECT" ]
}

# Журнал поезда даёт срез проекта для названного среза пакета: замок очереди слияния не нужен.
train_pair_in_journal() { # $1=каталог журнала $2=sha пакета из довода → 0 пара есть
    [ -n "$2" ] || return 1
    local sha
    sha=$(git -C "$PACKAGE_DIR" rev-parse --verify -q "$2^{commit}") || return 1
    timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" pair "$1/$TRAIN_JOURNAL" "$sha" > /dev/null
}

# Срез пакета — довод (после кнопки) или HEAD; срез проекта — из записи хода, резавшего этот
# срез, иначе HEAD master (выбор один на двоих: train_journal.cut_slice). Влитое после среза
# едет следующим поездом.
train_cut_slice() { # $1=каталог журнала $2=sha пакета из довода (пусто — HEAD) → 0, 1 отказ
    local head after cut
    head=$(git -C "$PACKAGE_DIR" rev-parse --verify -q HEAD) || { say "ОТКАЗ: HEAD пакета $PACKAGE_DIR не прочитан"; return 1; }
    cut=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" cut "$1/$TRAIN_JOURNAL" \
        "$PROJECT_DIR" "$PACKAGE_DIR" ${2:+"$2"}) || { say "${cut:-ОТКАЗ: срез поезда не выбран}"; return 1; }
    IFS='|' read -r TRAIN_SLICE_PROJECT TRAIN_SLICE_PACKAGE <<< "$cut"
    say "срез: проект $TRAIN_SLICE_PROJECT, пакет $TRAIN_SLICE_PACKAGE"
    after=$(git -C "$PACKAGE_DIR" rev-list --count "$TRAIN_SLICE_PACKAGE..$head")
    [ "$after" = 0 ] || say "после среза влито $after коммит(ов) в пакет — следующий поезд"
}

# «Живое» (gates-live.yaml) судит машину: журналы, процессы, индекс. В дереве среза оно краснело
# бы голосом, пришедшим после среза, поэтому срез его не судит, а здесь оно идёт ОТДЕЛЬНОЙ выборкой
# в живом дереве проекта (PROJECT_DIR и HARNESS_STARTER — живые). Счёт среза выборка не затирает:
# его пишет журнал поезда. Красное живое держит поезд.
train_live() { # $1=журнал ворот → 0 зелёное или пусто, 1 красное, 2 не дошли
    local rc red names count quarantined_names quarantined=0
    TRAIN_LIVE_QUARANTINED_NAMES=""
    # Живой проект — в среду ворот явно: без экспорта gates.sh судил бы проект по умолчанию.
    local -x PROJECT_DIR="$PROJECT_DIR"
    local saved=("$TRAIN_SELECTED" "$TRAIN_SELECTED_NAMES" "$TRAIN_RED" "$TRAIN_RED_NAMES" "$TRAIN_QUARANTINED" "$TRAIN_QUARANTINED_NAMES")
    train_selection "$PROJECT_DIR/scripts" "$1" --живое; rc=$?
    count=$TRAIN_SELECTED names=$TRAIN_SELECTED_NAMES red=$TRAIN_RED
    TRAIN_LIVE_RED_NAMES=$TRAIN_RED_NAMES
    quarantined=$TRAIN_QUARANTINED quarantined_names=$TRAIN_QUARANTINED_NAMES
    TRAIN_LIVE_QUARANTINED_NAMES=$quarantined_names
    TRAIN_SELECTED=${saved[0]} TRAIN_SELECTED_NAMES=${saved[1]} TRAIN_RED=${saved[2]}
    TRAIN_RED_NAMES=${saved[3]} TRAIN_QUARANTINED=${saved[4]} TRAIN_QUARANTINED_NAMES=${saved[5]}
    if [ "${count:-0}" = 0 ]; then
        say "замок 1 · живое судится на машине: 0"
    else
        local tail_q=""
        [ "$quarantined" -gt 0 ] && tail_q=", в карантине $quarantined ($quarantined_names)"
        say "замок 1 · живое судится на машине: $count ($names), красных ${red:-?}$tail_q"
    fi
    return "$rc"
}

# Ключи двери согласия для поезда: срез и — чтобы владелец видел это на кнопке — карантинные красные выбора.
train_guard_args() {
    TRAIN_GUARD_ARGS=(--срез "$TRAIN_SLICE_PACKAGE")
    [ "$TRAIN_QUARANTINED" -gt 0 ] && TRAIN_GUARD_ARGS+=(--в-карантине "$TRAIN_QUARANTINED_NAMES")
    # Живая красная под карантином идёт тем же ключом: у двери один список карантинных.
    if [ -n "$TRAIN_LIVE_QUARANTINED_NAMES" ]; then
        if [ "$TRAIN_QUARANTINED" -gt 0 ]; then
            TRAIN_GUARD_ARGS[-1]+=", $TRAIN_LIVE_QUARANTINED_NAMES"
        else
            TRAIN_GUARD_ARGS+=(--в-карантине "$TRAIN_LIVE_QUARANTINED_NAMES")
        fi
    fi
    return 0
}

train_live_refusal() { # $1=код живой выборки $2=журнал ворот
    case "$1" in
        2) TRAIN_STATE="не дошли"
           say "ОТКАЗ: живая выборка не дошла (предел выбора или сбой выбора); журнал: $2" ;;
        *) TRAIN_STATE="красное живое"
           say "ОТКАЗ: красное живое: ${TRAIN_LIVE_RED_NAMES:-код ворот без имён, см. $2}" ;;
    esac
    TRAIN_GATES="$TRAIN_STATE"
}

# Итог постоянного прогона (демон master-gates.sh) вместо своего выбора среза. Только по ключу
# паспорта TRAIN_TAKE_MASTER_GATES=1 и только о ТОЧНОЙ паре среза хода (разбор выкатов 12.12 §4 П1):
# строка о предке не о том дереве, что едет, — срез не переносится, поезд судит его сам.
train_take_master_gates() { # $1=каталог журнала; срез уже снят → TRAIN_TAKEN_*; 1 — годной нет
    local found judge
    TRAIN_TAKEN_TS="" TRAIN_TAKEN_SELECTED="" TRAIN_TAKEN_QUARANTINED=""
    [ "${TRAIN_TAKE_MASTER_GATES:-0}" = 1 ] || return 1
    judge=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" judge-id "$SCRIPTS_REAL") || return 1
    found=$(timeout 120 python3 -I "$SCRIPTS_REAL/lib/train_journal.py" master-gates "$1/постоянный-прогон.jsonl" \
        "$PROJECT_DIR" "$PACKAGE_DIR" "$PROJECT_DIR/$TRAIN_CONFIG" "$TRAIN_PREV_PROJECT" "$judge" \
        "$TRAIN_SLICE_PROJECT" "$TRAIN_SLICE_PACKAGE" 2> /dev/null)
    [ -n "$found" ] || return 1
    IFS='|' read -r _ _ TRAIN_TAKEN_TS TRAIN_TAKEN_SELECTED TRAIN_TAKEN_QUARANTINED <<< "$found"
    say "замок 1 · взят итог постоянного прогона ${TRAIN_SLICE_PROJECT:0:8} от $TRAIN_TAKEN_TS, ворота не гоняю"
}

# Взятая строка: срез уже судил демон тем же судьёй; ядро (стоп-список, секунды) идёт всё равно.
train_gates_taken() { # $1=журнал ворот → 0 пустить, 1 стоп
    local rc t0
    local -x PROJECT_DIR="$TRAIN_TREE" HARNESS_STARTER="$PACKAGE_VIEW"
    judge_cards "$TRAIN_TREE" "$1"
    t0=$(date +%s)
    train_core "$TRAIN_TREE" "$1"; rc=$?
    TRAIN_SEC_CORE=$(( $(date +%s) - t0 ))
    case "$rc" in
        1) TRAIN_STATE="красное ядро" ;;
        2) TRAIN_STATE="не дошли"; say "ОТКАЗ: ядро поезда не дошло за потолок — «${TRAIN_CORE#не дошло: }»; журнал: $1" ;;
        *) TRAIN_GATES="зелёные" TRAIN_SEC_SELECTION=0 TRAIN_SELECTED=$TRAIN_TAKEN_SELECTED TRAIN_RED=0
           TRAIN_QUARANTINED_NAMES=$(sed 's/;/, /g' <<< "$TRAIN_TAKEN_QUARANTINED")
           TRAIN_QUARANTINED=$(printf '%s' "$TRAIN_TAKEN_QUARANTINED" | tr ';' '\n' | grep -c .)
           return 0 ;;
    esac
    TRAIN_GATES="$TRAIN_STATE"
    return 1
}

# Тень моста: при выключенном ключе поезд судит свои ворота и ВДОБАВОК пишет одну запись о том, что
# решил бы мост для ТОЧНО этой пары. Итог хода — только от своих ворот; сбой тени ход не роняет.
train_bridge_shadow() { # $1=каталог журнала; $2=миг решения моста (ISO); свои ворота уже отыграли
    [ "${TRAIN_TAKE_MASTER_GATES:-0}" = 1 ] && return 0
    local judge found="" bridge="" row_ts="" kind own pola
    judge=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" judge-id "$SCRIPTS_REAL" 2> /dev/null) || judge=""
    [ -n "$judge" ] && found=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" bridge-shadow-row \
        "$1/постоянный-прогон.jsonl" "$PROJECT_DIR" "$PACKAGE_DIR" "$PROJECT_DIR/$TRAIN_CONFIG" \
        "$TRAIN_PREV_PROJECT" "$judge" "$TRAIN_SLICE_PROJECT" "$TRAIN_SLICE_PACKAGE" "$2" 2> /dev/null)
    bridge=${found%%|*} row_ts=${found#*|}
    [ -n "$found" ] || { bridge="" row_ts=""; }
    kind="мост_неприменим"
    if [ -n "$bridge" ]; then
        own=красные; [ "$TRAIN_GATES" = "зелёные" ] && own=зелёные
        kind="мост_разошёлся"; [ "$bridge" = "$own" ] && kind="мост_совпал"
    fi
    pola=$(python3 -I - "$kind" "$bridge" "$TRAIN_GATES" "$TRAIN_SLICE_PROJECT" "$TRAIN_SLICE_PACKAGE" "$row_ts" \
        <<'PY' 2> /dev/null
import json, sys
п = sys.argv[1:]
print(json.dumps(dict(zip(("тень", "мост", "ворота", "срез_проекта", "срез_пакета", "строка_ts"), п)),
                 ensure_ascii=False))
PY
    ) || return 0
    HARNESS_LOG_DIR="$1" harness_event release-train scripts/publish.sh train.bridge_shadow ok --json "$pola" || true
}

train_gates() { # $1=каталог журнала → 0 пустить, 1 стоп
    local rc moment
    moment=$(date -Iseconds) # мост решает до своих ворот: строки позже этого мига ему не видны
    train_gates_own "$1"; rc=$?
    train_bridge_shadow "$1" "$moment"
    return "$rc"
}

train_gates_own() { # $1=каталог журнала → 0 пустить, 1 стоп
    local rc
    if ! train_commit_ok "$TRAIN_SLICE_PROJECT" || ! train_commit_ok "$TRAIN_PREV_PROJECT"; then
        TRAIN_GATES="отказ"
        say "ОТКАЗ: срез «${TRAIN_SLICE_PROJECT:0:48}» или прошлый выпуск «${TRAIN_PREV_PROJECT:0:48}» — не коммит проекта; журнал поезда $1/$TRAIN_JOURNAL не годен"
        return 1
    fi
    train_slice_tree || return 1
    TRAIN_GATES_LOG="$1/release-train-gates-$(date +%Y%m%d-%H%M%S)-$BASHPID.log"
    if [ -n "$TRAIN_TAKEN_TS" ]; then train_gates_taken "$TRAIN_GATES_LOG"; rc=$?
    else train_judge_slice "$TRAIN_TREE" "$TRAIN_GATES_LOG"; rc=$?; fi
    [ "$rc" = 0 ] && { train_live "$TRAIN_GATES_LOG"; rc=$?; [ "$rc" = 0 ] || train_live_refusal "$rc" "$TRAIN_GATES_LOG"; [ "$rc" = 0 ] || rc=1; }
    train_slice_tree_remove
    return "$rc"
}

# Посадка поезда: срез, прошлый выпуск, вид пакета на срезе и ворота по разнице.
# Замок очереди — только на чтение пары HEAD проекта/пакета: очередь коммитит их парой, и срез
# между ними разорвал бы пару. Дальше он не нужен: ворота идут в своём дереве проекта на срезе,
# сборка и номер читают вид пакета на срезе, предмет согласия и сверка перед пушем называют срез,
# а слияния лишь дописывают историю обоих. Держи поезд замок на воротах — очередь ждала бы их и
# падала кодом 8. Зелёные ворота записываются сразу: дверь согласия этого же хода ищет их в журнале.
# Метка — только ПОСЛЕ замка очереди: слиятель, держа замок, ждёт место пула для своих ворот,
# а метка мест не даёт — выпуск, ждущий замок с меткой, стоял бы с очередью взаимно (30.11, 1,5 ч).
take_release_mark() {
    release_mark_take \
        || say "внимание: метка выпуска не поставлена — ворота делят пул тяжёлых прогонов на общих правах"
}
train_board() { # $1=каталог журнала $2=sha пакета из довода $3=предел ожидания замка, с → 0 ехать, 1 стоп
    local rc
    TRAIN_STARTED=$(date +%s)
    take_train_lock "$1" || return 1
    train_sweep_trees
    # Пара среза в журнале поезда (её записал ход по метке очереди) читается без замка: master и
    # HEAD пакета заново не читаются. Нет пары — срез проекта снимается под замком очереди.
    if train_pair_in_journal "$1" "$2"; then
        say "замок очереди не нужен: пара среза из журнала поезда"
        take_release_mark
        train_cut_slice "$1" "$2" || return 1
    else
        train_timed очередь take_merge_queue_lock "$1" "$3" || return 1
        take_release_mark
        train_cut_slice "$1" "$2"; rc=$?
        release_merge_queue_lock
        [ "$rc" = 0 ] || return 1
        say "замок очереди слияния отпущен: срез снят, слияния идут, пока судятся ворота"
    fi
    if ! train_previous_release "$1"; then
        say "ОТКАЗ: прошлого выпуска нет — поезд не идёт; первая публикация — bash scripts/publish.sh --первая"
        return 1
    fi
    say "прошлый выпуск: $TRAIN_PREV_TAG, проект $TRAIN_PREV_PROJECT ($TRAIN_PREV_LINK)"
    train_take_master_gates "$1"
    PAKET_SHA="$TRAIN_SLICE_PACKAGE"
    train_package_view "$PAKET_SHA" || return 1
    train_timed ворота train_gates "$1" || return 1
    TRAIN_STATE="ворота зелёные"
    train_record "$1" ""
    TRAIN_STATE=""
}

# Одна строка на ход поезда; зовётся из обработчика выхода, поэтому пишет и оборванный ход.
# Через общую дверь событий: журнал судим реестром, а писатель не дописывает его в обход.
train_record() { # $1=каталог журнала $2=код хода
    local seichas pola ishod=refused; seichas=$(date +%s)
    case "$2" in ""|0) ishod=ok ;; esac
    # Живая красная под карантином — в том же списке имён: по нему поезд не гасит её тревогу.
    local quarantined="$TRAIN_QUARANTINED_NAMES${TRAIN_QUARANTINED_NAMES:+${TRAIN_LIVE_QUARANTINED_NAMES:+, }}$TRAIN_LIVE_QUARANTINED_NAMES"
    pola=$(python3 -I - "${TRAIN_STATE:-отказ}" "$2" "$TRAIN_SLICE_PROJECT" \
        "$TRAIN_SLICE_PACKAGE" "$TRAIN_PREV_TAG" "$TRAIN_PREV_PROJECT" "$TRAIN_PREV_LINK" "$RELEASE_TAG" \
        "$TRAIN_SELECTED" "$TRAIN_RED" "$TRAIN_CORE" "$TRAIN_SEC_CORE" "$TRAIN_SEC_SELECTION" \
        "$(( TRAIN_STARTED > 0 ? seichas - TRAIN_STARTED : 0 ))" "$TRAIN_GATES" "$TRAIN_RED_NAMES" "$TRAIN_QUARANTINED" "$TRAIN_GATES_LOG" "$quarantined" "${TRAIN_REUSED:-0}" "${TRAIN_FINDINGS:-}" "${TRAIN_FLAKE_NAMES:-}" \
        <<'PY'
import json, sys
п = sys.argv[1:]
число = lambda x: int(x) if x.isdigit() else None  # noqa: E731
print(json.dumps({"состояние": п[0], "код": число(п[1]), "срез_проекта": п[2], "срез_пакета": п[3],
                  "прошлый_тег": п[4], "прошлый_sha_проекта": п[5], "связь": п[6], "тег": п[7],
                  "выбрано": число(п[8]), "красных": число(п[9]), "ядро": п[10],
                  "секунды": {"ядро": число(п[11]), "выбор": число(п[12]), "всего": число(п[13])},
                  "ворота": п[14], "красные": п[15], "в_карантине": число(п[16]),
                  "журнал_ворот": п[17], "в_карантине_имена": п[18], "зачтено": число(п[19]),
                  "находки": [x for x in п[20].split("\n") if x],
                  "флейки": [x for x in п[21].split(", ") if x]}, ensure_ascii=False))
PY
    ) || { say "ВНИМАНИЕ: строка хода поезда не собрана"; return 0; }
    HARNESS_LOG_DIR="$1" harness_event release-train scripts/publish.sh train.step "$ishod" --json "$pola"
}

# Стадия хода до ворот — строки train.stage начала и конца: без них журнал поезда молчал 13–16 мин
# между заметками и стартом ворот (замер 12.12), и судья хода не видел, куда ушло время.
# Пишет только ход поезда: голый чек-лист — не ход.
declare -A TRAIN_STAGE_T0=()
train_stage() { # $1=стадия $2=начало|конец [$3=код] [ключ число]… → всегда 0
    [ "${TRAIN:-0}" = 1 ] || return 0
    local stage="$1" phase="$2" code="${3:-0}" ishod=ok now data
    now=$(date +%s)
    data="{\"стадия\": \"$stage\", \"фаза\": \"$phase\""
    if [ "$phase" = начало ]; then
        TRAIN_STAGE_T0[$stage]=$now
    else
        [ "$code" = 0 ] || ishod=refused
        data+=", \"код\": $code, \"секунды\": $(( now - ${TRAIN_STAGE_T0[$stage]:-$now} ))"
        shift 3
        while [ "$#" -ge 2 ]; do data+=", \"$1\": $2"; shift 2; done
    fi
    HARNESS_LOG_DIR="${LOG_DIR:-}" harness_event release-train scripts/publish.sh train.stage "$ishod" --json "$data}"
}

# Стадия вокруг команды: начало, команда, конец с её кодом; код команды возвращается как есть.
train_timed() { # $1=стадия $2…=команда → код команды
    local stage="$1" rc; shift
    train_stage "$stage" начало; "$@"; rc=$?; train_stage "$stage" конец "$rc"; return "$rc"
}

# ── Замок 6в: заметки выпуска простым языком и тот же номер, что у тега ─────
# Слово владельца 24.10.2026: «в релизы харнеса писать человеческим языком что было
# исправлено добавлено». Судится и до кнопки (обе ветки зовут эту функцию): правка
# заметок после «Да» сдвигает пакет и сжигает кнопку.
# Номер считает version.py тем же счётом, что и тег; запись его только называет.
next_release_number() { # $1=сборка $2=пакет → X.Y.Z; код 1 — причина вместо номера
    local otvet
    otvet=$(python3 -I "$SCRIPTS_REAL/version.py" --следующая --пакет "$2" --сборка "$1" \
                    --удалённый "$PUBLIC_REMOTE" --ветка "$PUBLIC_BRANCH" 2>&1) || { printf '%s' "$otvet"; return 1; }
    printf '%s' "$otvet" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["следующая"])' 2>/dev/null \
        || { printf 'ответ version.py не разобран: %s' "${otvet:0:120}"; return 1; }
}

# Пустой индекс сборки — повтор упавшей отправки или «публиковать нечего»: запись
# тогда уже вышла по праву, судить нечего.
judge_release_notes() { # $1=сборка (индекс собран) $2=пакет → 0 годится, 1 отказ
    local sborka="$1" vyvod nomer nazvan
    git -C "$sborka" diff --cached --quiet && { say "замок 6в · в сборке нового нет — заметки не судятся"; return 0; }
    nomer=$(next_release_number "$sborka" "$2") || { say "ОТКАЗ: замок 6в · номер выпуска не посчитан — $nomer"; return 1; }
    say "номер выпуска: v$nomer"
    if ! vyvod=$(python3 -I "$SCRIPTS_REAL/check-release-notes.py" "$sborka" 2>&1); then
        say "ОТКАЗ: релиз без записи простым языком — публикация отменена"
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
    nazvan=$(grep -m1 '^## ' "$sborka/ЧТО-НОВОГО.md" | grep -oE 'Выпуск [0-9]+(\.[0-9]+)+' | head -1)
    nazvan="${nazvan#Выпуск }"
    if [ "$nazvan" != "$nomer" ]; then
        say "ОТКАЗ: замок 6в · верхняя запись ЧТО-НОВОГО называет выпуск ${nazvan:-«без номера»}, а будет поставлен v$nomer — нужно «Выпуск $nomer»"
        return 1
    fi
    say "замок 6в · заметки выпуска простым языком есть, номер v$nomer совпадает"
}

# ── Задачи, попадающие на витрину, обязаны быть ПРОВЕРЕНЫ владельцем ────────
# Трейлер «Dev-Map: <id>» стоит в коммитах ПРОЕКТА, а публикуется ПАКЕТ: они
# коммитятся парой, и связать их можно только временем. Поэтому спрашиваем:
# какие задачи появились в проекте ПОСЛЕ момента, на котором стоит публичная
# ветка. Читать историю пакета бесполезно — трейлеров там ноль, и замок
# пропускал бы всё и всегда (замер 11.09.2026, поймано до включения).
#
# Чтение трейлеров — отдельной функцией, и вот почему. Самотест судил её через
# ЖИВУЮ историю этой машины («есть ли за сутки хоть один трейлер») и 21.09.2026
# покраснел на исправном коде: с 14.09 коммитов просто не было. Проба обязана
# СОЗДАВАТЬ своё условие, а не совпадать с состоянием машины
# ([[a-check-creates-its-own-condition]]) — с отдельной функцией она строит свой
# репозиторий со своим трейлером и судит то же, что зовёт бой.
#
# Отказ git и пустая история — РАЗНЫЕ ответы (код 2 против пустого вывода):
# «не прочитали» ≠ «нечего проверять», и замок, прочитавший отказ как чистоту,
# выпустил бы наружу непроверенное ([[command-failure-read-as-empty]]).
ids_iz_istorii() { # $1=момент ISO (пусто — вся история) [$2=вершина истории, без неё HEAD] → id задач из трейлеров
    local since="$1" vyvod
    local ogr=()
    [ -n "$since" ] && ogr=(--since="$since")
    vyvod=$(git -C "$PROJECT_DIR" log "${ogr[@]}" --format=%B "${2:-HEAD}" -- 2>/dev/null) || return 2
    printf '%s' "$vyvod" | sed -n 's/^Dev-Map: *//p' | sort -u
}

непроверенные_с() { # $1=момент ISO → печатает id задач, не готовых к витрине
    local ids rc
    # Поезд везёт срез проекта: задача, влитая после среза, едет следующим поездом и здесь не судится.
    ids=$(ids_iz_istorii "$1" "${TRAIN_SLICE_PROJECT:-}"); rc=$?
    if [ "$rc" = 2 ]; then
        printf 'ОТКАЗ-ИСТОРИИ\n'   # читатель обязан остановиться, а не считать это чистотой
        return 0
    fi
    [ -n "$ids" ] || return 0
    # Разбор — отдельным файлом: его зовут двое, замок в бою и проба в
    # самотесте. Копия внутри оболочки досталась бы только замку.
    DEVMAP="$PROJECT_DIR/dev-map.yaml" \
    DEVMAP_ARCHIVE="$PROJECT_DIR/docs/dev-map-archive.yaml" \
    IDS="$ids" python3 -I "$SCRIPTS_REAL/vitrina_status.py"
}

# Момент, на котором стоит публичная ветка (точка отсечки замка 3); пусто — ветки нет.
# Зовут бой и чек-лист: у них одна точка отсчёта.
# Удалённый — ДАННЫЕ (PUBLIC_REMOTE в harness.conf). Вшитое имя уже стоило
# смены 11.09.2026: сверка версий искала «origin», живой пакет звал удалённый
# иначе. Здесь вшитое «harness» указывало на ПРИВАТНЫЙ репозиторий пакета —
# замок считал точку отсечки по нему, а публичная ветка живёт в другом.
# Точка отсчёта берётся ТАМ, где живёт публичная ветка. С переходом на сборку
# это каталог сборки, а не пакет: в пакете публичного удалённого может уже не
# быть, и замок 3 считал бы диапазон по пустоте.
OTKUDA_VETKA=""
SINCE=""
public_cutoff_point() { # → OTKUDA_VETKA, SINCE
    OTKUDA_VETKA="$PACKAGE_DIR"
    if git -C "${PUBLIC_BUILD_DIR:-/нет}" remote get-url "$PUBLIC_REMOTE" >/dev/null 2>&1; then
        OTKUDA_VETKA="$PUBLIC_BUILD_DIR"
    fi
    git -C "$OTKUDA_VETKA" fetch "$PUBLIC_REMOTE" 2>/dev/null || true
    SINCE=$(git -C "$OTKUDA_VETKA" log -1 --format=%cI "$PUBLIC_REMOTE/$PUBLIC_BRANCH" 2>/dev/null) || true
}

# ── Замки сборки одним носителем: их зовут и бой, и чек-лист выпуска ─────────
# Каждый печатает свою строку (зелёную или «ОТКАЗ: …» с подробностями) и отвечает 0/1.
lock_secrets() { # $1=сборка
    local vyvod
    if ! vyvod=$(bash "$SCRIPTS_REAL/check-secrets.sh" "$1" 2>&1); then
        say "ОТКАЗ: в сборке похожее на секрет — публикация отменена"
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
    say "замок 5 · секретов в сборке нет"
}

# Прошлые секции CHANGELOG опубликованы до замка имён копий сети: обезличить их до
# суда тем же кодом, что и version.py --оформить, иначе замок 6 отказывает по старой истории.
anonymize_changelog() { # $1=сборка
    [ -f "$1/CHANGELOG.md" ] || return 0
    python3 -I - "$SCRIPTS_REAL" "$1/CHANGELOG.md" <<'PY' || { say "ОТКАЗ: прошлый CHANGELOG сборки не обезличен"; return 1; }
import sys
sys.path.insert(0, sys.argv[1])
import version
журнал = open(sys.argv[2], encoding="utf-8").read()
журнал = version._судья_чистоты().обезличить_имена_копий(журнал, version._паспорт())
open(sys.argv[2], "w", encoding="utf-8").write(журнал)
PY
}

# Замок следов установки: образцы берутся не из данных сборщика. Зовётся дважды — по дереву
# без заметок релиза (6) и по дереву с ними (6б); отличаются лишь слова отказа и строки «ок».
lock_clean() { # $1=сборка $2=пакет $3=паспорт $4=что судится: «сборке» | «заметках релиза» [$5=доп. довод судье]
    local vyvod
    if ! vyvod=$(python3 -I "$SCRIPTS_REAL/check-public-clean.py" "$1" \
                         --пакет "$2" --проект "$PROJECT_DIR" --паспорт "$3" ${5:+"$5"} 2>&1); then
        if [ "$4" = "сборке" ]; then say "ОТКАЗ: в сборке следы этой установки — публикация отменена"
        else say "ОТКАЗ: следы установки в $4 — публикация отменена"; fi
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
    if [ "$4" = "сборке" ]; then say "замок 6 · следов установки в сборке нет"
    else say "замок 6б · в $4 следов установки нет"; fi
}

# Номер версии, файл VERSION и секция CHANGELOG пишутся в сборку ДО коммита: они едут ТЕМ ЖЕ
# коммитом, что и сборка. Имя удалённого передаётся ЯВНО: прошлая версия считается по тегам,
# которые реально опубликованы (локальные пропускали бы номер после упавшей отправки тега).
# Заметки собраны машиной из ЗАГОЛОВКОВ КОММИТОВ ПАКЕТА, а их пишет смена: назвать продукт в
# заголовке легко, как и в коде — поэтому после записи судья чистоты зовётся второй раз.
RELEASE_VERSION=""
release_version_write() { # $1=сборка $2=пакет → RELEASE_VERSION
    local otvet
    otvet=$(python3 -I "$SCRIPTS_REAL/version.py" --оформить --пакет "$2" --сборка "$1" \
                    --проект "$PROJECT_DIR" --удалённый "$PUBLIC_REMOTE" --ветка "$PUBLIC_BRANCH" 2>&1) || {
        say "ОТКАЗ: версия релиза не посчитана — $otvet"; return 1; }
    RELEASE_VERSION=$(printf '%s' "$otvet" \
        | python3 -I -c 'import json,sys; d=json.load(sys.stdin); print(d["следующая"]); sys.stderr.write(d["почему"])' 2>/dev/null)
    [ -n "$RELEASE_VERSION" ] || { say "ОТКАЗ: ответ version.py не разобран: ${otvet:0:120}"; return 1; }
    say "версия релиза: v$RELEASE_VERSION"
}

# Замок 6г: типовая чистая копия — прошлый выпуск обновляется до этого сборкой
# копии (не наш пользователь, не наш tmux, без HARNESS_DEV_GATES), самопроверка без
# новых красных. Копия сети 14.11.2026 откатывала 0.12.1 на двух красных, которых
# наша машина не видела. Первой публикации сравнивать не с чем. Зовётся и боем, и чек-листом:
# красная типовая не должна ждать конца ворот.
# TYPICAL_COPY_CHECK — дверь самотеста: подставной судья вместо стенда на гигабайт; загрузчик
# двери снял его из окружения, назвать его может только присваивание после загрузки.
# Та же запись о пропуске, что снимает замки 1 и 3, снимает и 6г: владелец 02.12.2026
# велел «сначала опубликуй, а потом найди ошибки», а стенд на час судит проверку, не выпуск.
typical_judge() { printf '%s\n' "${TYPICAL_COPY_CHECK:-$SCRIPTS_REAL/check-typical-copy.py}"; }

# Вид «типовая» на runner (план-6г-runner, шаги 4–5): RUNNER_KINDS — вердикт с runner, код 10 —
# судить здесь, 11 — отказ (перегон здесь удвоил бы стену); RUNNER_SHADOW — судит здешний, runner
# рядом, пара кодов — в $STATE_DIR/runner/тень-6г/ для сверки перед боем.
runner_has_typical() { case " $1 " in *" типовая "*) return 0 ;; esac; return 1; }
# Вердикт 6г один на ключ за ход: фон поезда и сухой бой судят одну сборку, а у клиента runner кэша нет.
# Берётся годный вердикт (код 0 или 1); 11 — потолок runner, не вердикт. Красный между ходами не
# переносится: файлы хода умирают с ним (2ad44428d). Ключа нет — судим как обычно.
typical_verdict() { # $1=старое $2=новое → вывод и код судьи
    local key memo out rc
    key=$(typical_key "$1" "$2" 2> /dev/null) || key=""
    [ -n "$key" ] || { typical_verdict_run "$1" "$2"; return; }
    memo="$TYPICAL_RUN_DIR/$key"
    if [ -f "$memo" ]; then
        say "замок 6г · вердикт этого хода по ключу ${key:0:8} — стенд не строится"
        tail -n +2 "$memo"; return "$(head -1 "$memo")"
    fi
    out=$(typical_verdict_run "$1" "$2"); rc=$?
    printf '%s\n' "$out"
    case "$rc" in 0|1) { printf '%s\n' "$rc"; printf '%s\n' "$out"; } > "$memo" ;; esac
    return "$rc"
}
typical_verdict_run() { # $1=старое $2=новое → вывод и код судьи
    local rc runner_pid runner_rc
    if runner_has_typical "${RUNNER_KINDS:-}"; then
        python3 -I "$SCRIPTS_REAL/remote-run.py" типовая --старое "$1" --новое "$2"; rc=$?
        [ "$rc" = 11 ] && { echo "типовая копия: потолок runner вышел — здесь не перегоняется"; return 11; }
        [ "$rc" = 10 ] || return "$rc"
    fi
    runner_has_typical "${RUNNER_SHADOW:-}" || { python3 -I "$(typical_judge)" --старое "$1" --новое "$2"; return; }
    python3 -I "$SCRIPTS_REAL/remote-run.py" типовая --старое "$1" --новое "$2" > /dev/null 2>&1 & runner_pid=$!
    python3 -I "$(typical_judge)" --старое "$1" --новое "$2"; rc=$?
    wait "$runner_pid"; runner_rc=$?
    mkdir -p "$STATE_DIR/runner/тень-6г" && printf '{"время": "%s", "сборка": "%s", "здесь": %s, "runner": %s}\n' \
        "$(date -Is)" "$(git -C "$2" rev-parse HEAD 2>/dev/null)" "$rc" "$runner_rc" \
        > "$STATE_DIR/runner/тень-6г/$(date +%Y%m%d-%H%M%S)-$$.json"
    return "$rc"
}

# Итог 6г из постоянного прогона (демон master-gates.sh пишет его в строку журнала): годен, если
# строка о том же пакете и прошлом выпуске, а ключ судьи 6г — тот же (версии копий, карантин, судья,
# оба дерева, кроме файлов, которые пишет только поезд). Ключ считает сам судья: второй копии нет.
typical_key() { python3 -I "$(typical_judge)" --ключ --старое "$1" --новое "$2"; } # $1=прошлое $2=сборка
typical_previous_tag() { # → тег прошлого выпуска; 1 — прошлого выпуска нет
    local found
    found=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" previous "${LOG_DIR:-}/$TRAIN_JOURNAL" "$PROJECT_DIR" \
        "${PUBLIC_BUILD_DIR:-}" "${PUBLIC_REMOTE:-}" "${PUBLIC_BRANCH:-}") || return 1
    printf '%s\n' "${found%%|*}"
}
typical_taken() { # $1=прошлое $2=сборка → 0 итог взят (6г не гонять), 1 годной строки нет
    local pkg tag key found
    [ "${TRAIN_TAKE_MASTER_GATES:-0}" = 1 ] || return 1
    pkg=$(sed -n 's/^пакет: //p' "$2/.публичная-сборка" 2> /dev/null | head -1)
    tag=$(typical_previous_tag) && key=$(typical_key "$1" "$2" 2> /dev/null) || return 1
    found=$(python3 -I "$SCRIPTS_REAL/lib/train_journal.py" typical-take "${LOG_DIR:-}/постоянный-прогон.jsonl" \
        "$PROJECT_DIR/$TRAIN_CONFIG" "$pkg" "$tag" "$key") || return 1
    say "замок 6г · взят итог постоянного прогона ${found:0:8} от ${found#*|}"
}

# Отказ 6г: причина и хвост вывода судьи — в строку отказа и в находки журнала поезда. Разбор отказа
# 15.12 21:24: поезд записал только «publish.sh: чек-лист», вывода судьи не было нигде.
TYPICAL_TAIL_BYTES=2000
typical_refusal() { # $1=код судьи $2=вывод → строка «код N: причина», затем хвост вывода ≤ TYPICAL_TAIL_BYTES
    local reason
    reason=$(printf '%s\n' "$2" | grep -E '^ *типовая копия: (стенд не собрался|update.py --поставить не поставил|новая красная|канал копии после обновления|итог самопроверки не прочитан)' | head -1)
    [ -n "$reason" ] || reason=$(printf '%s\n' "$2" | grep -v '^[[:space:]]*$' | tail -1)
    reason="${reason#"${reason%%[![:space:]]*}"}"
    printf 'код %s: %s\n' "$1" "${reason:-судья 6г кончился без вывода}" | cut -c1-300
    printf '%s' "$2" | tail -c "$TYPICAL_TAIL_BYTES"
}
# Строки шагов судьи (секунды, превышение срока) — наружу при любом исходе: срок — сигнал поезду.
typical_step_lines() { printf '%s\n' "$1" | grep -E '^типовая копия: (шаг «|превышение срока: )' | sed 's/^/замок 6г · /'; }

# Коммит прошлого выпуска сборки (release_tags.last_release): старое дерево 6г — то, что вышло, а не
# вершина публичной ветки с правками руками. Выпуска нет — код 1.
release_commit() { # $1=сборка
    local found
    found=$(python3 -I "$SCRIPTS_REAL/lib/release_tags.py" last "$1" "${PUBLIC_REMOTE:-}" "${PUBLIC_BRANCH:-}") || return 1
    found="${found#*|}"; printf '%s\n' "${found%%|*}"
}

lock_typical_copy() { # $1=сборка → 0 годится, 1 отказ
    local sborka="$1" vyvod proshloe slovo rc live release
    if slovo=$(proverit_zapis_propuska "${LOG_DIR:-}" 2>/dev/null); then
        printf '%s типовая копия (6г) пропущена по слову владельца «%s»\n' \
            "$(date -Is)" "$slovo" >> "$LOG_DIR/publish.log"
        say "замок 6г · пропущен по слову владельца «$slovo»"
    elif release=$(release_commit "$sborka"); then
        proshloe=$(mktemp -d -t proba-typical-release-XXXXXX)
        git -C "$sborka" archive "$release" | tar -x -C "$proshloe"
        typical_taken "$proshloe" "$sborka" && { rm -rf "$proshloe"; return 0; }
        # Живой вывод судьи — в журнал поезда по мере хода: поезд судит зависание по росту журналов, а
        # вывод отказа остаётся на диске (pipefail отдаёт код судьи, а не tee).
        live=/dev/null; [ -d "${LOG_DIR:-}" ] && live="$LOG_DIR/release-train-typical.log"
        vyvod=$(set -o pipefail; typical_verdict "$proshloe" "$sborka" 2>&1 | tee "$live"); rc=$?
        rm -rf "$proshloe"
        typical_step_lines "$vyvod"
        if [ "$rc" != 0 ]; then
            say "ОТКАЗ: типовая чистая копия не обновилась без новых красных — публикация отменена; причина 6г: $(typical_refusal "$rc" "$vyvod" | head -1)"
            printf '%s\n' "$vyvod" | sed 's/^/  /'
            return 1
        fi
        say "замок 6г · $(printf '%s\n' "$vyvod" | grep -vE '^типовая копия: (шаг «|превышение срока: )' | tail -1)"
    else
        say "замок 6г · прошлого выпуска нет — типовой копии обновляться не с чего"
    fi
}

# 6г для постоянного прогона (демон master-gates.sh): сборка тем же кодом, что у поезда, ключ — строкой
# вывода, затем судья (код 11 — потолок runner, не вердикт). Слово владельца о пропуске демона не касается: итог пишется в журнал для поезда.
typical_for_master() { # $1=sha пакета → код судьи 6г; 1 — сборка или прошлый выпуск не готовы
    local proshloe key rc release
    train_package_view "$1" || return 1
    build_in_scratch --чек-лист > /dev/null || { say "ОТКАЗ: сборка для 6г не собрана"; return 1; }
    [ -d "$CHECKLIST_BUILD" ] || { say "ОТКАЗ: сборка для 6г не осталась"; return 1; }
    release=$(release_commit "$CHECKLIST_BUILD") \
        || { say "ОТКАЗ: прошлого выпуска нет — 6г судить не с чем"; return 1; }
    proshloe=$(mktemp -d -t proba-typical-release-XXXXXX) || return 1
    git -C "$CHECKLIST_BUILD" archive "$release" | tar -x -C "$proshloe"
    key=$(typical_key "$proshloe" "$CHECKLIST_BUILD") || { rm -rf "$proshloe" "$CHECKLIST_BUILD"; say "ОТКАЗ: ключ 6г не посчитан"; return 1; }
    say "замок 6г · ключ $key"
    typical_verdict "$proshloe" "$CHECKLIST_BUILD"; rc=$?
    rm -rf "$proshloe" "$CHECKLIST_BUILD"
    return "$rc"
}

# Повтор после отказа 6г (слово владельца 03.12 17:08: «повтор поезда — не с нуля, а с красных»):
# красные прошлого вердикта стенда судятся на этой сборке за минуты. Ещё красная — находка, и живое
# с полным стендом (10 и 40 мин) откладываются, как при любой находке. Пропуск 6г снимает и его.
lock_typical_reds() { # $1=сборка → 0 повторять нечего или позеленели, 1 ещё красная
    local vyvod
    proverit_zapis_propuska "${LOG_DIR:-}" >/dev/null 2>&1 && return 0
    git -C "$1" rev-parse --verify --quiet "$PUBLIC_REMOTE/$PUBLIC_BRANCH^{commit}" >/dev/null || return 0
    if ! vyvod=$(python3 -I "$(typical_judge)" --повтор-красных --новое "$1" 2>&1); then
        say "ОТКАЗ: красные прошлого отказа 6г ещё красны — полный стенд не строится"
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
    say "замок 6г · ${vyvod##*$'\n'}"
}

# «Вышедшее» — опубликованное. Оборванная отправка оставляет в сборке неотправленный след:
# коммит впереди публичной ветки, подписанный тег на нём и на диске CHANGELOG с его секцией
# (сборщик его не сносит). След судился бы как прошлый выпуск: 6в отказывал «запись уже
# выходила», подпись — «тег стоит на другом коммите», журнал оставлял бы секцию старого среза.
# Сборка встаёт на опубликованный коммит — все судьи ниже читают HEAD, и HEAD = вышедшее.
# Тег следа судится отдельно от HEAD: вернувший HEAD руками тег оставляет.
drop_unpushed_trail() { # $1=сборка (после fetch) → 0; 1 — след не снят
    local sborka="$1" opubl golova odobr
    opubl=$(git -C "$sborka" rev-parse --verify -q "$PUBLIC_REMOTE/$PUBLIC_BRANCH^{commit}") || return 0
    drop_unpushed_tags "$sborka" "$opubl" || return 1
    golova=$(git -C "$sborka" rev-parse --verify -q HEAD) || return 0
    [ "$golova" != "$opubl" ] || return 0
    # Расхождение — не след, его судит отказ «только вперёд» перед отправкой.
    git -C "$sborka" merge-base --is-ancestor "$opubl" "$golova" || return 0
    # След — то, что было в сборке при согласии (5-е поле предмета, вершина сборки). Коммит,
    # появившийся позже, — чужой: не снимается, сверка перед отправкой откажет на нём.
    if [ -n "${PREDMET_ZAMKA:-}" ]; then
        read -r _ _ _ _ odobr _ <<< "$PREDMET_ZAMKA"
        [ "$golova" = "$odobr" ] || return 0
    fi
    say "след оборванной отправки: HEAD сборки ${golova:0:12} впереди опубликованного ${opubl:0:12} — сборка встаёт на опубликованное"
    git -C "$sborka" reset -q --soft "$opubl" || return 1
    if git -C "$sborka" cat-file -e "$opubl:CHANGELOG.md" 2>/dev/null; then
        git -C "$sborka" show "$opubl:CHANGELOG.md" > "$sborka/CHANGELOG.md" || return 1
    fi
}

# Местный тег выпуска вне опубликованной ветки и без пары у удалённого — след: подпись
# отказала бы «тег стоит на другом коммите». Тег, который есть у удалённого, не трогается;
# удалённый молчит — не снимается ничего (отправка тогда всё равно не пройдёт).
drop_unpushed_tags() { # $1=сборка $2=опубликованный коммит → 0; 1 — тег не снят
    local sborka="$1" opubl="$2" sled teg
    sled=$(python3 -I "$SCRIPTS_REAL/lib/release_tags.py" unpushed "$sborka" "$PUBLIC_REMOTE" "$opubl") || return 1
    for teg in $sled; do
        say "  неотправленный тег $teg ($(git -C "$sborka" rev-parse "$teg")) снят — след оборванной отправки"
        git -C "$sborka" tag -d "$teg" >/dev/null || return 1
    done
}

# ── Замки 4-6 и публикация собранного дерева ────────────────────────────────
# Наружу уезжает не пакет, а СБОРКА: инструмент без нашей мастерской. Порядок
# замков — единственное, что здесь своё; сборка, поиск секретов и поиск следов
# зовутся готовыми.
# [--сухо] — прогнать замки 4-6 и выйти, ничего не отправляя;
# [--заметки] — собрать и судить только замок 6в (до кнопки: замки 5-6г тяжелее)
# [--чек-лист] — замки 5, 6, 6в, 6б без остановки на первом отказе, находки — в CHECKLIST_FINDINGS
# Сетевой обрыв — не отказ публикации: 22.12 github оборвал ssh на push после 45 минут
# пройденных замков, а через минуту тот же push проходил. Отказ по существу (rejected,
# non-fast-forward, нет прав) повтором не лечится — он уходит наружу с первой попытки.
push_retry() { # $1=каталог сборки $2…=доводы git push → код последней попытки
    local dir="$1" out rc try=1 pause
    local network='hung up|closed by remote host|Connection (reset|refused|timed out|closed)|timed out|Could not resolve host|Network is unreachable|early EOF|unexpected disconnect|Broken pipe'
    shift
    for pause in 20 60 ""; do
        out=$(git -C "$dir" push "$@" 2>&1); rc=$?
        [ -z "$out" ] || say "$out"
        say "push: попытка $try — код $rc"
        [ "$rc" != 0 ] || return 0
        { [ -n "$pause" ] && grep -qE "$network" <<< "$out"; } || return "$rc"
        say "push: сетевой отказ — повтор через $pause с"
        sleep "$pause"
        try=$((try + 1))
    done
}

опубликовать_сборку() {
    local sborka="$PUBLIC_BUILD_DIR" paket="${PACKAGE_VIEW:-$PACKAGE_DIR}" itog hesh suho=0 rezhim="${1:-}"
    [ "$rezhim" = "--сухо" ] && suho=1
    # Собирается ровно тот коммит пакета, на который дано согласие (замок 2): HEAD,
    # прочитанный здесь заново, мог уйти вперёд за время замка 1. У поезда paket — вид на
    # срезе: его HEAD и есть срез, а сдвиг самого пакета после среза не мешает.
    local paket_sha="${PAKET_SHA:-$(git -C "$paket" rev-parse HEAD 2>/dev/null)}"
    # Прошлый выпуск — манифест в каталоге сборки: снять ДО сборки, она его заменит.
    local proshlyj="" ts=train_stage
    # Стадии боя пишет только боевой ход: заметки, чек-лист и сухой прогон — у них свои стадии выше.
    [ -z "$rezhim" ] || ts=:
    [ -f "$sborka/harness/self/MANIFEST.sha256" ] && proshlyj="$(LC_ALL=C sort "$sborka/harness/self/MANIFEST.sha256")"

    # Замок 4: собрать из УЧТЁННОГО состояния пакета.
    # Паспорт передаётся ЯВНО: без довода сборщик и гейт читают боевой
    # /etc/harness/install.conf, и самотест судил машину, а не код — «здоровая»
    # проба зеленела лишь потому, что настоящие имена не встретились в
    # подставном дереве (ревью кода 12.09.2026, №10).
    local pasport="${PUBLIC_PASPORT:-$KONF_DVERI_KOREN/install.conf}"
    $ts сборка начало
    itog=$(python3 -I "$SCRIPTS_REAL/build-public.py" \
                   --пакет "$paket" --куда "$sborka" --паспорт "$pasport" \
                   --коммит "$paket_sha" 2>&1); local build_rc=$?
    $ts сборка конец "$build_rc"
    [ "$build_rc" = 0 ] || {
        say "ОТКАЗ: сборка не прошла — $itog"; return 1; }
    hesh=$(printf '%s' "$itog" | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["пакет"])' 2>/dev/null)
    # Пустой хэш означает, что вывод сборщика не разобран: дальше он ушёл бы в
    # сообщение коммита строкой «пакет » — и публичная история перестала бы
    # отвечать, из какого состояния пакета собрана (ревью кода 12.09.2026, №12).
    [ -n "$hesh" ] || { say "ОТКАЗ: не разобран вывод сборщика, хэш пакета пуст"; return 1; }
    say "замок 4 · собрано: $itog"
    # Запись «Что нового» поезда — файл сборки: ложится до индекса, и все пути (бой, --заметки,
    # --сухо, --чек-лист) судят и публикуют именно её, а не файл пакета.
    if [ -n "${TRAIN_NOTES_FILE:-}" ]; then
        cp -- "$TRAIN_NOTES_FILE" "$sborka/ЧТО-НОВОГО.md" || { say "ОТКАЗ: заметки поезда не положены в сборку"; return 1; }
    fi
    # Новый манифест написал сборщик по собранному дереву.
    сказать_смену_слоя1 "$proshlyj" "$(LC_ALL=C sort "$sborka/harness/self/MANIFEST.sha256" 2>/dev/null)"

    # Своя история у сборки: публичная ветка ведётся здесь, а не в пакете.
    [ -d "$sborka/.git" ] || git -C "$sborka" init -q -b "$PUBLIC_BRANCH"
    # Удалённый настраивается КАЖДЫЙ раз, а не только при создании .git:
    # каталог сборки мог появиться раньше (проверка секретов, ручной осмотр),
    # и тогда публичной ветки в нём нет — замок 3 судил бы по пустоте.
    # Адрес берётся у ПАКЕТА и выверяется КАЖДЫЙ раз. Прежняя редакция
    # настраивала его лишь при отсутствии: сменив адрес публичного репозитория,
    # владелец продолжал бы отправлять по старому — молча. А пустая подстановка
    # (`remote add jig ""`) завершается успешно и навсегда закрывает починку:
    # `get-url` после неё отвечает 0 (ревью кода 12.09.2026, №6).
    local adres tekushchij
    adres=$(git -C "$paket" remote get-url "$PUBLIC_REMOTE" 2>/dev/null || true)
    [ -n "$adres" ] || { say "ОТКАЗ: у пакета нет удалённого «$PUBLIC_REMOTE» — публиковать некуда"; return 1; }
    tekushchij=$(git -C "$sborka" remote get-url "$PUBLIC_REMOTE" 2>/dev/null || true)
    if [ -z "$tekushchij" ]; then
        git -C "$sborka" remote add "$PUBLIC_REMOTE" "$adres"
    elif [ "$tekushchij" != "$adres" ]; then
        say "адрес публичного изменился: $tekushchij → $adres"
        git -C "$sborka" remote set-url "$PUBLIC_REMOTE" "$adres"
    fi
    git -C "$sborka" fetch --quiet "$PUBLIC_REMOTE" 2>/dev/null || true
    drop_unpushed_trail "$sborka" || { say "ОТКАЗ: след оборванной отправки не снят"; return 1; }
    git -C "$sborka" add -A
    [ "$rezhim" = "--заметки" ] && { judge_release_notes "$sborka" "$paket"; return; }

    if [ "$rezhim" = "--чек-лист" ]; then
        checklist_sborka_locks "$sborka" "$paket" "$pasport"; return 0
    fi

    # Замок 5 (И-3): у нового репозитория своих хуков нет, и сторож секретов
    # его не сторожит — зовём явно, по временному индексу.
    local vyvod
    $ts следы начало
    lock_secrets "$sborka" && anonymize_changelog "$sborka" && lock_clean "$sborka" "$paket" "$pasport" "сборке"
    local follow_rc=$?
    $ts следы конец "$follow_rc"
    [ "$follow_rc" = 0 ] || return 1

    judge_release_notes "$sborka" "$paket" || return 1

    # Версия, VERSION и CHANGELOG — до 6г, как в чек-листе (checklist_sborka_locks): 6г судит то же
    # дерево, и ключ кэша вердикта совпадает. Иначе полный стенд строился второй раз после ворот.
    # CHANGELOG появляется ПОСЛЕ замка 6, поэтому судья чистоты зовётся второй раз
    # (замер 13.10.2026 — в заметки попадало 40 заголовков из 532).
    if ! git -C "$sborka" diff --cached --quiet; then
        release_version_write "$sborka" "$paket" || return 1
        lock_clean "$sborka" "$paket" "$pasport" "заметках релиза" || return 1
    fi

    $ts 6г-бой начало
    lock_typical_copy "$sborka"; local typical_rc=$?
    $ts 6г-бой конец "$typical_rc"
    [ "$typical_rc" = 0 ] || return 1

    # Сухой прогон доходит ровно досюда: замки 4-6 ПРОГНАНЫ, а ничего не
    # закоммичено и не отправлено. Прежде «--проверка» печатала «публиковать
    # можно», не выполнив ни одного из них: владелец видел зелёное, тратил
    # согласие (оно протухает за час) — и настоящий прогон падал на замке 6.
    if [ "$suho" = 1 ]; then
        say "сухой прогон: замки 4, 5 и 6 пройдены — публиковать можно"
        return 0
    fi

    # Состояние публичной ветки спрашивается у САМОГО удалённого (ls-remote),
    # а не у локальной копии ссылки: после упавшего push дерево не менялось,
    # индекс тих, а remote-tracking помнит прежнее — и прежняя редакция
    # отвечала «публиковать нечего» с кодом 0, хотя коммит так и не уехал
    # (ревью кода 12.09.2026, И-4: это ложь о состоянии публичной ветки).
    local tam
    tam=$(git -C "$sborka" ls-remote "$PUBLIC_REMOTE" \
          "refs/heads/$PUBLIC_BRANCH" 2>/dev/null | cut -f1)
    if git -C "$sborka" diff --cached --quiet \
       && [ -n "$tam" ] \
       && [ "$(git -C "$sborka" rev-parse HEAD 2>/dev/null)" = "$tam" ]; then
        say "публиковать нечего: опубликованное совпадает со сборкой"
        return 0
    fi
    # Нечего коммитить, но HEAD впереди удалённой — значит прошлый push не
    # прошёл: коммит не делаем, а отправку повторяем.
    if git -C "$sborka" diff --cached --quiet; then
        say "новых изменений нет, но прошлая отправка не прошла — повторяю отправку"
    else
        # Версия, VERSION и CHANGELOG записаны до 6г (см. выше) и едут этим коммитом.
        # Первая строка сообщения НЕ меняется: её разбирает update.py
        # (`бытие_из_своего_пакета`), и новый формат погасил бы извещение об
        # обновлении у всех, кто уже поставил харнес. Версия едет телом и тегом.
        # Индекс собран ДО замков — VERSION и CHANGELOG появились после него.
        git -C "$sborka" add -A
        git -C "$sborka" -c user.name="$PUBLIC_COMMIT_NAME" \
            -c user.email="$PUBLIC_COMMIT_EMAIL" \
            commit -q -m "версия от $(date +%F), пакет $hesh" \
                      -m "версия v$RELEASE_VERSION" || {
            say "ОТКАЗ: коммит сборки не прошёл"; return 1; }
    fi

    # Между замком 2 и пушем прошли минуты (замки 1, 3-6, версия): пакет, адрес,
    # вершина публичной ветки и коммиты сборки обязаны быть теми, что одобрил владелец.
    if [ "$(git -C "$paket" rev-parse HEAD 2>/dev/null)" != "$paket_sha" ]; then
        say "ОТКАЗ: пакет сдвинулся после согласия — не отправлено"; return 1
    fi
    if [ -n "${PREDMET_ZAMKA:-}" ] && ! vyvod=$(python3 -I "$SCRIPTS_REAL/lib/door_subjects.py" \
            сверить-публикацию "$PREDMET_ZAMKA" "$PACKAGE_DIR" "$sborka" "$PUBLIC_REMOTE" "$PUBLIC_BRANCH" \
            ${PACKAGE_VIEW:+"$paket_sha" "${LOG_DIR:-}/$TRAIN_JOURNAL"} 2>&1); then
        say "ОТКАЗ: предмет публикации изменился после согласия — не отправлено: $vyvod"; return 1
    fi

    # Только вперёд. Публичную историю переписывает владелец руками и по своему
    # слову: у тех, кто уже склонировал, обновление держится на ff-only, и
    # force сломал бы его навсегда.
    if git -C "$sborka" rev-parse --verify -q "$PUBLIC_REMOTE/$PUBLIC_BRANCH" >/dev/null; then
        if ! git -C "$sborka" merge-base --is-ancestor \
               "$PUBLIC_REMOTE/$PUBLIC_BRANCH" HEAD; then
            say "ОТКАЗ: расхождение с публичной веткой — в неё писали помимо сборки."
            say "Разбирает человек: force здесь запрещён, он ломает обновление у всех, кто склонировал."
            return 1
        fi
    fi
    # Номер берётся из VERSION публикуемого дерева, а не из ответа счётчика: на пути
    # «коммитить нечего, повторяю отправку» счётчик не звался вовсе, а тег прошлой
    # попытки всё равно надо дожать.
    local nomer teg push_rc
    nomer=$(tr -d '[:space:]' < "$sborka/VERSION" 2>/dev/null || true)
    # Тег подписывается локально ДО отправки ветки (П10): не вышла подпись — в публичный
    # репозиторий не уходит ничего, а копия неподписанный выпуск не примет.
    if [ -n "$nomer" ]; then
        $ts подпись-тега начало
        vyvod=$(RELEASE_TAG_MESSAGE="релиз v$nomer, пакет $hesh" \
                HARNESS_INSTALL_CONF="$pasport" PUBLIC_COMMIT_NAME="${PUBLIC_COMMIT_NAME:-}" PUBLIC_COMMIT_EMAIL="${PUBLIC_COMMIT_EMAIL:-}" \
                python3 -I "$SCRIPTS_REAL/lib/release_tag.py" --подписать "$sborka" "v$nomer" 2>&1)
        push_rc=$?
        $ts подпись-тега конец "$push_rc"
        if [ "$push_rc" != 0 ]; then
            say "$vyvod"
            say "ОТКАЗ: тег v$nomer не подписан — ничего не отправлено"
            return 1
        fi
    fi
    $ts отправка-ветки начало
    # Ветка и тег — одной отправкой: копия с ключом, пришедшая между двумя, увидела бы выпуск без тега.
    push_retry "$sborka" --quiet "$PUBLIC_REMOTE" "HEAD:$PUBLIC_BRANCH" ${nomer:+--atomic "refs/tags/v$nomer"}; push_rc=$?
    $ts отправка-ветки конец "$push_rc"
    if [ "$push_rc" != 0 ]; then
        say "ОТКАЗ: push в $PUBLIC_BRANCH не прошёл — разберись руками"
        return 1
    fi
    # Судья тега у самого удалённого: HEAD — предок ветки, тег на том же коммите.
    if [ -z "$nomer" ]; then
        say "ВНИМАНИЕ: в сборке нет VERSION — релиз опубликован без тега"
    else
        teg="v$nomer"
        # Тег ставит и отправляет один судья: HEAD — предок ветки удалённого, VERSION == номер,
        # чужой тег не двигается, force нет.
        $ts отправка-тега начало
        vyvod=$(RELEASE_TAG_MESSAGE="релиз $teg, пакет $hesh" \
                HARNESS_INSTALL_CONF="$pasport" PUBLIC_COMMIT_NAME="${PUBLIC_COMMIT_NAME:-}" PUBLIC_COMMIT_EMAIL="${PUBLIC_COMMIT_EMAIL:-}" \
                python3 -I "$SCRIPTS_REAL/lib/release_tag.py" "$sborka" "$PUBLIC_REMOTE" "$PUBLIC_BRANCH" "$teg" 2>&1)
        push_rc=$?
        $ts отправка-тега конец "$push_rc"
        if [ "$push_rc" != 0 ]; then
            say "$vyvod"
            say "ОТКАЗ: тег $teg не поставлен — ветка опубликована, метки версии нет"
            return 1
        fi
        say "релиз помечен: $teg"
        RELEASE_TAG="$teg"
    fi
    say "опубликовано: $PUBLIC_BRANCH ← сборка из пакета $hesh"
    return 0
}

# Прогоны до боевой сборки (заметки до кнопки, сухой) собирают в копии каталога сборки:
# общий PUBLIC_BUILD_DIR хранит манифест прошлого выпуска, по которому просьба кнопки
# (ask-consent.py) и боевая сборка называют смену личности/стандартов. Копия несёт и
# .git сборки: номер выпуска и прошлый выпуск для замка 6г считаются по нему.
build_in_scratch() { # $1=режим опубликовать_сборку → её код
    local kopiya rc
    kopiya=$(mktemp -d -t publish-scratch-build-XXXXXX) \
        || { say "ОТКАЗ: временный каталог сборки не создан"; return 1; }
    CLEANUP_DIRS+=("$kopiya")
    if [ -d "$PUBLIC_BUILD_DIR" ] && ! cp -a "$PUBLIC_BUILD_DIR/." "$kopiya/"; then
        say "ОТКАЗ: каталог сборки не скопирован во временный: $kopiya"; return 1
    fi
    PUBLIC_BUILD_DIR="$kopiya" опубликовать_сборку "$1"; rc=$?
    # Чек-лист судит типовую копию (6г) этой сборкой позже, после всех дешёвых замков.
    [ "$1" = "--чек-лист" ] || rm -rf "$kopiya"
    return "$rc"
}

# ── Чек-лист выпуска: все быстрые замки одним списком, до ворот ────────────
# Выпуск 0.15.0 шёл пять кругов ворот по ~45 мин, и каждый ловил одну мелочь, видную за
# минуты. Чек-лист гонит те же замки, что бой (те же функции), но не останавливается на первом
# отказе: находки копятся и печатаются все сразу под строкой итога. Ворот, типовой копии (6г),
# канала и общего каталога сборки он не трогает — сборка идёт в копии (build_in_scratch).
# Запись пропуска ворот должна пережить весь поезд (ворота и ожидание очереди слияния): иначе
# замок 3 упадёт после ворот. Согласие поезда и живое на машине судятся здесь же, до ворот:
# вердикт, видный за минуты, не должен ждать 80 минут ворот.
CHECKLIST_FINDINGS=()
CHECKLIST_WAIVER_MARGIN_SEC=3600
# Предел длины одной находки в журнале хода: суть читается с первой строки, а хвост находки
# (списки файлов, трассы) раздувает строку события, которую читают люди и разборщики.
CHECKLIST_FINDING_MAX=200

checklist_add() { # $1=метка замка $2=вывод отказа: первая строка — суть, остальное — подробности
    local first rest
    # Суть — первая строка «ОТКАЗ…»: перед ней судья мог напечатать справку (номер выпуска).
    first=$(printf '%s\n' "$2" | grep -m1 '^ОТКАЗ') || first=$(printf '%s\n' "$2" | head -1)
    rest=$(printf '%s\n' "$2" | grep -vxF -- "$first" | sed '/^$/d')
    first="${first#ОТКАЗ: }"; first="${first#"$1" · }"
    CHECKLIST_FINDINGS+=("$1 — $first${rest:+$'\n'$rest}")
}

checklist_run() { # $1=метка замка $2…=команда: зелёный вывод — строкой, красный — находкой
    local label="$1" out
    shift
    if out=$("$@" 2>&1); then [ -z "$out" ] || printf '%s\n' "$out"; else checklist_add "$label" "$out"; fi
}

# Замки 5, 6, 6в, 6б в копии сборки (индекс уже собран). Зовётся из опубликовать_сборку --чек-лист.
# Сборку помнит CHECKLIST_BUILD: по ней release_checklist судит 6г, когда дешёвые чисты.
CHECKLIST_BUILD=""
checklist_sborka_locks() { # $1=сборка $2=пакет $3=паспорт
    CHECKLIST_BUILD="$1"
    checklist_run "замок 5" lock_secrets "$1"
    checklist_run "замок 6" anonymize_changelog "$1"
    local before=${#CHECKLIST_FINDINGS[@]}
    # История публичной ветки судится только предупреждением и ищется минуты: чек-листу — дерево.
    checklist_run "замок 6" lock_clean "$1" "$2" "$3" "сборке" --без-истории
    local trace_found=$(( ${#CHECKLIST_FINDINGS[@]} - before ))
    checklist_run "замок 6в" judge_release_notes "$1" "$2"
    if git -C "$1" diff --cached --quiet; then
        say "замок 6б · в сборке нового нет — заметки релиза не судятся"
        return 0
    fi
    checklist_run "замок 6б" release_version_write "$1" "$2"
    # След в дереве сборки красит и второй суд чистоты: та же причина — не вторая находка.
    if [ "$trace_found" != 0 ]; then
        say "замок 6б · не судится: след в сборке уже назван замком 6"
        return 0
    fi
    checklist_run "замок 6б" lock_clean "$1" "$2" "$3" "заметках релиза" --без-истории
}

# Допуск поезда (замок 2) до ворот: тот же судья и ключ, что у боя, но без кнопки и без среза.
# Итог берётся у хода (его train.cut в журнале поезда): полного суда здесь нет, пока ход идёт на
# этом срезе; нет записи хода — судья судит сам. Основание называет только годный допуск — строка
# судьи, а не код выхода.
# Сбой ВЫЗОВА судьи — не «согласия нет»: трасса исключения, код выше 1 или «срез не посчитан»
# (ls-remote публичного удалённого) проходят повтором. Поезд 18.12 03:30 отказан «без согласия
# поезда», а тот же вызов в 03:4x дал основание; вывод упавшего вызова тогда не сохранился.
CHECKLIST_CONSENT_TRIES=3
CHECKLIST_CONSENT_PAUSE_SEC=3
CHECKLIST_CONSENT_OUT=""
checklist_train_consent() { # → 0 допуск поезда есть, 1 нет по существу, 2 вызов упал; ответ — в CHECKLIST_CONSENT_OUT
    local try rc slice=()
    [ -z "$TRAIN_SLICE_PACKAGE" ] || slice=(--срез "$TRAIN_SLICE_PACKAGE")
    for try in $(seq "$CHECKLIST_CONSENT_TRIES"); do
        [ "$try" = 1 ] || sleep "$CHECKLIST_CONSENT_PAUSE_SEC"
        CHECKLIST_CONSENT_OUT=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие публикация \
              --только-согласие --публикация "$PACKAGE_DIR" --поезд-итог "${slice[@]}" 2>&1); rc=$?
        if [ "$rc" = 0 ] && printf '%s\n' "$CHECKLIST_CONSENT_OUT" | grep -qxF 'основание: согласие поезда'; then
            return 0
        fi
        if [ "$rc" -le 1 ] && ! printf '%s\n' "$CHECKLIST_CONSENT_OUT" | grep -qE '^Traceback|срез не посчитан'; then
            return 1
        fi
    done
    return 2
}

# Непроверенные одной строкой «N: id, id»: первую строку находки несут train.step и сообщение
# владельцу «Поезд не ушёл», а список ниже неё туда не доходит.
pending_brief() { # $1=строки непроверенных «id (статус …)»
    printf '%s: %s' "$(printf '%s\n' "$1" | grep -c .)" "$(printf '%s\n' "$1" | awk 'NF {print $1}' | paste -sd, - | sed 's/,/, /g')"
}

# Замок 3 поезда: поезд едет сам, без слова владельца на выпуск и без срока согласия (ORDERS
# 03.12–04.12), поэтому запись пропуска ему не основание. Непроверенное он оглашает при согласии
# поезда (бой — спека поезда §5.2); без него замок 3 боя откажет после ворот — находка сейчас.
checklist_train_status() { # $1=непроверенные
    local why
    checklist_train_consent
    case $? in
        0) say "замок 3 · поезд: непроверенных $(printf '%s\n' "$1" | grep -c .) — огласятся по согласию поезда; done не ставится"
           return ;;
        1) why=$(printf '%s\n' "$CHECKLIST_CONSENT_OUT" | sed -n 's/^(согласие поезда не годно: \(.*\) — решает кнопка на срез)$/\1/p' | head -1)
           [ -n "$why" ] || why=$(printf '%s\n' "$CHECKLIST_CONSENT_OUT" | grep -v '^[[:space:]]*$' | grep -v '^предмет: ' | tail -1)
           checklist_add "замок 3" "поезд без согласия поезда (${why:-судья причины не назвал}) — замок 3 откажет после ворот; задачи без проверки владельца $(pending_brief "$1")
$(printf '%s\n' "$1" | sed 's/^/  • /')" ;;
        *) checklist_add "замок 3" "вызов согласия поезда упал (попыток $CHECKLIST_CONSENT_TRIES): $(printf '%s' "$CHECKLIST_CONSENT_OUT" | tail -c 300 | tr '\n' ' ') — задачи без проверки владельца $(pending_brief "$1")
$(printf '%s\n' "$1" | sed 's/^/  • /')" ;;
    esac
}

# Оценка длины поезда: наибольший из недавних ходов (не меньше пола) плюс ожидание замка очереди слияния.
# → CHECKLIST_TRAIN_EST_SEC; части — в TRAIN_LENGTH_*_SEC, чтобы находка называла ожидание очереди.
checklist_train_estimate() {
    TRAIN_LENGTH_HISTORY_SEC=$(train_journal_longest_sec "$LOG_DIR/$TRAIN_JOURNAL")
    TRAIN_LENGTH_QUEUE_SEC=$(( ${MERGE_QUEUE_WAIT_MIN:-30} * 60 ))
    [[ "$TRAIN_LENGTH_HISTORY_SEC" =~ ^[0-9]+$ ]] || TRAIN_LENGTH_HISTORY_SEC=0
    [ "$TRAIN_LENGTH_HISTORY_SEC" -ge "$CHECKLIST_WAIVER_MARGIN_SEC" ] || TRAIN_LENGTH_HISTORY_SEC=$CHECKLIST_WAIVER_MARGIN_SEC
    CHECKLIST_TRAIN_EST_SEC=$(( TRAIN_LENGTH_HISTORY_SEC + TRAIN_LENGTH_QUEUE_SEC ))
}

# Замок 3: непроверенные задачи диапазона. Поезд судит checklist_train_status; прочим ходам пропуск
# по записи слова владельца годен, если переживёт ворота поезда. Не пишет в канал и журнал
# публикации: пропуск здесь не тратится.
checklist_status_lock() { # $1=ход: поезд | проверка | список
    local pending until_epoch slovo left
    public_cutoff_point
    if [ -z "$SINCE" ]; then
        checklist_add "замок 3" "публичной ветки «$PUBLIC_BRANCH» ещё нет — точку отсечки называет владелец"; return
    fi
    pending=$(непроверенные_с "$SINCE" | sed '/^[[:space:]]*$/d')
    if printf '%s' "$pending" | grep -q "ОТКАЗ-ИСТОРИИ"; then
        checklist_add "замок 3" "историю проекта прочитать не удалось — судить не по чему"; return
    fi
    if printf '%s' "$pending" | grep -q "НЕТ-PyYAML"; then
        checklist_add "замок 3" "нет PyYAML — статусы задач проверить нечем"; return
    fi
    if [ -z "$pending" ]; then say "замок 3 · все задачи диапазона проверены владельцем"; return; fi
    if [ "$1" = "поезд" ]; then checklist_train_status "$pending"; return; fi
    checklist_train_estimate
    if slovo=$(proverit_zapis_propuska "$LOG_DIR" 2>/dev/null); then
        until_epoch=$(python3 -I -c 'import json,sys; print(int(json.load(open(sys.argv[1], encoding="utf-8"))["до"]))' \
                      "$LOG_DIR/publish-gates-waiver.json")
        left=$(( until_epoch - $(date +%s) ))
        if [ "$left" -ge "$CHECKLIST_TRAIN_EST_SEC" ]; then
            say "замок 3 · статусы пропущены по слову владельца «$slovo», запись годна до $(date -d "@$until_epoch" +%H:%M); непроверенных: $(printf '%s\n' "$pending" | grep -c .)"
            return
        fi
        checklist_add "замок 3" "запись о пропуске ворот истекает в $(date -d "@$until_epoch" +%H:%M) — раньше конца поезда (оценка $(( CHECKLIST_TRAIN_EST_SEC / 60 )) мин, из них ожидание очереди слияния $(( TRAIN_LENGTH_QUEUE_SEC / 60 )) мин); задачи без проверки владельца $(pending_brief "$pending")
$(printf '%s\n' "$pending" | sed 's/^/  • /')"
        return
    fi
    checklist_add "замок 3" "в публичную ветку попали бы задачи, которых владелец не проверял: $(pending_brief "$pending")
$(printf '%s\n' "$pending" | sed 's/^/  • /')"
}

# Живое на машине (журналы, процессы, индекс) по разнице «прошлый выпуск..master проекта» — та же
# выборка, что train_live после ворот. Красное живое держит поезд после 80 минут ворот; здесь оно
# видно за минуты. Прошлого выпуска нет — судить не по чему, находки нет.
checklist_live() {
    local saved_slice="$TRAIN_SLICE_PROJECT" saved_package="$TRAIN_SLICE_PACKAGE" saved_tag="$TRAIN_PREV_TAG" saved_prev="$TRAIN_PREV_PROJECT" \
          saved_link="$TRAIN_PREV_LINK" saved_red="$TRAIN_LIVE_RED_NAMES" saved_quar="$TRAIN_LIVE_QUARANTINED_NAMES" rc log
    if ! train_previous_release "$LOG_DIR"; then
        say "живое · прошлого выпуска нет — разницу судить не с чем"
    elif ! train_cut_slice "$LOG_DIR" > /dev/null; then
        checklist_add "живое" "срез поезда не выбран — разницу «прошлый выпуск..срез» судить не с чем"
    else
        log="$LOG_DIR/release-checklist-live-$(date +%Y%m%d-%H%M%S)-$BASHPID.log"
        train_live "$log"; rc=$?
        case "$rc" in
            0) ;;
            2) checklist_add "живое" "живая выборка на машине не дошла (предел выбора или сбой выбора); журнал: $log" ;;
            *) checklist_add "живое" "красное живое на машине: ${TRAIN_LIVE_RED_NAMES:-код ворот без имён}; журнал: $log" ;;
        esac
    fi
    TRAIN_SLICE_PROJECT="$saved_slice" TRAIN_SLICE_PACKAGE="$saved_package" TRAIN_PREV_TAG="$saved_tag" TRAIN_PREV_PROJECT="$saved_prev"
    TRAIN_PREV_LINK="$saved_link" TRAIN_LIVE_RED_NAMES="$saved_red" TRAIN_LIVE_QUARANTINED_NAMES="$saved_quar"
}

# Замок 2: для поезда кнопка просится после ворот, на срез, — до них согласие лишь сведение;
# проверка без поезда судит согласие на HEAD пакета сразу.
checklist_consent_lock() { # $1=ход: поезд | проверка | список
    local out
    if out=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие публикация \
             --только-согласие --публикация "$PACKAGE_DIR" 2>&1); then
        say "замок 2 · согласие владельца на публикацию есть"
    elif [ "$1" = "проверка" ]; then
        checklist_add "замок 2" "$out"
    else
        # Причина судьи — в строку: без неё «согласия нет» на стенде нельзя было отличить от сбоя носителя.
        say "замок 2 · согласия пока нет — поезд просит кнопку после ворот, на срез ($(printf '%s' "$out" | tail -1))"
    fi
}

# Сборка с дешёвыми замками (4, 5, 6, 6в, 6б); отказ сборки — находка. → 1, если файла вывода нет.
checklist_build() {
    local out rc
    out=$(mktemp -t publish-checklist-XXXXXX) || { say "ОТКАЗ: временный файл чек-листа не создан"; return 1; }
    CLEANUP_DIRS+=("$out")
    # Без подоболочки: находки копит та же оболочка, что печатает итог.
    build_in_scratch --чек-лист > "$out"; rc=$?
    if [ "$rc" != 0 ]; then checklist_add "замок 4 (сборка)" "$(cat "$out")"; else cat "$out"; fi
    rm -f "$out"
}

# Поезд: 6г (здесь или на runner) идёт фоном, ворота — сразу; стена — max(6г, ворота), итог ждёт
# обоих. Перед воротами стенд здесь стоил 10–12 мин каждого хода (v0.20.3, v0.20.8, v0.21.0).
# Конец стадии пишет сам фон: момент конца стенда, а не момент, когда ворота дошли до ожидания.
# Сборку 6г убирает обработчик выхода (она в CLEANUP_DIRS), а не чек-лист: она нужна до конца стенда.
TYPICAL_BG_PID=""
typical_background_start() { # $1=сборка
    TYPICAL_BG_OUT=$(mktemp -t publish-typical-XXXXXX); CLEANUP_DIRS+=("$TYPICAL_BG_OUT")
    say "замок 6г · старт $(date -Is)"
    train_stage 6г начало
    { lock_typical_copy "$1" > "$TYPICAL_BG_OUT" 2>&1; bg_rc=$?
      # Секунды шагов стенда — в строку конца стадии: журнал поезда видит, где ушло время.
      mapfile -t stage_fields < <(sed -n 's/^замок 6г · типовая копия: шаг «\([^»"]*\)» — \([0-9]*\) с$/шаг \1\n\2/p' "$TYPICAL_BG_OUT")
      train_stage 6г конец "$bg_rc" "${stage_fields[@]}"
      [ "$bg_rc" = 0 ] || typical_red_stops_gates
      exit "$bg_rc"; } &
    TYPICAL_BG_PID=$!
}
# Красная 6г гасит ворота поезда: иначе отказ ждал их конца на 14–18 мин (17.12 00:35→00:49,
# 23:26→23:44). Ворота — прочие потомки хода ($$), гаснут деревом, как 6г в typical_background_stop.
typical_red_stops_gates() {
    local c
    for c in $(pgrep -P "$$"); do
        [ "$c" = "$BASHPID" ] || kill $(process_tree "$c") 2>/dev/null
    done
}
typical_background_join() { # → 0 годится или не запускался, 1 отказ
    local rc
    [ -n "$TYPICAL_BG_PID" ] || return 0
    wait "$TYPICAL_BG_PID"; rc=$?; TYPICAL_BG_PID=""
    say "замок 6г · конец $(date -Is)"
    cat "$TYPICAL_BG_OUT"
    # Находки хода — причина и хвост вывода судьи: журнал поезда помнит, почему 6г отказал.
    [ "$rc" = 0 ] || TRAIN_FINDINGS="замок 6г: $(typical_refusal "$rc" "$(cat "$TYPICAL_BG_OUT")")"
    return "$rc"
}
# Ход оборван (сигнал или выход между стартом и ожиданием): 6г гаснет со всеми потомками, иначе
# клиент runner живёт сиротой, а обработчик выхода стирает сборку у него из-под ног.
process_tree() { local c; echo "$1"; for c in $(pgrep -P "$1"); do process_tree "$c"; done; }
typical_background_stop() {
    kill $(process_tree "$TYPICAL_BG_PID") 2>/dev/null
    wait "$TYPICAL_BG_PID" 2>/dev/null; TYPICAL_BG_PID=""
}

# → 0 находок нет, 1 есть; печатает пройденные пункты, итог и ПОД итогом нумерованные находки.
release_checklist() { # $1=ход: поезд | проверка | список
    local t0 rc n=0 f out
    t0=$(date +%s)
    CHECKLIST_FINDINGS=()
    say "=== чек-лист выпуска: быстрые замки до ворот ==="
    train_stage чек-лист начало
    checklist_build || return 1
    # Пакет ушёл вперёд за ход сборки — сборка устарела, а не грязна: пересобрать и судить свежую.
    if printf '%s\n' "${CHECKLIST_FINDINGS[@]}" | grep -q 'остатки прошлой сборки'; then
        say "сборка устарела: пакет ушёл вперёд — пересобираю и сужу свежую"
        rm -rf "$CHECKLIST_BUILD"
        CHECKLIST_FINDINGS=()
        checklist_build || return 1
    fi
    # Срок карантина держит очередь (П2б): здесь только тревога смене, находкой не бывает.
    python3 -I "$SCRIPTS_REAL/gates-quarantine.py" --сроки \
        --карантин "$PROJECT_DIR/harness/config/gates-quarantine.yaml" --карта "$PROJECT_DIR/dev-map.yaml" \
        || say "  тревога · сроки карантина: суд вернул $? — поезд не держит, срок держит очередь"
    checklist_status_lock "$1"
    checklist_consent_lock "$1"
    # Тяжёлое — последним и только при чистых дешёвых: находка 6в не ждёт часа типовой копии.
    if [ "${#CHECKLIST_FINDINGS[@]}" = 0 ] && [ -d "$CHECKLIST_BUILD" ]; then
        checklist_run "замок 6г" lock_typical_reds "$CHECKLIST_BUILD"
    fi
    if [ "${#CHECKLIST_FINDINGS[@]}" = 0 ]; then checklist_live
    else say "живое · отложено: есть находки дешёвых замков — сначала их"; fi
    # Полный стенд 6г поезда — уже не чек-лист, а своя стадия рядом с воротами: конец чек-листа — здесь.
    train_stage чек-лист конец "$(( ${#CHECKLIST_FINDINGS[@]} > 0 ))" находок "${#CHECKLIST_FINDINGS[@]}"
    if [ "${#CHECKLIST_FINDINGS[@]}" != 0 ]; then
        say "замок 6г · отложен: есть находки дешёвых замков — сначала их"
    elif [ -d "$CHECKLIST_BUILD" ] && [ "$1" = поезд ]; then
        typical_background_start "$CHECKLIST_BUILD"; CHECKLIST_BUILD=""
    elif [ -d "$CHECKLIST_BUILD" ]; then
        checklist_run "замок 6г" lock_typical_copy "$CHECKLIST_BUILD"
    fi
    rm -rf "$CHECKLIST_BUILD"
    say "=== чек-лист выпуска: находок ${#CHECKLIST_FINDINGS[@]}, секунд $(( $(date +%s) - t0 )) ==="
    for f in "${CHECKLIST_FINDINGS[@]}"; do
        n=$((n + 1))
        printf '%s. %s\n' "$n" "$(printf '%s' "$f" | sed '2,$s/^/   /')"
    done
    [ "${#CHECKLIST_FINDINGS[@]}" = 0 ]
}

# ── Дверь переписи публичной истории ───────────────────────────────────────
# Обычный путь — только вперёд (ff-only), и это держит обновление у тех, кто
# уже склонировал. Перепись истории — решение владельца, и ей нужна законная
# дверь, а не ручной force: сторож команд пускает к публичному удалённому
# только этот скрипт. Дверь отправляет ГОТОВУЮ копию истории одной атомарной
# отправкой, и каждая ссылка отправляется с арендой на тот sha, что дверь
# прочла: чужой коммит, пришедший между чтением и отправкой, отвергнет всё.
# Срок кнопки на перепись — owner_word.СРОК_ВИДА_МИН (60 мин).

# Ссылки репозитория, ветки и теги: «sha ref», отсортированно. Теги — sha
# самого объекта тега, не пересечённый: аренда сверяется именно с ним.
ssylki_kopii() { # $1=репозиторий
    git -C "$1" for-each-ref --format='%(objectname) %(refname)' refs/heads refs/tags | sort
}

# Ссылки публичного удалённого по адресу; HEAD и «^{}» отбрасываются.
ssylki_udalyonnogo() { # $1=адрес → «sha ref»; код 1, если спросить не удалось
    local otvet
    otvet=$(git ls-remote "$1" 'refs/heads/*' 'refs/tags/*' 2>/dev/null) || return 1
    printf '%s\n' "$otvet" | awk 'NF == 2 && $2 !~ /\^\{\}$/ {print $1, $2}' | sort
}

# Бэкап годен, если verify проходит и из него реально разворачивается
# репозиторий: verify судит заголовок и обрезанный пакет не замечает.
proverit_bekap() { # $1=файл $2=рабочий каталог
    [ -f "$1" ] || { say "ОТКАЗ: бэкап (bundle) не найден: $1"; return 1; }
    git init -q "$2/verify" && git -C "$2/verify" bundle verify "$1" >/dev/null 2>&1 \
        || { say "ОТКАЗ: бэкап (bundle) не проходит git bundle verify: $1"; return 1; }
    git clone -q --bare "$1" "$2/clone" >/dev/null 2>&1 && git -C "$2/clone" fsck --no-dangling >/dev/null 2>&1 \
        || { say "ОТКАЗ: бэкап (bundle) не разворачивается в репозиторий — пакет внутри повреждён: $1"; return 1; }
}

# Прежняя публичная история обязана лежать в бэкапе целиком: откат из него —
# единственный путь назад.
bekap_pokryvaet() { # $1=файл $2=«sha ref» удалённого
    local golovy stroka
    golovy=$(git bundle list-heads "$1" 2>/dev/null)
    while IFS= read -r stroka; do
        grep -qxF "$stroka" <<< "$golovy" || {
            say "ОТКАЗ: в бэкапе (bundle) нет ссылки «${stroka#* }» с её нынешним sha — бэкап устарел"
            return 1; }
    done <<< "$2"
}

# Ссылки удалённого и копии должны совпадать ПО ИМЕНАМ: лишнее у удалённого
# (чужая работа) или у копии (тег, которого люди не видели) — решение человека.
sverit_imena_ssylok() { # $1=«sha ref» удалённого $2=«sha ref» копии
    local tam u_nas lishnee
    tam=$(printf '%s\n' "$1" | cut -d' ' -f2 | LC_ALL=C sort); u_nas=$(printf '%s\n' "$2" | cut -d' ' -f2 | LC_ALL=C sort)
    lishnee=$(LC_ALL=C comm -23 <(printf '%s\n' "$tam") <(printf '%s\n' "$u_nas") | paste -sd' ')
    [ -z "$lishnee" ] || { say "ОТКАЗ: на удалённом есть ссылки, которых нет в копии: $lishnee"; return 1; }
    lishnee=$(LC_ALL=C comm -13 <(printf '%s\n' "$tam") <(printf '%s\n' "$u_nas") | paste -sd' ')
    [ -z "$lishnee" ] || { say "ОТКАЗ: в копии есть ссылки, которых нет на удалённом: $lishnee"; return 1; }
}

# Гейт чистоты по ИСТОРИИ копии. Сам гейт на историю отвечает кодом 0 и лишь
# предупреждает (убрать её можно только перезаписью — то есть этой дверью), а
# здесь перепись и есть то, что должно убрать следы: дверь считает находки сама.
# Свежесть метки не судим: дерево копии уже опубликовано и сверено с деревом
# сборки, а метка называет пакет, из которого оно собрано; пересобрать нельзя.
proverit_chistotu_kopii() { # $1=копия $2=паспорт
    local vyvod rc=0
    vyvod=$(python3 -I "$SCRIPTS_REAL/check-public-clean.py" "$1" \
                --пакет "$PACKAGE_DIR" --проект "$PROJECT_DIR" --паспорт "$2" \
                --свежесть-не-судить 2>&1) || rc=$?
    if [ "$rc" != 0 ] || grep -q '⚠ история' <<< "$vyvod"; then
        say "ОТКАЗ: в копии остались следы установки (гейт чистоты, код $rc)"
        printf '%s\n' "$vyvod" | sed 's/^/  /'
        return 1
    fi
}

# Согласие владельца на перепись — «Да» кнопкой на предмет переписи (вершина удалённого ДО входит
# в предмет: после переписи прежнее «Да» повторный force-push не откроет). Нет кнопки — ворота
# сами просят её; рабочий каталог двери убирает обработчик выхода.
PREDMET_PEREPISI=""
vzyat_soglasie_dveri() { # $1=копия
    local otvet
    otvet=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие перепись \
                --только-согласие --просить --перепись "$1" 2>&1) || {
        say "ОТКАЗ: $otvet"
        return 1; }
    # Предмет, по которому открыта дверь; перед force-push он пересчитывается.
    PREDMET_PEREPISI=$(printf '%s\n' "$otvet" | sed -n 's/^предмет: //p' | tail -1)
    [ -n "$PREDMET_PEREPISI" ] || { say "ОТКАЗ: ворота не назвали предмет переписи"; return 1; }
}

# Сборка переводится на новую историю: fetch берёт ветку и теги v*, ветка
# переставляется под проверкой старого sha, индекс сбрасывается.
perevesti_sborku() { # $1=адрес $2=новый sha ветки
    local sborka="$PUBLIC_BUILD_DIR" star
    star=$(git -C "$sborka" rev-parse "refs/heads/$PUBLIC_BRANCH") || return 1
    git -C "$sborka" remote set-url "$PUBLIC_REMOTE" "$1" 2>/dev/null \
        || git -C "$sborka" remote add "$PUBLIC_REMOTE" "$1" || return 1
    git -C "$sborka" fetch -q "$PUBLIC_REMOTE" \
            "+refs/heads/$PUBLIC_BRANCH:refs/remotes/$PUBLIC_REMOTE/$PUBLIC_BRANCH" '+refs/tags/v*:refs/tags/v*' \
        && git -C "$sborka" update-ref "refs/heads/$PUBLIC_BRANCH" "$2" "$star" \
        && git -C "$sborka" reset -q
}

perepisat_istoriyu() { # $1=каталог копии $2=файл бэкапа
    local kopiya bekap adres pasport tam u_nas refy="" stroka sha ref novyj soobshchenie rabochij
    local -a arendy=() spisok=()
    kopiya=$(readlink -f "$1" 2>/dev/null); bekap=$(readlink -f "$2" 2>/dev/null)
    say "=== перепись публичной истории: копия → $PUBLIC_REMOTE/$PUBLIC_BRANCH ==="
    git -C "${kopiya:-/нет}" rev-parse --git-dir >/dev/null 2>&1 \
        || { say "ОТКАЗ: копии (репозитория) нет: $1"; return 1; }
    git -C "$kopiya" rev-parse -q --verify "refs/heads/$PUBLIC_BRANCH" >/dev/null \
        || { say "ОТКАЗ: в копии нет ветки «$PUBLIC_BRANCH»"; return 1; }
    [ -n "$bekap" ] || { say "ОТКАЗ: не указан бэкап (bundle): --бэкап <файл.bundle>"; return 1; }
    rabochij=$(mktemp -d)
    CLEANUP_DIRS+=("$rabochij")
    proverit_bekap "$bekap" "$rabochij" || return 1
    say "бэкап: $bekap, sha256 $(sha256sum "$bekap" | cut -d' ' -f1)"

    adres=$(git -C "$PACKAGE_DIR" remote get-url "$PUBLIC_REMOTE" 2>/dev/null || true)
    [ -n "$adres" ] || { say "ОТКАЗ: у пакета нет удалённого «$PUBLIC_REMOTE» — публиковать некуда"; return 1; }
    tam=$(ssylki_udalyonnogo "$adres") && [ -n "$tam" ] \
        || { say "ОТКАЗ: ссылок публичного удалённого прочитать не удалось (или их нет)"; return 1; }
    u_nas=$(ssylki_kopii "$kopiya")
    sverit_imena_ssylok "$tam" "$u_nas" || return 1
    bekap_pokryvaet "$bekap" "$tam" || return 1
    [ "$(git -C "$PUBLIC_BUILD_DIR" rev-parse "refs/heads/$PUBLIC_BRANCH" 2>/dev/null) refs/heads/$PUBLIC_BRANCH" \
        = "$(printf '%s\n' "$tam" | grep " refs/heads/$PUBLIC_BRANCH\$")" ] \
        || { say "ОТКАЗ: ветка сборки не равна ветке удалённого — в сборке неопубликованное"; return 1; }

    [ "$(git -C "$kopiya" rev-parse "refs/heads/$PUBLIC_BRANCH^{tree}")" \
        = "$(git -C "$PUBLIC_BUILD_DIR" rev-parse "refs/heads/$PUBLIC_BRANCH^{tree}" 2>/dev/null)" ] \
        || { say "ОТКАЗ: дерево ветки в копии не равно дереву локальной сборки — перепись меняет историю, не содержимое"; return 1; }
    # Паспорт передаётся явно, как в замке 6: иначе гейт читает боевой.
    pasport="${PUBLIC_PASPORT:-$KONF_DVERI_KOREN/install.conf}"
    proverit_chistotu_kopii "$kopiya" "$pasport" || return 1
    say "проверки пройдены: ссылки сверены, бэкап покрывает удалённый, дерево равно сборке, следов в истории нет"

    vzyat_soglasie_dveri "$kopiya" || return 1
    while read -r sha ref; do
        arendy+=("--force-with-lease=$ref:$sha")
    done <<< "$tam"
    # Без «+» в refspec: принудительность даёт ТОЛЬКО аренда. «+» отменил бы её проверку.
    while read -r sha ref; do
        spisok+=("$ref:$ref")
    done <<< "$u_nas"
    # Между «Да» и отправкой удалённый и копия обязаны остаться теми же, что на кнопке.
    soobshchenie=$(python3 -I "$SCRIPTS_REAL/lib/door_subjects.py" сверить-перепись "$PREDMET_PEREPISI" \
                       "$kopiya" "$PACKAGE_DIR" "$PUBLIC_REMOTE" "$PUBLIC_BRANCH" 2>&1) \
        || { say "ОТКАЗ: $soobshchenie"; return 1; }
    if ! git -C "$kopiya" push --atomic "${arendy[@]}" "$adres" "${spisok[@]}" 2>&1; then
        say "ОТКАЗ: атомарная отправка не прошла (удалённый ушёл вперёд или отверг) — ничего не изменено"
        return 1
    fi
    say "отправлено одной атомарной отправкой: ссылок $(printf '%s\n' "$u_nas" | grep -c .)"
    say "откат: бэкап $bekap; прежние ссылки удалённого:"
    printf '%s\n' "$tam" | sed 's/^/  /'
    say "откат: git clone --mirror $bekap <каталог> && git -C <каталог> push --mirror <адрес «$PUBLIC_REMOTE» из git remote get-url>"
    [ "$(ssylki_udalyonnogo "$adres")" = "$u_nas" ] \
        || { say "ОТКАЗ: после отправки ссылки удалённого не равны ссылкам копии — смотри откат выше"; return 1; }
    novyj=$(git -C "$kopiya" rev-parse "refs/heads/$PUBLIC_BRANCH")
    perevesti_sborku "$adres" "$novyj" \
        || { say "ОТКАЗ: удалённый переписан, но сборку перевести не удалось — смотри откат выше"; return 1; }
    say "переписано: удалённый == копия, сборка переведена на новую историю"
}

if [ "${1:-}" = "--selftest" ]; then
    ok=1
    # Ход поезда ниже идёт в этом же процессе, а паспорт машины уже загружен: с её RUNNER_KINDS
    # выбор ушёл бы на настоящий runner с sha двора. Стенды двери читают свой паспорт.
    RUNNER_KINDS=""
    # Имя файла замка знает один модуль; пробы ниже берут его отсюда.
    MERGE_QUEUE_LOCK_NAME="$(basename "$(python3 -I "$SCRIPTS_REAL/lib/queue_lock.py" path .)")"
    # БОЛЬНОЙ СЛУЧАЙ первым: несуществующая ветка обязана дать отказ, а не
    # молчаливый успех — «опубликовано» без публикации хуже, чем отказ.
    # Пустые переменные окружения проба создать НЕ может: скрипт читает
    # harness.conf и перезаписывает их. Условие создаётся пустым конфигом —
    # иначе проба судит машину, а не код (она молча падала до 11.09.2026).
    # Паспорт задан, а ветки пусты: условие пробы — ИМЕННО незаданные ветки.
    # Прежде проба подавала пустой конфиг целиком, и после снятия умолчания
    # пути скрипт честно отказывал раньше — про PROJECT_DIR (12.09.2026).
    # Дверь берёт паспорт рядом с СОБОЙ, а не из окружения: стенд кладёт КОПИЮ двери в
    # свой каталог, и паспорт стенда ей даёт HARNESS_DOOR_STAND_HOME (как у drop-database.sh).
    STEND=$(mktemp -d); mkdir -p "$STEND/scripts"
    cp "$SCRIPTS_REAL/publish.sh" "$STEND/scripts/publish.sh"
    ln -s "$SCRIPTS_REAL/lib" "$STEND/scripts/lib"
    ln -s "$SCRIPTS_REAL/judge-slice.sh" "$STEND/scripts/judge-slice.sh"
    PUSTOJ_KONFIG="$STEND/install.conf"
    printf 'PROJECT_DIR="%s"\nPUBLIC_BRANCH=""\n' "$(mktemp -d)" > "$PUSTOJ_KONFIG"
    OUT=$(HARNESS_DOOR_STAND_HOME="$STEND" bash "$STEND/scripts/publish.sh" --проверка 2>&1); RC=$?
    if [ "$RC" = 2 ] && grep -q "PUBLIC_BRANCH" <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: ветки не заданы — отказ с внятной причиной"
    else
        echo "  ПЛОХО ветки не заданы: код $RC, ответ: ${OUT:0:120}"; ok=0
    fi
    # БОЛЬНОЙ СЛУЧАЙ: паспорта нет вовсе. Прежде здесь стоял наш путь
    # умолчанием — скрипт брался публиковать ЧУЖУЮ установку как свою.
    : > "$PUSTOJ_KONFIG"
    OUT=$(HARNESS_DOOR_STAND_HOME="$STEND" bash "$STEND/scripts/publish.sh" --проверка 2>&1); RC=$?
    rm -rf "$STEND"
    if [ "$RC" != 0 ] && grep -q "PROJECT_DIR" <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: без паспорта отказ вслух, а не чужой каталог"
    else
        echo "  ПЛОХО без паспорта: код $RC, ответ: ${OUT:0:120}"; ok=0
    fi
    # БОЛЬНОЙ СЛУЧАЙ 2: сегодняшние задачи лежат в статусе test — замок обязан
    # их назвать. Прежняя редакция читала историю ПАКЕТА, где трейлеров нет, и
    # молча отвечала «всё проверено».
    # Смысл пробы — ЧТЕНИЕ ИСТОРИИ: замок обязан брать id задач из истории
    # ПРОЕКТА (там трейлеры Dev-Map), а не пакета, где их ноль. Прежняя
    # редакция судила по тому, остались ли в живой карте непроверенные
    # задачи, — и 14.09.2026 покраснела ровно потому, что их закрыли: проба
    # совпадала с состоянием машины вместо того, чтобы создавать своё условие.
    # Проба СТРОИТ свою историю: репозиторий, два коммита, трейлер в одном.
    # Прежняя редакция считала трейлеры за сутки в ЖИВОЙ истории машины и
    # 21.09.2026 покраснела на исправном коде — с 14.09 коммитов не было.
    ISTORIYA_DVOR=$(mktemp -d)
    (
        cd "$ISTORIYA_DVOR" || exit 1
        git init -q . && git config user.email проба@проба && git config user.name проба
        echo первый > a.txt && git add a.txt
        git commit -q -m "без трейлера"
        echo второй > b.txt && git add b.txt
        printf 'с трейлером\n\nDev-Map: hr.проба-чтения-истории\n' | git commit -q -F -
    ) >/dev/null 2>&1
    NASHLI=$(PROJECT_DIR="$ISTORIYA_DVOR" ids_iz_istorii "")
    if [ "$NASHLI" = "hr.проба-чтения-истории" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: трейлер из истории ПРОЕКТА прочитан (своё условие, не живая машина)"
    else
        echo "  ПЛОХО замок не читает трейлер Dev-Map из истории: вышло «$NASHLI»"; ok=0
    fi
    # Коммит без трейлера в тот же счёт не идёт: иначе «прочитали» нельзя
    # отличить от «нашли что попало».
    if [ "$(PROJECT_DIR="$ISTORIYA_DVOR" ids_iz_istorii "" | grep -c .)" = 1 ]; then
        echo "  ок    коммит без трейлера в счёт не идёт"
    else
        echo "  ПЛОХО коммит без трейлера попал в счёт"; ok=0
    fi
    # Поезд судит замок 3 до СРЕЗА проекта: задача, влитая после среза, едет следующим поездом.
    DO_SREZA=$(git -C "$ISTORIYA_DVOR" rev-parse HEAD~1)
    printf 'lines: []\n' > "$ISTORIYA_DVOR/dev-map.yaml"
    if [ -z "$(PROJECT_DIR="$ISTORIYA_DVOR" TRAIN_SLICE_PROJECT="$DO_SREZA" непроверенные_с "")" ] \
       && [ -n "$(PROJECT_DIR="$ISTORIYA_DVOR" TRAIN_SLICE_PROJECT="" непроверенные_с "")" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — замок 3 читает трейлеры до среза проекта, не до HEAD"
    else
        echo "  ПЛОХО поезд: замок 3 судит трейлер, влитый после среза проекта"; ok=0
    fi
    # ОТКАЗ git ≠ пустая история: замок, прочитавший отказ как чистоту, выпустил
    # бы наружу непроверенное.
    PROJECT_DIR="$ISTORIYA_DVOR/нет-такого" ids_iz_istorii "" >/dev/null 2>&1
    if [ $? = 2 ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: git отказал — код 2, а не пустота"
    else
        echo "  ПЛОХО отказ git прочитан как пустая история"; ok=0
    fi
    OTKAZ_VYVOD=$(PROJECT_DIR="$ISTORIYA_DVOR/нет-такого" непроверенные_с "")
    if [ "$OTKAZ_VYVOD" = "ОТКАЗ-ИСТОРИИ" ]; then
        echo "  ок    отказ доходит до читателя словом, а не молчанием"
    else
        echo "  ПЛОХО отказ истории не дошёл до читателя: «$OTKAZ_VYVOD»"; ok=0
    fi
    rm -rf "$ISTORIYA_DVOR"
    # БОЛЬНОЙ СЛУЧАЙ 3: разбор статусов витрины судится своим самотестом —
    # тем же файлом, который зовёт замок, а не его копией здесь.
    if python3 -I "$SCRIPTS_REAL/vitrina_status.py" --selftest | tail -1 \
       | grep -q "САМОТЕСТ ПРОЙДЕН"; then
        echo "  ок    разбор статусов витрины: «принято» не держит, «test» держит"
    else
        echo "  ПЛОХО самотест разбора статусов витрины не прошёл"; ok=0
    fi
    # БОЛЬНОЙ СЛУЧАЙ 4: разбор названий упал — владельцу всё равно уходят номера карточек, а не
    # пустой хвост «…тобой, » (весть «публикую по твоему слову» без списка непроверенного — И-4).
    NAZV_DVOR=$(mktemp -d); mkdir -p "$NAZV_DVOR/lib"
    printf 'raise SystemExit(1)\n' > "$NAZV_DVOR/lib/release_draft.py"
    NAZV_VYVOD=$(printf 'hr.x (статус test)\n' | SCRIPTS_REAL="$NAZV_DVOR" PROJECT_DIR="$NAZV_DVOR" nazvaniya_neproverennyh 2>/dev/null || true)
    if grep -q 'hr.x' <<< "$NAZV_VYVOD"; then
        echo "  ок    разбор названий упал — владельцу уходят номера карточек, хвост не пуст"
    else
        echo "  ПЛОХО разбор названий упал, а хвост вести пуст: «$NAZV_VYVOD»"; ok=0
    fi
    rm -rf "$NAZV_DVOR"
    # Далёкое будущее: задач нет — и замок обязан молчать, а не выдумывать.
    if [ -z "$(непроверенные_с "$(date -d '1 day' +%Y-%m-%dT%H:%M:%S)")" ]; then
        echo "  ок    задач после момента нет — замок молчит"
    else
        echo "  ПЛОХО замок нашёл задачи в будущем"; ok=0
    fi
    # ── пути публикации СБОРКИ: подставной пакет и подставной удалённый ──
    # Улика «push не звался» — состояние удалённого репозитория, а не
    # подставной git в PATH: подставной git сломал бы и саму сборку, и проба
    # судила бы свою заглушку вместо кода (правило смены 12.09.2026).
    T=$(mktemp -d)
    proba_dvor() {  # готовит подставные пакет, удалённый и конфиги; печатает каталог
        local dvor="$1"
        mkdir -p "$dvor/пакет/harness/config" "$dvor/пакет/harness/память" \
                 "$dvor/пакет/harness/шаблоны-задач" "$dvor/сборка"
        printf '# харнес\n@STATE.md\n' > "$dvor/пакет/harness/CLAUDE.md"
        printf 'состояние\n' > "$dvor/пакет/harness/STATE.md"
        printf '# ТОН\nзамер речи\n' > "$dvor/пакет/harness/память/TONE.md"
        printf '# ТОН\n\n<!-- потолки: мягкий=700 жёсткий=1500 -->\n' \
            > "$dvor/пакет/harness/шаблоны-задач/ТОН-заготовка.md"
        printf 'исключить: []\nзаменить_шаблоном:\n  harness/память/TONE.md: harness/шаблоны-задач/ТОН-заготовка.md\nобезличить_ключи: [PROJECT_DIR]\nоставить: [harness/CLAUDE.md]\n' \
            > "$dvor/пакет/harness/config/public-build.yaml"
        : > "$dvor/пакет/ЧТО-НОВОГО.md"
        proba_zapis "$dvor" "${2:-Выпуск 0.1.0: первый}"
        git -C "$dvor/пакет" init -q -b master
        git -C "$dvor/пакет" add -A
        git -C "$dvor/пакет" -c user.name=t -c user.email=t@t commit -qm проба
        git init -q --bare "$dvor/удалённый.git"
        git -C "$dvor/пакет" remote add jig "$dvor/удалённый.git"
        printf 'PROJECT_DIR="%s"\nAGENT_USER="подставной"\nLOG_DIR="%s"\nPROJECT_NAME="Подставной"\nTG_CHAT_ID="100000001"\nPRODUCT_DIR="tovar"\n' \
            "$PROJECT_DIR" "$dvor" > "$dvor/паспорт.conf"
        # Подпись тега (П10): у двора свой ключ, паспорт его называет; настоящего ключа проба не касается.
        ssh-keygen -q -t ed25519 -N "" -C proba -f "$dvor/ключ-выпуска" < /dev/null
        printf 'RELEASE_SIGNING_KEY_FILE="%s"\n' "$dvor/ключ-выпуска" >> "$dvor/паспорт.conf"
        printf 'PUBLIC_REMOTE="jig"\nPUBLIC_BRANCH="master"\nPUBLIC_BUILD_DIR="%s"\nPUBLIC_COMMIT_NAME="проба-харнес"\nPUBLIC_COMMIT_EMAIL="proba@harness.local"\n' \
            "$dvor/сборка" > "$dvor/харнес.conf"
        # Подставной судья типовой копии (замок 6г): код — из файла typical-rc двора,
        # доводы — в typical-args; настоящий стенд весит гигабайт и идёт своей пробой.
        printf '#!/usr/bin/env python3\nimport sys, pathlib\nd = pathlib.Path(%s)\n"--повтор-красных" in sys.argv and sys.exit(print("типовая копия: красных прошлого отказа нет (подставной)"))\n(d / "typical-args").write_text(" ".join(sys.argv[1:]) + " | прошлое: " + ",".join(sorted(p.name for p in pathlib.Path(sys.argv[2]).iterdir())) + " | новое VERSION: " + ((pathlib.Path(sys.argv[4]) / "VERSION").read_text().strip() if (pathlib.Path(sys.argv[4]) / "VERSION").is_file() else "нет"))\nrc =int((d / "typical-rc").read_text()) if (d / "typical-rc").exists() else 0\nprint("типовая копия: новая красная «изоляция tmux»: свой файл копии" if rc else "типовая копия: новых красных нет (подставной)")\nsys.exit(rc)\n' \
            "'$dvor'" > "$dvor/typical-stub.py"
    }
    proba_zapis() {  # $1=двор $2=название: новая запись простым языком СВЕРХУ заметок
        local fajl="$1/пакет/ЧТО-НОВОГО.md" staroe
        staroe=$(cat "$fajl")
        printf '# Что нового\n\n## 2026-10-24 — %s\n\n### Исправлено\n\n- Сессия больше не обрывается.\n\n### Что изменилось для вас\n\n- Ничего делать не нужно.\n\n%s\n' \
            "$2" "${staroe#\# Что нового}" > "$fajl"
    }
    proba_publ() {  # запускает публикацию сборки в подставном дворе
        # ПОДОБОЛОЧКА: присваивания перед вызовом ФУНКЦИИ остаются в оболочке
        # после возврата, и дворы протекали друг в друга — проба, забывшая
        # задать переменную, зеленела на наследстве соседней.
        local dvor="$1"
        (
            PACKAGE_DIR="$dvor/пакет" PUBLIC_BUILD_DIR="$dvor/сборка" \
            PUBLIC_REMOTE=jig PUBLIC_BRANCH=master \
            PUBLIC_COMMIT_NAME="проба-харнес" PUBLIC_COMMIT_EMAIL="proba@harness.local" \
            PUBLIC_PASPORT="$dvor/паспорт.conf" TYPICAL_COPY_CHECK="$dvor/typical-stub.py" \
            HARNESS_INSTALL_CONF="$dvor/паспорт.conf" \
            LOG_DIR="$dvor" PROJECT_DIR="$PROJECT_DIR" опубликовать_сборку 2>&1
        )
    }
    kommitov() { git -C "$1" rev-list --count master 2>/dev/null || echo 0; }

    # ДВЕРЬ ЗАМКА 1: пропуск полного прогона по слову владельца. Двор — подставной
    # проект с заглушками ворот: проба судит выбор прогона, а не сами ворота.
    proba_vorota() { # $1=двор $2=запись (json или пусто) → печатает вывод замка
        local d="$1"
        mkdir -p "$d/проект/scripts" "$d/проект/harness/config" "$d/лог"
        # Быстрая дверь открывается, только если скан секретов в составе быстрых ворот.
        printf 'checks:\n  - name: секреты\n    cmd: bash scripts/check-secrets.sh "$ROOT"\n' \
            > "$d/проект/harness/config/gates-hackathon.yaml"
        printf '#!/bin/sh\necho "gates $*" >> "%s/звали"\n' "$d" > "$d/проект/scripts/gates.sh"
        printf '#!/bin/sh\necho "secrets" >> "%s/звали"\n' "$d" > "$d/проект/scripts/check-secrets.sh"
        printf 'open("%s/звали","a").write("build\\n")\n' "$d" > "$d/проект/scripts/build-public.py"
        [ -n "$2" ] && printf '%s' "$2" > "$d/лог/publish-gates-waiver.json"
        ( PROJECT_DIR="$d/проект" zamok_vorot "$d/лог" "$d/проект/scripts" 2>&1 ); echo "rc=$?"
    }
    zapis_propuska() { # $1=выдана-смещение $2=до-смещение (сек от сейчас)
        local n; n=$(date +%s)
        printf '{"слово":"без прогона полного","id_входящего":"1793351076.532892567","причина":"проба","выдана":%s,"до":%s}' \
            "$((n+$1))" "$((n+$2))"
    }
    OUT=$(proba_vorota "$T/в1" ""); if grep -q 'rc=0' <<< "$OUT" \
       && grep -qx 'gates ' "$T/в1/звали" && ! grep -q -- 'хакатон' "$T/в1/звали"; then
        echo "  ок    ворота без записи о пропуске — полный прогон, как раньше"
    else echo "  ПЛОХО без записи не полный прогон: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_vorota "$T/в2" "$(zapis_propuska -60 3600)"); if grep -q 'rc=0' <<< "$OUT" \
       && grep -q 'gates --хакатон' "$T/в2/звали" && ! grep -q secrets "$T/в2/звали" \
       && grep -q build "$T/в2/звали" && grep -q 'ворота пропущены по слову владельца «без прогона полного»' "$T/в2/лог/publish.log"; then
        echo "  ок    запись о пропуске — быстрое подмножество и строка в журнале публикации"
    else echo "  ПЛОХО запись о пропуске не открыла быструю дверь: ${OUT:0:150}"; ok=0; fi
    # Просроченная запись — записи нет: полный прогон, как без неё, а не отказ.
    OUT=$(proba_vorota "$T/в3" "$(zapis_propuska -7200 -60)"); if grep -q 'rc=0' <<< "$OUT" \
       && grep -q 'пропуск ворот просрочен (до .*) — как нет пропуска' <<< "$OUT" \
       && ! grep -q 'ОТКАЗ' <<< "$OUT" \
       && grep -qx 'gates ' "$T/в3/звали" && ! grep -q -- 'хакатон' "$T/в3/звали"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: просроченная запись о пропуске — полный прогон, не отказ"
    else echo "  ПЛОХО просроченная запись: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_vorota "$T/в4" "$(zapis_propuska -60 999999)"); if grep -q 'rc=1' <<< "$OUT" \
       && grep -q 'срок' <<< "$OUT" && [ ! -e "$T/в4/звали" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: запись без конечного срока (дольше 6 часов) — не дверь"
    else echo "  ПЛОХО запись без срока пропущена: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_vorota "$T/в5" '{"слово":"","id_входящего":"1","причина":"x","выдана":1,"до":2}'); if grep -q 'rc=1' <<< "$OUT"; then
        echo "  ок    запись без цитаты владельца — не дверь"
    else echo "  ПЛОХО запись без цитаты пропущена: ${OUT:0:150}"; ok=0; fi

    # ДВЕРЬ ЗАМКА 3: та же запись пропускает статусы, владельцу уходит список.
    proba_statusy() { # $1=двор $2=запись → вывод и rc
        local d="$1"
        mkdir -p "$d/проект/scripts" "$d/лог"
        printf '#!/bin/sh\necho "$1" >> "%s/ушло"\n' "$d" > "$d/проект/scripts/tg_send.sh"
        ln -sfn "$SCRIPTS_REAL/lib" "$d/проект/scripts/lib"
        printf -- '- id: задача-а\n  title: Первая задача\n- id: задача-б\n  title: Вторая задача\n' > "$d/проект/dev-map.yaml"
        [ -n "$2" ] && printf '%s' "$2" > "$d/лог/publish-gates-waiver.json"
        ( PROJECT_DIR="$d/проект" SCRIPTS_REAL="$d/проект/scripts" CHECK_ONLY=0 propustit_statusy_po_slovu "$d/лог" $'задача-а (статус test)\nзадача-б (статус test)' 2>&1 ); echo "rc=$?"
    }
    OUT=$(proba_statusy "$T/с1" ""); if grep -q 'rc=1' <<< "$OUT" && [ ! -e "$T/с1/ушло" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: статусы без записи о пропуске — замок 3 не снят"
    else echo "  ПЛОХО без записи статусы пропущены: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_statusy "$T/с2" "$(zapis_propuska -7200 -60)"); if grep -q 'rc=1' <<< "$OUT" && [ ! -e "$T/с2/ушло" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: статусы с просроченной записью — замок 3 не снят"
    else echo "  ПЛОХО просроченная запись сняла статусы: ${OUT:0:150}"; ok=0; fi
    OUT=$(proba_statusy "$T/с3" "$(zapis_propuska -60 3600)"); if grep -q 'rc=0' <<< "$OUT" \
       && grep -q 'Первая задача; Вторая задача' "$T/с3/ушло" && grep -q 'статусы пропущены по слову владельца «без прогона полного»' "$T/с3/лог/publish.log"; then
        echo "  ок    запись о пропуске — статусы пропущены, список ушёл владельцу, строка в журнале"
    else echo "  ПЛОХО статусы по записи: ${OUT:0:150}"; ok=0; fi

    # ЗАМОК ОЧЕРЕДИ СЛИЯНИЯ: пока публикация его держит, take_lock самой очереди
    # (merge-queue.py, не копия правила) не берёт его; занятый — ожидание и отказ вслух.
    queue_takes_lock() { # $1=каталог журнала → код take_lock очереди за 1 с: 0 взяла, 8 занято
        python3 -I - "$SCRIPTS_REAL/merge-queue.py" "$1" <<'PY'
import importlib.util, sys, types
from pathlib import Path
spec = importlib.util.spec_from_file_location("queue", sys.argv[1]); queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
try:
    queue.take_lock(types.SimpleNamespace(log_dir=Path(sys.argv[2]), wait_seconds=1))[0].close()
except queue.Stop as stop:
    sys.exit(stop.code)
PY
    }
    # Чужой держатель замка держит его до знака «отпусти», а не секунды сна: под нагрузкой
    # фоновый flock брал замок позже, чем проба начинала ход, или отпускал раньше её конца.
    hold_lock() { # $1=файл замка $2=каталог знаков → возврат, когда замок взят; pid в HOLDER_PID
        rm -f "$2/держит" "$2/отпусти"
        flock -x "$1" bash -c 'touch "$1/держит"; until [ -e "$1/отпусти" ]; do sleep 0.1; done' _ "$2" &
        HOLDER_PID=$!
        until [ -e "$2/держит" ]; do sleep 0.1; done
    }
    release_held() { touch "$1/отпусти"; wait "$HOLDER_PID"; } # $1=каталог знаков
    mkdir -p "$T/очередь"
    hold_lock "$T/очередь/merge-queue.lock" "$T/очередь"
    OUT=$( (take_merge_queue_lock "$T/очередь" 1; echo "rc=$?") 2>&1 )
    if grep -q 'rc=1' <<< "$OUT" && grep -q 'очередь слияния занята, жду' <<< "$OUT" \
       && grep -q 'ОТКАЗ' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: очередь сливает — публикация ждёт и отказывает вслух по пределу"
    else echo "  ПЛОХО занятая очередь: ${OUT:0:150}"; ok=0; fi
    release_held "$T/очередь"
    # Знак «выпуск ждёт» лежит, пока публикация ждёт замок, с её живым pid, и снят после взятия.
    hold_lock "$T/очередь/merge-queue.lock" "$T/очередь"
    ( take_merge_queue_lock "$T/очередь" 600; echo "rc=$?" > "$T/очередь/итог-знака" ) >/dev/null 2>&1 &
    WAITER_PID=$!
    # Знак ждём, пока ждущий жив: вышел без знака — это и есть поломка. Предел ждущего 600 с —
    # страховка от зависания, а не часы пробы.
    until [ -s "$T/очередь/merge-queue/выпуск-ждёт" ] || ! kill -0 "$WAITER_PID" 2>/dev/null; do sleep 0.1; done
    ZNAK=$(cat "$T/очередь/merge-queue/выпуск-ждёт" 2>/dev/null)
    if [ -n "$ZNAK" ] && kill -0 "${ZNAK%% *}" 2>/dev/null; then ZNAK_ZHIV=1; else ZNAK_ZHIV=0; fi
    release_held "$T/очередь"; wait "$WAITER_PID"
    if [ "$ZNAK_ZHIV" = 1 ] && [ ! -e "$T/очередь/merge-queue/выпуск-ждёт" ] \
       && grep -qx 'rc=0' "$T/очередь/итог-знака"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: публикация ждёт замок — знак «выпуск ждёт» с живым pid, после взятия снят"
    else echo "  ПЛОХО знак ожидания выпуска: «$ZNAK» жив=$ZNAK_ZHIV; после — $(ls "$T/очередь/merge-queue" 2>&1)"; ok=0; fi
    OUT=$( (take_merge_queue_lock "$T/очередь" 60 && queue_takes_lock "$T/очередь"; echo "rc=$?") 2>&1 )
    AFTER_EXIT=$(queue_takes_lock "$T/очередь" >/dev/null 2>&1; echo $?)
    if grep -q 'rc=8' <<< "$OUT" && [ "$AFTER_EXIT" = 0 ]; then
        echo "  ок    публикация держит замок очереди слияния: очередь не сливает, после выхода замок свободен"
    else echo "  ПЛОХО замок очереди: пока держит публикация — ${OUT:0:120}; после выхода — код $AFTER_EXIT"; ok=0; fi
    # Осиротевший потомок публикации (setsid, переживает её) замка не держит: обработчик
    # выхода в подоболочке не стоит, отпускает только закрытая труба держателя.
    ( take_merge_queue_lock "$T/очередь" 5 && { setsid sleep 30 & echo "$!" > "$T/очередь/сирота"; } ) >/dev/null 2>&1
    AFTER_ORPHAN=$(queue_takes_lock "$T/очередь" >/dev/null 2>&1; echo $?)
    kill "$(cat "$T/очередь/сирота" 2>/dev/null)" 2>/dev/null
    if [ -s "$T/очередь/сирота" ] && [ "$AFTER_ORPHAN" = 0 ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: потомок пережил публикацию — очередь берёт замок сразу"
    else echo "  ПЛОХО осиротевший потомок держит очередь: код take_lock $AFTER_ORPHAN"; ok=0; fi

    # СУХОЙ ПРОГОН: замки 4-6 обязаны выполниться, а коммита и отправки быть не
    # должно. Прежде «--проверка» печатала «публиковать можно», не выполнив ни
    # одного замка: владелец видел зелёное и тратил согласие впустую (ревью
    # кода 12.09.2026, №5).
    proba_dvor "$T/сухо"
    BYLO_SUHO=$(kommitov "$T/сухо/удалённый.git")
    OUT=$( (PACKAGE_DIR="$T/сухо/пакет" PUBLIC_BUILD_DIR="$T/сухо/сборка" \
            PUBLIC_REMOTE=jig PUBLIC_BRANCH=master \
            PUBLIC_COMMIT_NAME="проба-харнес" PUBLIC_COMMIT_EMAIL="proba@harness.local" \
            PUBLIC_PASPORT="$T/сухо/паспорт.conf" PROJECT_DIR="$PROJECT_DIR" \
            опубликовать_сборку --сухо 2>&1) ); RC=$?
    STALO_SUHO=$(kommitov "$T/сухо/удалённый.git")
    if [ "$RC" = 0 ] && grep -q 'замок 6' <<< "$OUT" \
       && grep -q 'сухой прогон' <<< "$OUT" && [ "$BYLO_SUHO" = "$STALO_SUHO" ]; then
        echo "  ок    сухой прогон: замки 4-6 выполнены, ничего не отправлено"
    else
        echo "  ПЛОХО сухой прогон: код $RC, коммитов $BYLO_SUHO→$STALO_SUHO: $(printf '%s' "$OUT" | tail -2 | tr '\n' ' ')"; ok=0
    fi

    # БОЛЬНОЙ: след установки в коде сборки — отказ ДО push.
    proba_dvor "$T/чистота"
    printf 'ПУТЬ = "%s"\n' "$PROJECT_DIR" > "$T/чистота/пакет/harness/след.py"
    git -C "$T/чистота/пакет" add -A
    git -C "$T/чистота/пакет" -c user.name=t -c user.email=t@t commit -qm след
    BYLO=$(kommitov "$T/чистота/удалённый.git")
    OUT=$(proba_publ "$T/чистота"); RC=$?
    if [ "$RC" != 0 ] && grep -q 'образец=PROJECT_DIR' <<< "$OUT" \
       && [ "$(kommitov "$T/чистота/удалённый.git")" = "$BYLO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: след установки — отказ, push не звался"
    else
        echo "  ПЛОХО след установки не остановил публикацию: код $RC, ${OUT:0:100}"; ok=0
    fi

    # БОЛЬНОЙ: похожее на токен в сборке — отказ замком секретов ДО коммита.
    proba_dvor "$T/секрет"
    PREFIKS="12345678"
    OBRAZEC='TOKEN = "%s:AA%s"'   # не-секрет: образец формы, собирается из кусков
    printf "$OBRAZEC\n" "$PREFIKS" "$(printf 'a%.0s' $(seq 33))" \
        > "$T/секрет/пакет/harness/тайна.py"
    git -C "$T/секрет/пакет" add -A
    git -C "$T/секрет/пакет" -c user.name=t -c user.email=t@t commit -qm тайна
    OUT=$(proba_publ "$T/секрет"); RC=$?
    # Проба требует ПРИЧИНУ отказа, а не просто ненулевой код: «команды нет»
    # (127) выглядит как успешная защита и зеленит пробу впустую.
    if [ "$RC" != 0 ] && grep -qi 'секрет' <<< "$OUT" \
       && [ "$(kommitov "$T/секрет/удалённый.git")" = "0" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: похожее на секрет — отказ, ничего не уехало"
    else
        echo "  ПЛОХО секрет в сборке не остановил публикацию: код $RC, ${OUT:0:100}"; ok=0
    fi

    # Здоровый: чистый пакет — коммит своим автором, удалённый вырос на один.
    proba_dvor "$T/здоровый"
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    SOOBSH=$(git -C "$T/здоровый/сборка" log -1 --format=%s 2>/dev/null)
    AVTOR=$(git -C "$T/здоровый/сборка" log -1 --format=%ae 2>/dev/null)
    HESH_PAKETA=$(git -C "$T/здоровый/пакет" rev-parse --short HEAD)
    if [ "$RC" = 0 ] && [ "$(kommitov "$T/здоровый/удалённый.git")" = "1" ] \
       && grep -q "^версия от" <<< "$SOOBSH" \
       && grep -q "$HESH_PAKETA" <<< "$SOOBSH" \
       && [ "$AVTOR" = "proba@harness.local" ]; then
        echo "  ок    здоровый: сборка опубликована, автор и хэш пакета в коммите"
    else
        echo "  ПЛОХО здоровая публикация не прошла: код $RC, «$SOOBSH», автор $AVTOR"; ok=0
    fi

    # Релиз по стандарту: у опубликованного есть НОМЕР, МЕТКА и ЗАМЕТКИ.
    # Проверяется удалённый, а не локальная сборка: тег, не уехавший наружу,
    # для человека не существует.
    TEGI=$(git -C "$T/здоровый/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    VERS=$(tr -d '[:space:]' < "$T/здоровый/сборка/VERSION" 2>/dev/null)
    ZHURNAL=$(cat "$T/здоровый/сборка/CHANGELOG.md" 2>/dev/null)
    if [ -n "$VERS" ] && grep -q "v$VERS" <<< "$TEGI" \
       && grep -q "## \[$VERS\]" <<< "$ZHURNAL" \
       && grep -q "$HESH_PAKETA" <<< "$ZHURNAL"; then
        echo "  ок    релиз: версия $VERS, тег на удалённом, журнал с хэшем пакета"
    else
        echo "  ПЛОХО релиз без метки: VERSION «$VERS», теги «$TEGI», журнала знаков ${#ZHURNAL}"; ok=0
    fi

    # ВТОРОЙ РЕЛИЗ тем же путём: номер растёт, журнал НАКАПЛИВАЕТ секции.
    # Условие создаётся боевым способом — новый файл-механизм в пакете, и весь
    # путь идёт целиком, вместе со сборщиком. Он зовёт `rsync -a --delete`, а
    # VERSION и CHANGELOG.md лежат в сборке, но не в пакете: без починки
    # 12.09.2026 журнал обнулялся на каждой публикации и история версий
    # исчезала, оставляя одну секцию.
    mkdir -p "$T/здоровый/пакет/harness/demons"
    printf '#!/bin/sh\necho второй демон присмотра\n' \
        > "$T/здоровый/пакет/harness/demons/новый.sh"
    proba_zapis "$T/здоровый" "Выпуск 0.2.0: второй"
    git -C "$T/здоровый/пакет" add -A
    git -C "$T/здоровый/пакет" -c user.name=t -c user.email=t@t commit -qm "новый демон"
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    VERS2=$(tr -d '[:space:]' < "$T/здоровый/сборка/VERSION" 2>/dev/null)
    TEGI2=$(git -C "$T/здоровый/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    SEKCIJ=$(grep -c '^## \[' "$T/здоровый/сборка/CHANGELOG.md" 2>/dev/null || echo 0)
    if [ "$RC" = 0 ] && [ "$VERS2" = "0.2.0" ] && [ "$SEKCIJ" = "2" ] \
       && grep -q "v0.1.0" <<< "$TEGI2" \
       && grep -q "v0.2.0" <<< "$TEGI2"; then
        echo "  ок    второй релиз: новый механизм дал минор $VERS2, тегов 2, секций в журнале 2"
    else
        echo "  ПЛОХО второй релиз: код $RC, версия «$VERS2», теги «$TEGI2», секций $SEKCIJ"; ok=0
    fi
    TEGI="$TEGI2"
    # Бой судит 6г тем же деревом, что чек-лист: с VERSION и CHANGELOG этого выпуска. Иначе
    # ключ кэша вердикта расходится, и полный стенд строится второй раз после ворот (10.12: 18–37 мин).
    if grep -q 'новое VERSION: 0.2.0' "$T/здоровый/typical-args" 2>/dev/null; then
        echo "  ок    6г боя судит дерево с VERSION выпуска — то же, что чек-лист: кэш вердикта годен"
    else
        echo "  ПЛОХО 6г боя судит дерево без VERSION выпуска: $(grep -o 'новое VERSION: .*' "$T/здоровый/typical-args" 2>/dev/null)"; ok=0
    fi

    # БОЛЬНОЙ (замок 6г): типовая чистая копия нашла новую красную — выпуск не уходит,
    # в отказе имя проверки и причина; судье дан прошлый выпуск с удалённого.
    printf 'ещё механизм\n' > "$T/здоровый/пакет/harness/demons/третий.sh"
    proba_zapis "$T/здоровый" "Выпуск 0.3.0: с красной копии"
    git -C "$T/здоровый/пакет" add -A
    git -C "$T/здоровый/пакет" -c user.name=t -c user.email=t@t commit -qm "красная копии"
    BYLO=$(kommitov "$T/здоровый/удалённый.git")
    echo 1 > "$T/здоровый/typical-rc"
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    rm -f "$T/здоровый/typical-rc"
    if [ "$RC" != 0 ] && grep -q 'типовая чистая копия' <<< "$OUT" \
       && grep -q 'новая красная «изоляция tmux»: свой файл копии' <<< "$OUT" \
       && grep -q 'VERSION' "$T/здоровый/typical-args" \
       && [ "$(kommitov "$T/здоровый/удалённый.git")" = "$BYLO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: новая красная типовой копии — отказ с именем и причиной, push не звался"
    else
        echo "  ПЛОХО красная типовой копии не остановила выпуск: код $RC, $(cut -c1-120 "$T/здоровый/typical-args" 2>/dev/null), ${OUT: -160}"; ok=0
    fi

    # ДВЕРЬ ЗАМКА 6г: годная запись о пропуске снимает и типовую копию (слово владельца
    # 02.12.2026 «сначала опубликуй»), просроченная — нет: судья зван и отказал.
    proba_dvor "$T/слово6г"; proba_publ "$T/слово6г" >/dev/null
    printf 'ещё\n' > "$T/слово6г/пакет/ещё.txt"; proba_zapis "$T/слово6г" "Выпуск 0.1.1: по слову"
    git -C "$T/слово6г/пакет" add -A; git -C "$T/слово6г/пакет" -c user.name=t -c user.email=t@t commit -qm ещё
    echo 1 > "$T/слово6г/typical-rc"; rm -f "$T/слово6г/typical-args"
    zapis_propuska -7200 -60 > "$T/слово6г/publish-gates-waiver.json"
    OUT=$(proba_publ "$T/слово6г"); RC=$?
    if [ "$RC" != 0 ] && [ -f "$T/слово6г/typical-args" ]; then
        echo "  ок    замок 6г: просроченная запись о пропуске — судья зван, отказ"
    else echo "  ПЛОХО просроченная запись сняла 6г: код $RC, ${OUT: -120}"; ok=0; fi
    rm -f "$T/слово6г/typical-args"; zapis_propuska -60 3600 > "$T/слово6г/publish-gates-waiver.json"
    OUT=$(proba_publ "$T/слово6г"); RC=$?
    if [ "$RC" = 0 ] && [ ! -f "$T/слово6г/typical-args" ] \
       && grep -q 'замок 6г · пропущен по слову владельца «без прогона полного»' <<< "$OUT" \
       && grep -q 'типовая копия (6г) пропущена по слову' "$T/слово6г/publish.log"; then
        echo "  ок    замок 6г: годная запись о пропуске — судья не зван, выпуск ушёл, след в журнале"
    else echo "  ПЛОХО годная запись не сняла 6г: код $RC, ${OUT: -160}"; ok=0; fi

    # БОЛЬНОЙ: удалённый ушёл вперёд чужим коммитом — отказ без force.
    CHUZHOJ=$(mktemp -d)
    git clone -q "$T/здоровый/удалённый.git" "$CHUZHOJ/копия"
    printf 'чужое\n' > "$CHUZHOJ/копия/чужое.txt"
    git -C "$CHUZHOJ/копия" add -A
    git -C "$CHUZHOJ/копия" -c user.name=ч -c user.email=ч@ч commit -qm чужое
    git -C "$CHUZHOJ/копия" push -q origin master
    BYLO=$(kommitov "$T/здоровый/удалённый.git")
    printf 'ещё\n' > "$T/здоровый/пакет/новое.txt"
    proba_zapis "$T/здоровый" "Выпуск 0.3.0: третий"
    git -C "$T/здоровый/пакет" add -A
    git -C "$T/здоровый/пакет" -c user.name=t -c user.email=t@t commit -qm ещё
    OUT=$(proba_publ "$T/здоровый"); RC=$?
    # Тег — обещание версии. Ветка не уехала — тега быть не должно: иначе на
    # удалённом появилась бы метка на коммит, которого там нет.
    TEGI_POSLE=$(git -C "$T/здоровый/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    if [ "$RC" != 0 ] && grep -qi 'расхожд' <<< "$OUT" \
       && [ "$(kommitov "$T/здоровый/удалённый.git")" = "$BYLO" ] \
       && [ "$TEGI_POSLE" = "$TEGI" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: расхождение веток — отказ, история не переписана, тега нет"
    else
        echo "  ПЛОХО расхождение не остановило push: код $RC, ${OUT:0:100}"; ok=0
    fi
    rm -rf "$T" "$CHUZHOJ"

    # БОЛЬНОЙ: прошлая отправка не прошла (сеть, права, ff), дерево с тех пор
    # не менялось. Повтор обязан ОТПРАВИТЬ, а не сказать «публиковать нечего»:
    # прежняя редакция сверяла индекс с HEAD сборки и возвращала успех, хотя
    # коммит так и не уезжал (ревью кода 12.09.2026, И-4).
    # Условие создаётся ТАК, КАК ОНО БЫВАЕТ: падает сама отправка (нет прав на
    # удалённый), коммит и тег уже сделаны локально. Прежняя редакция пробы
    # сносила и пересоздавала удалённый ПОСЛЕ успешной публикации — тег при
    # этом существовал, номер рос, и проба зеленела, пока боевой путь стоял
    # намертво (ревью кода 12.09.2026, R-4).
    proba_dvor "$T/повтор"
    chmod -R a-w "$T/повтор/удалённый.git"
    OUT=$(proba_publ "$T/повтор"); RC=$?
    NET_TEGA=$(git -C "$T/повтор/удалённый.git" tag -l 'v*' | tr -d '[:space:]')
    if [ "$RC" != 0 ] && [ "$(kommitov "$T/повтор/удалённый.git")" = "0" ] && [ -z "$NET_TEGA" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: отправка не прошла — отказ, наружу не уехало ничего"
    else
        echo "  ПЛОХО упавшая отправка не дала отказа: код $RC, ${OUT:0:100}"; ok=0
    fi
    # Права вернулись: повтор обязан ДОЖАТЬ тот же релиз — тем же номером.
    chmod -R u+w "$T/повтор/удалённый.git"
    OUT=$(proba_publ "$T/повтор"); RC=$?
    TEGI_POVTOR=$(git -C "$T/повтор/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    VERS_POVTOR=$(tr -d '[:space:]' < "$T/повтор/сборка/VERSION" 2>/dev/null)
    if [ "$RC" = 0 ] && [ "$(kommitov "$T/повтор/удалённый.git")" -ge 1 ] \
       && grep -q "v$VERS_POVTOR" <<< "$TEGI_POVTOR"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: повтор после упавшей отправки дожал релиз v$VERS_POVTOR"
    else
        echo "  ПЛОХО повтор не отправил: код $RC, коммитов $(kommitov "$T/повтор/удалённый.git"), теги «$TEGI_POVTOR», версия «$VERS_POVTOR», ${OUT:0:90}"; ok=0
    fi

    # БОЛЬНОЙ: публиковать нечего — в пакете с прошлого релиза ни одного
    # изменения. Второй прогон обязан промолчать, а не выпустить призрачный
    # релиз с новым номером и строкой «Изменений: 0» (ревью кода, R-3).
    proba_dvor "$T/призрак"
    proba_publ "$T/призрак" >/dev/null 2>&1
    TEGI_BYLO=$(git -C "$T/призрак/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    BYLO=$(kommitov "$T/призрак/удалённый.git")
    OUT=$(proba_publ "$T/призрак"); RC=$?
    TEGI_STALO=$(git -C "$T/призрак/удалённый.git" tag -l 'v*' | tr '\n' ' ')
    if [ "$RC" = 0 ] && [ "$(kommitov "$T/призрак/удалённый.git")" = "$BYLO" ] \
       && [ "$TEGI_STALO" = "$TEGI_BYLO" ] \
       && grep -q 'публиковать нечего' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: изменений нет — второго релиза не выпущено (теги $TEGI_STALO)"
    else
        echo "  ПЛОХО призрачный релиз: код $RC, теги было «$TEGI_BYLO» стало «$TEGI_STALO», ${OUT:0:90}"; ok=0
    fi

    # БОЛЬНОЙ: в пакете есть что выпускать, а запись простым языком не
    # написана — сверху та же, что ушла прошлым релизом. Отказ замком 6в,
    # наружу второго коммита нет.
    proba_dvor "$T/беззаписи"
    proba_publ "$T/беззаписи" >/dev/null 2>&1
    BYLO=$(kommitov "$T/беззаписи/удалённый.git")
    printf 'ещё\n' > "$T/беззаписи/пакет/новое.txt"
    git -C "$T/беззаписи/пакет" add -A
    git -C "$T/беззаписи/пакет" -c user.name=t -c user.email=t@t commit -qm ещё
    OUT=$(proba_publ "$T/беззаписи"); RC=$?
    if [ "$RC" != 0 ] && [ "$BYLO" = 1 ] && grep -q 'уже выходила' <<< "$OUT" \
       && [ "$(kommitov "$T/беззаписи/удалённый.git")" = "$BYLO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: релиз без новой записи простым языком — отказ, наружу не уехало"
    else
        echo "  ПЛОХО релиз без записи не остановлен: код $RC, коммитов было $BYLO, ${OUT:0:120}"; ok=0
    fi

    # БОЛЬНОЙ: отправка выпуска оборвалась (22.12, v0.23.8): в сборке остались неотправленные
    # коммит, подписанный тег и секция CHANGELOG. Следующий ход с той же записью — не повтор:
    # «вышедшее» — опубликованное, запись не выходила, выпуск уезжает тем же номером одним
    # коммитом поверх опубликованного, и журнал называет и новое изменение пакета.
    proba_dvor "$T/оборвано"
    proba_publ "$T/оборвано" >/dev/null 2>&1
    printf 'ещё\n' > "$T/оборвано/пакет/новое.txt"
    proba_zapis "$T/оборвано" "Выпуск 0.1.1: второй"
    git -C "$T/оборвано/пакет" add -A
    git -C "$T/оборвано/пакет" -c user.name=t -c user.email=t@t commit -qm 'первое-до-обрыва'
    chmod -R a-w "$T/оборвано/удалённый.git"
    proba_publ "$T/оборвано" >/dev/null 2>&1
    chmod -R u+w "$T/оборвано/удалённый.git"
    SLED=$(git -C "$T/оборвано/сборка" rev-list --count master)
    printf 'ещё два\n' > "$T/оборвано/пакет/второе.txt"
    git -C "$T/оборвано/пакет" add -A
    git -C "$T/оборвано/пакет" -c user.name=t -c user.email=t@t commit -qm 'второе-после-обрыва'
    OUT=$(proba_publ "$T/оборвано"); RC=$?
    if [ "$RC" = 0 ] && [ "$SLED" = 2 ] && [ "$(kommitov "$T/оборвано/удалённый.git")" = 2 ] \
       && [ "$(git -C "$T/оборвано/удалённый.git" show master:VERSION 2>/dev/null)" = 0.1.1 ] \
       && [ "$(git -C "$T/оборвано/удалённый.git" rev-parse -q --verify 'v0.1.1^{commit}')" \
            = "$(git -C "$T/оборвано/удалённый.git" rev-parse master)" ] \
       && git -C "$T/оборвано/удалённый.git" show master:CHANGELOG.md | grep -q 'второе-после-обрыва'; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: след оборванной отправки снят — выпуск v0.1.1 уехал одним коммитом, тег на нём, журнал полный"
    else
        echo "  ПЛОХО оборванная отправка заперла выпуск: код $RC, след $SLED, коммитов $(kommitov "$T/оборвано/удалённый.git"), $(printf '%s' "$OUT" | grep -m2 'ОТКАЗ' | tr '\n' ' ')"; ok=0
    fi
    # Тот же обрыв, но HEAD сборки уже возвращён на опубликованное руками (22.12): остался лишь
    # местный тег v0.1.1, которого нет у удалённого. Он — след, а не выпуск: снимается, выпуск
    # уезжает. Опубликованный тег v0.1.0 остаётся на месте.
    proba_dvor "$T/тег"
    proba_publ "$T/тег" >/dev/null 2>&1
    V010=$(git -C "$T/тег/сборка" rev-parse v0.1.0)
    printf 'ещё\n' > "$T/тег/пакет/новое.txt"
    proba_zapis "$T/тег" "Выпуск 0.1.1: второй"
    git -C "$T/тег/пакет" add -A
    git -C "$T/тег/пакет" -c user.name=t -c user.email=t@t commit -qm 'первое-до-обрыва'
    chmod -R a-w "$T/тег/удалённый.git"
    proba_publ "$T/тег" >/dev/null 2>&1
    chmod -R u+w "$T/тег/удалённый.git"
    git -C "$T/тег/сборка" reset -q --soft jig/master
    MESTNYJ=$(git -C "$T/тег/сборка" tag -l v0.1.1)
    OUT=$(proba_publ "$T/тег"); RC=$?
    if [ "$RC" = 0 ] && [ "$MESTNYJ" = v0.1.1 ] \
       && [ "$(git -C "$T/тег/удалённый.git" rev-parse -q --verify 'v0.1.1^{commit}')" \
            = "$(git -C "$T/тег/удалённый.git" rev-parse master)" ] \
       && [ "$(git -C "$T/тег/сборка" rev-parse v0.1.0)" = "$V010" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: местный неотправленный тег при HEAD на опубликованном — снят, выпуск v0.1.1 уехал, v0.1.0 цел"
    else
        echo "  ПЛОХО местный неотправленный тег запер выпуск: код $RC, тег «$MESTNYJ», $(printf '%s' "$OUT" | grep -m2 'ОТКАЗ\|тег' | tr '\n' ' ')"; ok=0
    fi

    # ЗАМОК 6в В «--проверка»: заметки и номер выпуска судятся ДО кнопки — правка заметок
    # после «Да» сдвигает пакет и сжигает кнопку.
    # Стенд — копия двери со своим паспортом; судья согласия подставной и оставляет след.
    # Временное стенда — в своём TMPDIR: проба видит, убрано ли оно.
    proba_stend() { # $1=двор $2=тело deploy_guard.py, дальше — доводы двери → вывод и rc
        local d="$1" s="$1/стенд" telo="$2" f
        shift 2
        mkdir -p "$s/scripts" "$d/tmp"
        cp "$SCRIPTS_REAL/publish.sh" "$s/scripts/publish.sh"
        ln -s "$SCRIPTS_REAL/lib" "$s/scripts/lib"
        # Дверь подключает судью среза рядом с собой.
        ln -s "$SCRIPTS_REAL/judge-slice.sh" "$s/scripts/judge-slice.sh"
        for f in build-public.py version.py check-release-notes.py; do ln -s "$SCRIPTS_REAL/$f" "$s/scripts/$f"; done
        printf '%s\n' "$telo" > "$s/scripts/deploy_guard.py"
        { cat "$d/паспорт.conf"; printf 'STARTER_DIR="%s"\n' "$d/пакет"; } > "$s/install.conf"
        cp "$d/харнес.conf" "$s/harness.conf"
        TMPDIR="$d/tmp" HARNESS_DOOR_STAND_HOME="$s" bash "$s/scripts/publish.sh" "$@" 2>&1; echo "rc=$?"
    }
    read -r -d '' SUDYA_NET <<'PY' || true
import pathlib, sys
(pathlib.Path(__file__).resolve().parents[2] / "согласие-звали").touch()
print("согласия нет (подставной судья)")
sys.exit(1)
PY
    proba_proverki() { proba_stend "$1" "$SUDYA_NET" --проверка; }
    proba_dvor "$T/номер" "Выпуск 0.2.0: не тот номер"
    OUT=$(proba_proverki "$T/номер")
    # Чек-лист идёт первым шагом и спрашивает согласие без просьбы кнопки (судья стенда лишь
    # оставляет след) — след согласия здесь не судится, судится отказ до ворот с обоими номерами.
    if grep -q 'номер выпуска: v0.1.0' <<< "$OUT" && grep -q 'замок 6в — .*0\.2\.0.*v0\.1\.0' <<< "$OUT" \
       && ! grep -q 'rc=0' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: --проверка: запись называет не тот номер — красный 6в с обоими номерами, до кнопки"
    else echo "  ПЛОХО номер в заметках не сверен до кнопки: $(printf '%s' "$OUT" | tail -4 | tr '\n' ' ')"; ok=0; fi
    # Манифест прошлого выпуска в общем каталоге сборки — опора строки «меняются
    # личность/стандарты» в просьбе кнопки: ранний суд обязан его не тронуть.
    proba_manifest() { # $1=двор: кладёт манифест «прошлого выпуска» в каталог сборки с меткой
        mkdir -p "$1/сборка/harness/self"
        : > "$1/сборка/.публичная-сборка"
        printf 'прошлый выпуск  harness/self/core.json\n' > "$1/сборка/harness/self/MANIFEST.sha256"
        cp "$1/сборка/harness/self/MANIFEST.sha256" "$1/манифест-до"
    }
    sborka_ne_tronuta() { # $1=двор → 0, если в каталоге сборки только метка и манифест-до, временное убрано
        cmp -s "$1/сборка/harness/self/MANIFEST.sha256" "$1/манифест-до" \
            && [ "$(find "$1/сборка" -type f | wc -l)" = 2 ] && [ -z "$(ls -A "$1/tmp")" ]
    }
    proba_dvor "$T/проверка"
    proba_manifest "$T/проверка"
    OUT=$(proba_proverki "$T/проверка")
    if grep -q 'номер выпуска: v0.1.0' <<< "$OUT" \
       && grep -q 'замок 6в · заметки выпуска простым языком есть' <<< "$OUT" \
       && [ -e "$T/проверка/согласие-звали" ]; then
        echo "  ок    --проверка: заметки и номер судятся до кнопки, затем спрашивается согласие"
    else echo "  ПЛОХО --проверка не судит заметки до кнопки: $(printf '%s' "$OUT" | tail -4 | tr '\n' ' ')"; ok=0; fi
    if sborka_ne_tronuta "$T/проверка"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: ранний суд заметок собирает во временном — манифест прошлого выпуска цел, временное убрано"
    else echo "  ПЛОХО ранний суд тронул общий каталог сборки или не убрал временное: $(find "$T/проверка/сборка" "$T/проверка/tmp" -maxdepth 3 | head -5 | tr '\n' ' ')"; ok=0; fi

    # Ранняя сборка упала — отказ сразу, с причиной, до кнопки.
    proba_dvor "$T/несборка"
    printf 'исключить: [\n' > "$T/несборка/пакет/harness/config/public-build.yaml"
    git -C "$T/несборка/пакет" -c user.name=t -c user.email=t@t commit -qam "сломанный конфиг сборки"
    OUT=$(proba_proverki "$T/несборка")
    if grep -q 'замок 4 (сборка) — сборка не прошла' <<< "$OUT" && grep -q 'rc=1' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: ранняя сборка упала — отказ с причиной до кнопки"
    else echo "  ПЛОХО упавшая ранняя сборка не отказала: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi

    # БОЕВОЙ ХОД держит замок очереди, пока зовёт ворота: подставной судья согласия сам
    # пробует замок и оставляет потомка, переживающего публикацию. После выхода очередь
    # берёт замок сразу.
    read -r -d '' SUDYA_ZAMOK <<'PY' || true
import fcntl, pathlib, subprocess, sys
двор = pathlib.Path(__file__).resolve().parents[2]
(двор / "согласие-звали").touch()
сирота = subprocess.Popen(["sleep", "30"], start_new_session=True, close_fds=False,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
(двор / "сирота").write_text(str(сирота.pid))
with open(двор / "merge-queue.lock", "a") as замок:
    try:
        fcntl.flock(замок, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("замок очереди свободен (подставной судья)")
    except BlockingIOError:
        print("замок очереди держится (подставной судья)")
sys.exit(1)
PY
    proba_dvor "$T/боевой"
    proba_manifest "$T/боевой"
    OUT=$(proba_stend "$T/боевой" "$SUDYA_ZAMOK")
    AFTER_RUN=$(queue_takes_lock "$T/боевой" >/dev/null 2>&1; echo $?)
    kill "$(cat "$T/боевой/сирота" 2>/dev/null)" 2>/dev/null
    if grep -q 'замок очереди держится' <<< "$OUT" && [ "$AFTER_RUN" = 0 ]; then
        echo "  ок    боевой ход: ворота зовутся под замком очереди, после выхода замок свободен при живом потомке"
    else echo "  ПЛОХО боевой ход и замок очереди: take_lock после выхода $AFTER_RUN; $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    if sborka_ne_tronuta "$T/боевой"; then
        echo "  ок    боевой ход до кнопки не трогает общий каталог сборки"
    else echo "  ПЛОХО боевой ход тронул каталог сборки до кнопки"; ok=0; fi

    # Предел ожидания очереди не целый — отказ «не настроено», а не синтаксическая ошибка bash.
    proba_dvor "$T/предел"
    printf 'MERGE_QUEUE_WAIT_MIN="0.5"\n' >> "$T/предел/харнес.conf"
    OUT=$(proba_stend "$T/предел" "$SUDYA_NET")
    if grep -q 'MERGE_QUEUE_WAIT_MIN=«0.5».*целое число минут' <<< "$OUT" && grep -q 'rc=2' <<< "$OUT" \
       && ! grep -qi 'syntax\|синтакс' <<< "$OUT" && [ ! -e "$T/предел/согласие-звали" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: дробный предел ожидания очереди — понятный отказ, кнопку не просили"
    else echo "  ПЛОХО дробный предел очереди: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi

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

    # Согласие — на СРЕЗ пакета: пакет ушёл вперёд после кнопки, а публикуется срез, не HEAD.
    proba_dvor "$T/срез"
    proba_publ "$T/срез" > /dev/null 2>&1
    mkdir -p "$T/срез/пакет/harness/demons"
    printf 'срез\n' > "$T/срез/пакет/harness/demons/srez.sh"
    proba_zapis "$T/срез" "Выпуск 0.2.0: срез"
    git -C "$T/срез/пакет" add -A && git -C "$T/срез/пакет" -c user.name=t -c user.email=t@t commit -qm "срез"
    SREZ=$(git -C "$T/срез/пакет" rev-parse HEAD)
    PREDMET_SREZA=$(python3 -I - "$SCRIPTS_REAL/lib" "$T/срез/пакет" "$T/срез/сборка" "$SREZ" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import door_subjects
print(door_subjects.publish_subject(sys.argv[2], sys.argv[3], "jig", "master", sys.argv[4]))
PY
)
    printf 'после\n' > "$T/срез/пакет/posle-sreza.txt"
    git -C "$T/срез/пакет" add -A && git -C "$T/срез/пакет" -c user.name=t -c user.email=t@t commit -qm "после среза"
    OUT=$( ( PACKAGE_DIR="$T/срез/пакет"; CLEANUP_DIRS=(); LOG_DIR="$T/срез"
             TRAIN_STATE="проверка"; TRAIN_GATES="зелёные"; TRAIN_SLICE_PACKAGE="$SREZ"; train_record "$LOG_DIR" 0
             train_package_view "$SREZ" || exit 1
             PAKET_SHA="$SREZ" PREDMET_ZAMKA="$PREDMET_SREZA" proba_publ "$T/срез"; rc=$?
             rm -rf "$PACKAGE_VIEW"; exit "$rc" ) 2>&1 ); RC=$?
    OPUBL=$(git -C "$T/срез/удалённый.git" -c core.quotepath=false ls-tree -r --name-only master 2>/dev/null)
    SOOBSH=$(git -C "$T/срез/удалённый.git" log -1 --format=%s master 2>/dev/null)
    if [ "$RC" = 0 ] && [ -n "$PREDMET_SREZA" ] && grep -qx 'harness/demons/srez.sh' <<< "$OPUBL" \
       && ! grep -q 'posle-sreza.txt' <<< "$OPUBL" \
       && grep -q "$(git -C "$T/срез/пакет" rev-parse --short "$SREZ")" <<< "$SOOBSH"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — согласие на срез переживает сдвиг пакета, опубликован срез, а не HEAD"
    else echo "  ПЛОХО поезд: согласие на срез: код $RC, «$SOOBSH», $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi

    # Прошлый выпуск: без записи поезда — коммит проекта по времени тега; с записью — по записи.
    proba_proshlyj() { # $1=каталог журнала → «тег проект связь»
        ( PROJECT_DIR="$PD/проект"; PUBLIC_BUILD_DIR="$T/срез/сборка"; PUBLIC_REMOTE=jig; PUBLIC_BRANCH=master
          train_previous_release "$1" && echo "$TRAIN_PREV_TAG $TRAIN_PREV_PROJECT $TRAIN_PREV_LINK" )
    }
    TEG_SREZA=$(git -C "$T/срез/сборка" describe --tags --abbrev=0 jig/master 2>/dev/null)
    mkdir -p "$T/журнал-поезда"
    PO_VREMENI=$(proba_proshlyj "$T/журнал-поезда")
    ( TRAIN_STATE="выпущен"; RELEASE_TAG="$TEG_SREZA"; TRAIN_SLICE_PROJECT="$S1"; TRAIN_SLICE_PACKAGE="$SREZ"
      train_record "$T/журнал-поезда" 0 )
    PO_ZAPISI=$(proba_proshlyj "$T/журнал-поезда")
    if [ -n "$TEG_SREZA" ] && [ "$PO_VREMENI" = "$TEG_SREZA $S3 связь по времени" ] \
       && [ "$PO_ZAPISI" = "$TEG_SREZA $S1 запись" ]; then
        echo "  ок    поезд — прошлый выпуск: по записи release-train.jsonl, без неё — по времени тега с пометкой"
    else echo "  ПЛОХО поезд: прошлый выпуск: по времени «$PO_VREMENI», по записи «$PO_ZAPISI» (тег «$TEG_SREZA»)"; ok=0; fi

    # Замок очереди у поезда — только на срез: ворота судят срез, и слияния в это время идут.
    proba_posadka() { # $1=предел ожидания замка, с [$2=каталог журнала поезда] [$3=sha пакета из довода] [$4=проект] → вывод и rc
        ( PROJECT_DIR="$PD/проект"; PACKAGE_DIR="$T/срез/пакет"; PUBLIC_BUILD_DIR="$T/срез/сборка"
          PUBLIC_REMOTE=jig; PUBLIC_BRANCH=master; CLEANUP_DIRS=(); TRAIN_SLICE_PROJECT=""
          PROJECT_DIR="${4:-$PROJECT_DIR}"; HARNESS_RELEASE_MARK="$T/метка-выпуска"
          train_board "${2:-$T/журнал-поезда}" "${3:-}" "$1" 2>&1; echo "rc=$?"
          release_train_lock; rm -rf "${CLEANUP_DIRS[@]}" )
    }
    printf '%s\n' "$T/журнал-поезда/$MERGE_QUEUE_LOCK_NAME" > "$PD/очередь-путь"
    printf '%s\n' "$T/журнал-поезда/release-train.lock" > "$PD/поезд-путь"
    rm -f "$PD/звали"
    OUT=$(proba_posadka 5)
    rm -f "$PD/поезд-путь"
    if grep -qx 'очередь во время ворот: 0' "$PD/звали" 2>/dev/null && grep -q 'замок очереди слияния взят' <<< "$OUT" \
       && grep -q "срез: проект $S3" <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — замок очереди взят на срез и отпущен: во время ворот очередь берёт замок"
    else echo "  ПЛОХО поезд: замок очереди во время ворот: $(tr '\n' ' ' < "$PD/звали" 2>/dev/null) | $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    if grep -qx 'поезд во время ворот: 1' "$PD/звали" 2>/dev/null; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — замок поезда держится и во время ворот"
    else echo "  ПЛОХО поезд: замок поезда во время ворот не держится: $(tr '\n' ' ' < "$PD/звали" 2>/dev/null)"; ok=0; fi
    # Взаимная блокировка 30.11: слиятель держит замок и ждёт место пула, а метка выпуска мест
    # не даёт. Пока поезд ждёт замок, метки нет; взял — метка есть.
    rm -f "$PD/звали" "$T/метка-выпуска"
    # Держатель судит метку, когда поезд УЖЕ ждёт (знак «выпуск ждёт»), а не через секунды сна:
    # под нагрузкой поезд начинал ход раньше, чем фоновый flock брал замок. 600 с — страховка.
    rm -f "$T/держит"
    flock -x "$T/журнал-поезда/$MERGE_QUEUE_LOCK_NAME" bash -c 'touch "$1/держит"; n=0
        while [ ! -s "$1/журнал-поезда/merge-queue/выпуск-ждёт" ] && [ $n -lt 6000 ]; do sleep 0.1; n=$((n + 1)); done
        HARNESS_RELEASE_MARK="$1/метка-выпуска"
        . "$2/lib/release_mark.sh"; release_mark_owner > /dev/null && echo есть > "$1/метка-при-ожидании" || echo нет > "$1/метка-при-ожидании"' _ "$T" "$SCRIPTS_REAL" &
    HOLDER_PID=$!
    until [ -e "$T/держит" ] || ! kill -0 "$HOLDER_PID" 2>/dev/null; do sleep 0.1; done
    OUT=$(proba_posadka 600)
    wait "$HOLDER_PID"
    if [ "$(cat "$T/метка-при-ожидании" 2>/dev/null)" = нет ] && [ -s "$T/метка-выпуска" ] \
       && grep -q 'замок очереди слияния взят' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд ждёт замок очереди без метки выпуска — слиятель получает место, метка после замка"
    else echo "  ПЛОХО поезд: метка выпуска при ожидании замка «$(cat "$T/метка-при-ожидании" 2>/dev/null)», после — $([ -s "$T/метка-выпуска" ] && echo есть || echo нет)"; ok=0; fi
    rm -f "$PD/звали"
    hold_lock "$T/журнал-поезда/$MERGE_QUEUE_LOCK_NAME" "$T"
    OUT=$(proba_posadka 1)
    release_held "$T"
    if grep -q 'rc=1' <<< "$OUT" && grep -q 'очередь слияния занята' <<< "$OUT" \
       && ! grep -q 'срез: проект' <<< "$OUT" && ! grep -q '^ядро' "$PD/звали" 2>/dev/null; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — очередь сливает: срез не режется, пока пара проект/пакет движется"
    else echo "  ПЛОХО поезд: срез при занятой очереди: $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    rm -f "$PD/очередь-путь"

    # Второй ход поезда при идущем первом — отказ сразу: ни среза, ни замка очереди, ни ворот,
    # и дерево среза первого хода цело: подметание идёт только под замком поезда.
    mkdir -p "$T/журнал-замок"
    ZHIVOE="$PD/проект/.claude/worktrees/release-train-живое"
    git -C "$PD/проект" worktree add -q --detach "$ZHIVOE" HEAD > /dev/null 2>&1
    hold_lock "$T/журнал-замок/release-train.lock" "$T"
    rm -f "$PD/звали"
    OUT=$(proba_posadka 5 "$T/журнал-замок")
    release_held "$T"
    if grep -q 'rc=1' <<< "$OUT" && grep -q 'поезд уже идёт' <<< "$OUT" \
       && ! grep -q 'срез: проект' <<< "$OUT" && ! grep -q 'замок очереди слияния взят' <<< "$OUT" \
       && ! grep -q '^ядро' "$PD/звали" 2>/dev/null && [ -e "$ZHIVOE/.git" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — второй ход при идущем первом: отказ «поезд уже идёт» до среза, дерево первого хода цело"
    else echo "  ПЛОХО поезд: второй ход при занятом замке поезда (дерево первого хода: $([ -e "$ZHIVOE/.git" ] && echo цело || echo СНЯТО)): $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
    git -C "$PD/проект" worktree remove --force "$ZHIVOE" > /dev/null 2>&1

    # Ход, убитый KILL, оставляет дерево среза — и зарегистрированным, и с регистрацией без
    # каталога: следующий ход под замком поезда снимает оба. Чужое рядом цело: дерево помощника
    # с незакоммиченной работой и обычный каталог под именем release-train-* с файлом (И-1).
    OSTAVLENO="$PD/проект/.claude/worktrees/release-train-ostavleno"
    USHLO="$PD/проект/.claude/worktrees/release-train-ushlo"
    CHUZHOE="$PD/проект/.claude/worktrees/agent-чужое"
    NE_DEREVO="$PD/проект/.claude/worktrees/release-train-не-дерево"
    git -C "$PD/проект" worktree add -q --detach "$OSTAVLENO" HEAD > /dev/null 2>&1
    git -C "$PD/проект" worktree add -q --detach "$USHLO" HEAD > /dev/null 2>&1
    git -C "$PD/проект" worktree add -q --detach "$CHUZHOE" HEAD > /dev/null 2>&1
    printf 'работа помощника\n' > "$CHUZHOE/незакоммиченное.txt"
    mkdir -p "$NE_DEREVO" && printf 'данные\n' > "$NE_DEREVO/файл.txt"
    rm -rf "$USHLO"
    DO_HODA=$(git -C "$PD/проект" worktree list --porcelain | grep -c '^worktree ')
    mkdir -p "$T/журнал-сироты"
    OUT=$(proba_posadka 5 "$T/журнал-сироты")
    DEREVYA=$(git -C "$PD/проект" worktree list --porcelain | grep -c '^worktree ')
    if [ "$DO_HODA" = 4 ] && [ ! -e "$OSTAVLENO" ] && [ "$DEREVYA" = 2 ] \
       && [ "$(ls -A "$PD/проект/.claude/worktrees" | sort | tr '\n' ' ')" = "agent-чужое release-train-не-дерево " ] \
       && [ -f "$CHUZHOE/незакоммиченное.txt" ] && [ -f "$NE_DEREVO/файл.txt" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — дерево среза, оставленное убитым ходом, снято следующим ходом; чужое дерево и каталог с файлом целы"
    else echo "  ПЛОХО поезд: подметание деревьев (до хода $DO_HODA, после $DEREVYA): $(ls -A "$PD/проект/.claude/worktrees" | tr '\n' ' ') | $(printf '%s' "$OUT" | tail -2 | tr '\n' ' ')"; ok=0; fi
    git -C "$PD/проект" worktree remove --force "$CHUZHOE" > /dev/null 2>&1
    rm -rf "$NE_DEREVO"

    # Журнал поезда не охраняется: его значения — только коммиты проекта, иначе отказ до git и до bash -c.
    VNEDRENO="$T/внедрено"
    HEAD_PAKETA=$(git -C "$T/срез/пакет" rev-parse HEAD)
    proba_podlog() { # $1=каталог журнала $2=json строки журнала $3=sha пакета из довода → вывод посадки
        mkdir -p "$1" && printf '{"v": 1, "event": "train.step", "data": %s}\n' "$2" > "$1/release-train.jsonl"
        rm -f "$PD/звали"
        proba_posadka 5 "$1" "$3"
    }
    for PODLOG in "{\"срез_пакета\": \"$HEAD_PAKETA\", \"срез_проекта\": \"--output=$VNEDRENO\"}|$HEAD_PAKETA|срез проекта «--output=…»" \
                  "{\"состояние\": \"выпущен\", \"тег\": \"$TEG_SREZA\", \"срез_проекта\": \"x;touch $VNEDRENO;\"}||прошлый выпуск «x;touch …;»" \
                  "{\"состояние\": \"выпущен\", \"тег\": \"$TEG_SREZA\", \"срез_проекта\": \"$(printf '0%.0s' {1..40})\"}||прошлый выпуск — 40 нулей, не коммит" \
                  "{\"состояние\": \"выпущен\", \"тег\": \"$TEG_SREZA\", \"срез_проекта\": \"HEAD\"}||прошлый выпуск — имя ссылки, а не sha"; do
        IFS='|' read -r STROKA DOVOD CHTO <<< "$PODLOG"
        OUT=$(proba_podlog "$T/журнал-подлог-$RANDOM" "$STROKA" "$DOVOD")
        if grep -q 'rc=1' <<< "$OUT" && grep -q 'не коммит проекта' <<< "$OUT" \
           && [ ! -e "$VNEDRENO" ] && ! grep -q '^ядро' "$PD/звали" 2>/dev/null; then
            echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — подлог журнала ($CHTO): отказ, команда не исполнена"
        else echo "  ПЛОХО поезд: подлог журнала ($CHTO): $([ -e "$VNEDRENO" ] && echo 'ВНЕДРЕНО') $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi
        rm -f "$VNEDRENO"
    done

    # Вердикт ворот виден двери в ТОМ ЖЕ ходе: пакет ушёл за время ворот, а кнопка просится на срез.
    mkdir -p "$T/журнал-в2"
    # Прошлый выпуск — до починки old-red.sh: диапазон задевает только её, и ворота зелёные.
    printf '{"v": 1, "event": "train.step", "data": {"состояние": "выпущен", "тег": "%s", "срез_проекта": "%s"}}\n' "$TEG_SREZA" \
        "$(git -C "$PK/проект" rev-parse HEAD~1)" > "$T/журнал-в2/release-train.jsonl"
    git -C "$T/срез/пакет" -c user.name=t -c user.email=t@t commit --allow-empty -qm "срез хода"
    SREZ_HODA=$(git -C "$T/срез/пакет" rev-parse HEAD)
    printf 'git -C "%s" -c user.name=q -c user.email=q@q commit --allow-empty -qm "слияние во время ворот"\n' "$T/срез/пакет" > "$PK/во-время-ядра"
    OUT=$(proba_posadka 5 "$T/журнал-в2" "" "$PK/проект")
    rm -f "$PK/во-время-ядра"
    PREDMET_HODA=$(python3 -I - "$SCRIPTS_REAL/lib" "$T/срез/пакет" "$T/срез/сборка" "$SREZ_HODA" "$T/журнал-в2/release-train.jsonl" 2>&1 <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import door_subjects
print(door_subjects.publish_subject(sys.argv[2], sys.argv[3], "jig", "master", sys.argv[4], sys.argv[5]))
PY
)
    if grep -q 'rc=0' <<< "$OUT" && [ "${PREDMET_HODA%% *}" = "$SREZ_HODA" ] \
       && [ "$(git -C "$T/срез/пакет" rev-parse HEAD)" != "$SREZ_HODA" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд — пакет ушёл за время ворот: кнопка в том же ходе просится на срез"
    else echo "  ПЛОХО поезд: дверь не видит зелёных ворот хода: «${PREDMET_HODA:0:160}» $(printf '%s' "$OUT" | tail -3 | tr '\n' ' ')"; ok=0; fi

    # Каждый ход поезда оставляет строку в release-train.jsonl — и оборванный отказом.
    mkdir -p "$T/журнал-хода"
    ( CLEANUP_DIRS=(); TRAIN=1; LOG_DIR="$T/журнал-хода"; TRAIN_STATE="красное ядро"
      TRAIN_SLICE_PROJECT="$S2"; TRAIN_SLICE_PACKAGE="$SREZ"; TRAIN_PREV_TAG="v0.1.0"; TRAIN_PREV_PROJECT="$S0"
      TRAIN_GATES="красный выбор"; TRAIN_RED=1; TRAIN_RED_NAMES="новая красная"; TRAIN_QUARANTINED=1; TRAIN_QUARANTINED_NAMES="старая красная"
      TRAIN_LIVE_QUARANTINED_NAMES="живая красная"
      trap cleanup_on_exit EXIT; exit 1 ) > /dev/null 2>&1
    python3 -I - "$T/журнал-хода/release-train.jsonl" "$S2" "$SREZ" "$S0" <<'PY'
import json, sys
try:
    строка = json.loads(open(sys.argv[1], encoding="utf-8").read().splitlines()[-1])
    з = строка["data"]
except (OSError, ValueError, IndexError, KeyError, TypeError):
    sys.exit(1)
# Строка — событие events.emit: поля хода в data, время и исход в корне.
годна = (строка.get("event") == "train.step" and строка.get("outcome") == "refused" and bool(строка.get("ts"))
         and з.get("состояние") == "красное ядро" and з.get("код") == 1 and з.get("срез_проекта") == sys.argv[2]
         and з.get("срез_пакета") == sys.argv[3] and з.get("прошлый_тег") == "v0.1.0"
         and з.get("прошлый_sha_проекта") == sys.argv[4] and "секунды" in з
         and з.get("ворота") == "красный выбор" and з.get("красных") == 1
         and з.get("красные") == "новая красная" and з.get("в_карантине") == 1
         and з.get("в_карантине_имена") == "старая красная, живая красная")
sys.exit(0 if годна else 1)
PY
    if [ $? = 0 ]; then
        echo "  ок    поезд — ход, оборванный отказом, записан в release-train.jsonl: состояние, код, срезы, прошлый выпуск"
    else echo "  ПЛОХО поезд: строки хода нет или она неполна: $(tail -1 "$T/журнал-хода/release-train.jsonl" 2>/dev/null | cut -c1-200)"; ok=0; fi

    # ── Поезд целиком: `--проверка --поезд` на стенде до замка 3 (ревью ф.2 К-2, И-6, И-7; F4) ──
    # Двор: пакет выпущен v0.1.0 и ушёл вперёд записью 0.2.0; проект — двор ворот поезда, прошлый
    # выпуск — его HEAD, после него один коммит с трейлером непроверенной задачи (только документ:
    # выбор пуст, ядро зелёное). Судья замка 2 — НАСТОЯЩИЙ deploy_guard.py (DEPLOY_GUARD_UNDER_TEST —
    # дверь мутаций) с носителем двора: журнал входящих, согласие поезда и журнал поезда — в LOG_DIR
    # двора, расписание — ручки харнес-конфига двора; кнопку стенд не просит.
    read -r -d '' SUDYA_POEZDA <<'PY' || true
import datetime, importlib.util, json, os, pathlib, sys
стенд = pathlib.Path(__file__).resolve().parents[1]
настоящие = (стенд / "scripts" / "lib").resolve().parent
sys.path.insert(0, str(настоящие / "lib"))
import owner_word
from bot_api_stub import BotApi, bot_api_field, write_token
паспорт = owner_word.конф.из_файла(str(стенд / "install.conf"))
ручки = owner_word.конф.из_файла(str(стенд / "harness.conf"))
двор = pathlib.Path(паспорт["LOG_DIR"])
# Слово владельца годно, если его подтвердил Telegram (F8). Telegram стенда — подставной Bot API в
# процессе судьи; в нём каждое входящее двора: подложных строк этот самотест не судит.
telegram = BotApi()
for строка in (двор / "inbox.jsonl").read_text(encoding="utf-8").splitlines():
    if строка.strip():
        вход = json.loads(строка)
        telegram.put(паспорт["TG_CHAT_ID"], вход["message_id"], вход["text"],
                     datetime.datetime.fromisoformat(вход["ts"]).timestamp())
паспорт = {**паспорт, "TG_TOKEN_FILE": str(write_token(двор)), "TG_VERIFY_CHAT_ID": "-1007770001"}
owner_word.носитель = lambda: owner_word.Носитель(папка=двор, uid=None, паспорт=паспорт, граница=двор,
                                                  окно_мин=60, срок_кнопки_мин=15, ручки=ручки,
                                                  **bot_api_field(owner_word.Носитель, telegram.url))
owner_word.попросить_кнопку = lambda *a, **k: (1, "кнопку стенд не просит")
спец = importlib.util.spec_from_file_location(
    "deploy_guard", os.environ.get("DEPLOY_GUARD_UNDER_TEST") or str(настоящие / "deploy_guard.py"))
g = importlib.util.module_from_spec(спец)
спец.loader.exec_module(g)
sys.exit(g.main())
PY
    # Основание замка 2 ворота называют строкой «основание: согласие поезда» (F10): подставной
    # судья открывает замок именно согласием поезда.
    read -r -d '' SUDYA_DA <<'PY' || true
print("согласие есть (подставной судья)")
print("основание: согласие поезда")
PY
    proba_poezd_celikom() { # $1=двор [$2=ещё строка журнала входящих] → двор поезда целиком: пакет, сборка, удалённый, проект, журнал, расписание
        local d="$1" prev teg
        proba_dvor "$d"
        proba_publ "$d" > /dev/null 2>&1
        mkdir -p "$d/пакет/harness/demons"
        printf 'поезд\n' > "$d/пакет/harness/demons/poezd.sh"
        proba_zapis "$d" "Выпуск 0.2.0: поезд"
        git -C "$d/пакет" add -A && git -C "$d/пакет" -c user.name=t -c user.email=t@t commit -qm "поезд"
        proba_poezd_dvor "$d"
        prev=$(git -C "$d/проект" rev-parse HEAD)
        # Чек-лист выпуска идёт первым шагом хода: карта с карточкой (иначе 6б «нет ни одной
        # карточки»), задача трейлера в ней — test, и замок 3 судит её как непроверенную.
        printf 'version: 1\nmilestones:\n  - id: ms.поезд\nlines:\n  - id: ln.поезд\n    tasks:\n      - id: hr.поезд-непроверенная\n        status: test\n        title: непроверенная\n' \
            > "$d/проект/dev-map.yaml"
        printf 'ещё\n' >> "$d/проект/docs/readme.md"
        git -C "$d/проект" add -A
        printf 'документ поезда\n\nDev-Map: hr.поезд-непроверенная\n' \
            | GIT_COMMITTER_DATE="$(date -d '+1 min' -Is)" git -C "$d/проект" -c user.name=t -c user.email=t@t commit -q -F -
        teg=$(git -C "$d/сборка" describe --tags --abbrev=0 jig/master 2>/dev/null)
        printf '{"v": 1, "ts": "%s", "src": "scripts/publish.sh", "event": "train.step", "outcome": "ok", "data": {"состояние": "выпущен", "тег": "%s", "срез_проекта": "%s"}}\n' \
            "$(date -d '-2 day' -Is)" "$teg" "$prev" > "$d/release-train.jsonl"
        printf 'PROJECT_DIR="%s"\nAGENT_USER="подставной"\nLOG_DIR="%s"\nPROJECT_NAME="Подставной"\nTG_CHAT_ID="100000001"\nPRODUCT_DIR="tovar"\n' \
            "$d/проект" "$d" > "$d/паспорт.conf"
        # Окно расписания — AT две минуты назад (сразу за полночью — 00:00): годно при любом окне от 2 минут.
        local at; at=$(date -d '-2 min' +%H:%M); [ "$(date -d '-2 min' +%F)" = "$(date +%F)" ] || at="00:00"
        printf 'RELEASE_TRAIN_AT="%s"\nRELEASE_TRAIN_NOTICE_MIN="60"\nTYPICAL_COPY_CHECK="%s"\nPUBLIC_PASPORT="%s"\n' \
            "$at" "$d/typical-stub.py" "$d/паспорт.conf" >> "$d/харнес.conf"
        # Слово владельца: согласие на поезд сутки назад, в журнале входящих с message_id.
        printf '{"ts": "%s", "message_id": "5001", "text": "согласен на поезд выпусков"}\n%s\n' \
            "$(date -d '-1 day' -Is)" "${2:-}" > "$d/inbox.jsonl"
        proba_soglasie_poezda "$d" 5001 "согласен на поезд выпусков"
        # Судьи чек-листа рядом с дверью стенда — тем же набором, что у test_publish_check_list.py.
        mkdir -p "$d/стенд/scripts"
        local f
        for f in vitrina_status.py check-public-clean.py gates-quarantine.py service-only-diff.py; do
            ln -s "$SCRIPTS_REAL/$f" "$d/стенд/scripts/$f"
        done
        cp "$SCRIPTS_REAL/check-secrets.sh" "$d/стенд/scripts/check-secrets.sh"
    }
    proba_soglasie_poezda() { # $1=двор $2=id входящего $3=цитата
        printf '{"v": 1, "источник": "inbox", "id_входящего": "%s", "цитата": "%s"}\n' "$2" "$3" \
            > "$1/release-train-consent.json"
    }
    proba_poezd_hod() { # $1=двор $2=тело судьи → вывод `--проверка --поезд` и rc
        proba_stend "$1" "$2" --проверка --поезд
    }
    ZAMOK2_EST='замок 2 · согласие владельца на публикацию есть'
    # И-6, К-2: замок 2 поезда судит настоящий deploy_guard. Согласия допуск не судит (слово
    # владельца 03.12/04.12): годная, чужая и негодная запись открывают; «Стоп» и «останови поезд» — отказ.
    for SLUCHAJ in годное снятое чужой-id не-согласие стоп; do
        PC="$T/поезд-целиком-$SLUCHAJ"
        VHOD=""
        case "$SLUCHAJ" in
            не-согласие) VHOD=$(printf '{"ts": "%s", "message_id": "5003", "text": "привет, как дела с картой?"}' "$(date -d '-5 min' -Is)") ;;
            стоп) VHOD=$(printf '{"ts": "%s", "message_id": "5004", "text": "Стоп"}' "$(date -d '-1 min' -Is)") ;;
            снятое) VHOD=$(printf '{"ts": "%s", "message_id": "5005", "text": "останови поезд"}' "$(date -d '-10 min' -Is)") ;;
        esac
        proba_poezd_celikom "$PC" "$VHOD"
        case "$SLUCHAJ" in
            чужой-id) proba_soglasie_poezda "$PC" 9999 "согласен на поезд выпусков" ;;
            не-согласие) proba_soglasie_poezda "$PC" 5003 "п" ;;
        esac
        OUT=$(proba_poezd_hod "$PC" "$SUDYA_POEZDA")
        if [ "$SLUCHAJ" != снятое ] && [ "$SLUCHAJ" != стоп ]; then
            if grep -qF "$ZAMOK2_EST" <<< "$OUT"; then
                echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд целиком — запись «$SLUCHAJ», «Стопа» нет: замок 2 открыт без кнопки"
            else echo "  ПЛОХО поезд целиком: запись «$SLUCHAJ» без «Стопа» не открыла замок 2: $(printf '%s' "$OUT" | grep -E 'ОТКАЗ|замок|согласи' | tail -4 | tr '\n' ' ')"; ok=0; fi
        elif ! grep -qF "$ZAMOK2_EST" <<< "$OUT" && grep -q '^ОТКАЗ:' <<< "$OUT" \
             && grep -q 'ворота не начаты' <<< "$OUT" && grep -q 'согласия поезда' <<< "$OUT" \
             && ! grep -q 'замок 1 · ворота поезда' <<< "$OUT"; then
            echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд целиком — согласие «$SLUCHAJ»: чек-лист отказал по замку 3 до ворот"
        else echo "  ПЛОХО поезд целиком: согласие «$SLUCHAJ» не остановило поезд до ворот: $(printf '%s' "$OUT" | grep -E 'ОТКАЗ|замок|согласи' | tail -4 | tr '\n' ' ')"; ok=0; fi
    done
    # И-7: замок 3 поезда оглашает непроверенное и не говорит «все проверены»; итог — строка поезда с числом.
    PC="$T/поезд-целиком-замок3"
    proba_poezd_celikom "$PC"
    OUT=$(proba_poezd_hod "$PC" "$SUDYA_DA")
    ITOG3=$(printf '%s\n' "$OUT" | grep '^замок 3 ·' | tail -1)
    if grep -q 'hr.поезд-непроверенная' <<< "$OUT" \
       && ! grep -q 'все задачи диапазона проверены владельцем' <<< "$OUT" \
       && grep -q 'поезд' <<< "$ITOG3" && grep -qw '1' <<< "$ITOG3"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд целиком — замок 3 огласил непроверенное, «все проверены» не сказано, итог поезда с числом 1"
    else echo "  ПЛОХО поезд целиком: замок 3 (итог «$ITOG3»): $(printf '%s' "$OUT" | grep -E 'замок 3|•|ОТКАЗ' | tail -5 | tr '\n' ' ')"; ok=0; fi
    # F10: оглашение непроверенного держит ОСНОВАНИЕ замка 2, а не флаг --поезд. Допуск поезда
    # не дан (выключатель RELEASE_TRAIN_AT пуст — согласия допуск не судит), замок 2 открыт ручкой
    # (уровень «полный») — замок 3 отказывает до ворот, в чек-листе, и публичная ветка стоит.
    # Боевой ход, не проверка: улика — вершина удалённого.
    PC="$T/поезд-без-согласия"
    proba_poezd_celikom "$PC"
    printf 'AUTOMATION_LEVEL="full"\nRELEASE_TRAIN_AT=""\n' >> "$PC/харнес.conf"
    BYLO=$(git -C "$PC/удалённый.git" rev-parse --verify -q refs/heads/master)
    OUT=$(proba_stend "$PC" "$SUDYA_POEZDA" --поезд)
    STALO=$(git -C "$PC/удалённый.git" rev-parse --verify -q refs/heads/master)
    if grep -q '^ОТКАЗ:.*ворота не начаты' <<< "$OUT" \
       && grep -q 'без согласия поезда' <<< "$OUT" \
       && grep -q 'hr.поезд-непроверенная' <<< "$OUT" \
       && ! grep -q 'замок 3 · поезд: уезжает' <<< "$OUT" \
       && grep -qx 'rc=1' <<< "$OUT" && [ -n "$BYLO" ] && [ "$BYLO" = "$STALO" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: поезд без согласия поезда, замок 2 открыт ручкой — замок 3 отказал, публичная ветка стоит"
    else echo "  ПЛОХО поезд без согласия поезда: непроверенное не остановлено (удалённый ${BYLO:0:8} → ${STALO:0:8}): $(printf '%s' "$OUT" | grep -E 'замок [23]|•|ОТКАЗ|rc=' | tail -6 | tr '\n' ' ')"; ok=0; fi
    # F10, контроль: годное согласие поезда у настоящего судьи — замок 3 оглашает непроверенное.
    PC="$T/поезд-согласие-замок3"
    proba_poezd_celikom "$PC"
    OUT=$(proba_poezd_hod "$PC" "$SUDYA_POEZDA")
    if grep -qF "$ZAMOK2_EST" <<< "$OUT" \
       && grep -q '^замок 3 · поезд: непроверенных 1' <<< "$OUT" \
       && ! grep -q '^ОТКАЗ' <<< "$OUT" && grep -qx 'rc=0' <<< "$OUT"; then
        echo "  ок    поезд целиком: годное согласие поезда у настоящего судьи — замок 3 оглашает непроверенное"
    else echo "  ПЛОХО поезд с годным согласием: замок 3 не огласил: $(printf '%s' "$OUT" | grep -E 'замок [23]|•|ОТКАЗ|rc=' | tail -6 | tr '\n' ' ')"; ok=0; fi
    rm -rf "$T"

    # Под pipefail текст из printf трубой в grep -q — ложно красная проверка: grep
    # выходит на первом совпадении, printf ловит SIGPIPE, труба — 141 (8 из 3000
    # в воротах поезда без вины кода). Текст — через <<<.
    TRUBA=$(sed -n '/^if \[ "${1:-}" = "--selftest" \]/,/^    PUTEJ=/p' "$0" | grep -nE 'printf [^|]*[|] *grep -[a-zA-Z]*q' || true)
    if [ -z "$TRUBA" ]; then
        echo "  ок    проверки самотеста кормят grep -q через <<<, не трубой — нет ложных 141 под pipefail"
    else echo "  ПЛОХО проверки самотеста кормят grep -q трубой (SIGPIPE → 141): $(head -3 <<< "$TRUBA" | tr '\n' ' ')"; ok=0; fi

    PUTEJ=$(grep -c '^\s*echo "  ок    ' "$0" || true)
    [ "$ok" = 1 ] && { echo "САМОТЕСТ ПРОЙДЕН: $PUTEJ путей, первым — больной случай"; exit 0; }
    echo "САМОТЕСТ ПРОВАЛЕН"; exit 1
fi

# Код 2 = «не настроено», код 1 = «замок отказал». Разные вещи: первое чинит
# установка, второе — владелец. «${X:?}» даёт 1 на оба случая, поэтому явно.
if [ -z "${PUBLIC_BRANCH:-}" ] || [ -z "${PUBLIC_REMOTE:-}" ]    || [ -z "${PUBLIC_BUILD_DIR:-}" ] || [ -z "${PUBLIC_COMMIT_EMAIL:-}" ]; then
    echo "не настроено: в harness.conf пусты PUBLIC_REMOTE, PUBLIC_BRANCH, PUBLIC_BUILD_DIR и/или PUBLIC_COMMIT_EMAIL" >&2
    exit 2
fi

# Перепись истории — отдельный режим ДО обычной цепочки замков: ворота
# обычного пути в него не входят, у двери свои проверки.
if [ "${1:-}" = "--переписать-историю" ]; then
    [ "$#" = 4 ] && [ "${3:-}" = "--бэкап" ] || { say "ОТКАЗ: нужно --переписать-историю <каталог-копии> --бэкап <файл.bundle>"; exit 1; }
    perepisat_istoriyu "${2:-}" "${4:-}" || exit 1
    exit 0
fi

CHECK_ONLY=0
FIRST=0
[ "${1:-}" = "--проверка" ] && CHECK_ONLY=1
TRAIN_ARG=""
if [ "${1:-}" = "--поезд" ]; then
    TRAIN=1; TRAIN_ARG="${2:-}"
elif [ "$CHECK_ONLY" = 1 ] && [ "${2:-}" = "--поезд" ]; then
    TRAIN=1; TRAIN_ARG="${3:-}"
fi
# Запись «Что нового» поезда едет файлом в выпуске, а не в пакете: --заметки-поезда <путь>.
TRAIN_NOTES_FILE=""
if [ "$TRAIN" = 1 ]; then
    for ((i = 1; i < $#; i++)); do
        [ "${!i}" = "--заметки-поезда" ] && { j=$((i + 1)); TRAIN_NOTES_FILE="${!j}"; }
    done
    [ "$TRAIN_ARG" = "--заметки-поезда" ] && TRAIN_ARG=""
    if [ -n "$TRAIN_NOTES_FILE" ]; then
        TRAIN_NOTES_FILE=$(readlink -f -- "$TRAIN_NOTES_FILE")
        [ -f "$TRAIN_NOTES_FILE" ] || { say "ОТКАЗ: файл заметок поезда не найден: $TRAIN_NOTES_FILE"; exit 1; }
    fi
fi
# Первая публикация — особый случай, и решает его владелец, а не скрипт.
# Постоянный прогон: 6г на сборке из пакета на sha, ничего не публикуя; код — код судьи.
if [ "${1:-}" = "--типовая-копия" ]; then
    typical_for_master "${2:?нужен sha пакета}"; exit $?
fi
# Публичной ветки ещё нет: отсекать нечего, и замок 3 судить не по чему.
# 11.09.2026 владелец сказал: «1 публикуй как есть, проверю — обновим если
# что-то не так». Флаг работает ТОЛЬКО при отсутствующей публичной ветке и
# называет число непроверенных задач вслух — молчаливого «опубликовано» тут
# быть не должно.
[ "${1:-}" = "--первая" ] && FIRST=1
# Прямое слово владельца перевешивает замок 3: публичная ветка — ЕГО витрина,
# и он вправе выложить непроверенное, зная состав. Честность держится не
# отказом, а оглаской: список непроверенных задач уходит ему в канал этим же
# скриптом. Молчаливой публикации непроверенного не бывает (И-4).
PO_SLOVU=0
[ "${1:-}" = "--по-слову" ] && PO_SLOVU=1

say "=== публикация: сборка → $PUBLIC_REMOTE/$PUBLIC_BRANCH ==="

# Чек-лист — первым шагом поезда и проверки, до замка очереди, среза и ворот: находки,
# видные за минуты, не должны стоить круга ворот. Голый --чек-лист — только он и выход.
if [ "${1:-}" = "--чек-лист" ]; then
    release_checklist список; exit $?
fi
# Поезд со срезом в доводе: чек-лист и фоновый 6г судят сборку из СРЕЗА — ту, что повезёт бой.
# Сборка из HEAD пакета давала другой ключ кэша вердикта 6г, и бой строил стенд второй раз
# (16.12: чек-лист собрал 94618828, срез 19dbb60f — «6г-бой» 2987 с вместо секунд).
if [ "$TRAIN" = 1 ] && [ -n "$TRAIN_ARG" ]; then
    PAKET_SHA=$(git -C "$PACKAGE_DIR" rev-parse --verify -q "$TRAIN_ARG^{commit}") \
        || { say "ОТКАЗ: среза пакета «$TRAIN_ARG» нет в истории пакета"; exit 1; }
    train_package_view "$PAKET_SHA" || exit 1
fi
if [ "$CHECK_ONLY" = 1 ] || [ "$TRAIN" = 1 ]; then
    if [ "$CHECK_ONLY" = 1 ] && [ "$TRAIN" = 0 ]; then CHECKLIST_MODE=проверка; else CHECKLIST_MODE=поезд; fi
    release_checklist "$CHECKLIST_MODE" || {
        say "ОТКАЗ: чек-лист выпуска: находок ${#CHECKLIST_FINDINGS[@]} — ворота не начаты"
        TRAIN_STATE="чек-лист"
        # Причина отказа — в train.step, а не только в текстовом логе: метка замка каждой находки.
        # метка находки — в «красные» (имена), метка с сутью (первая строка) — в «находки»
        TRAIN_RED_NAMES=$(for f in "${CHECKLIST_FINDINGS[@]}"; do echo "${f%% — *}"; done | sort -u | paste -sd, - | sed 's/,/, /g')
        TRAIN_FINDINGS=$(for f in "${CHECKLIST_FINDINGS[@]}"; do l="${f%%$'\n'*}"; l="${l/ — /: }"; printf '%s\n' "${l:0:$CHECKLIST_FINDING_MAX}"; done)
        exit 1
    }
fi

# Замок очереди закрывает окно «кнопка нажата → ворота → push»: слияние в нём сдвинуло
# бы пакет и сожгло нажатую кнопку. Окно «кнопка прислана → нажата» он не закрывает —
# слияния до нажатия меняют предмет согласия; его закрывает предмет-срез поезда, и поезд
# берёт замок только на срез (train_board) — и в проверке: её зелёный срез годен для кнопки.
# Проверка без поезда ничего не отправляет и слияний не держит. Предел ожидания — тот же, что у очереди.
if [ "$CHECK_ONLY" = 0 ] || [ "$TRAIN" = 1 ]; then
    [[ "${MERGE_QUEUE_WAIT_MIN:-30}" =~ ^[0-9]+$ ]] || {
        say "не настроено: MERGE_QUEUE_WAIT_MIN=«$MERGE_QUEUE_WAIT_MIN» в harness.conf — нужно целое число минут"
        exit 2; }
fi
if [ "$CHECK_ONLY" = 0 ] && [ "$TRAIN" = 0 ]; then
    take_merge_queue_lock "${LOG_DIR:?пуст LOG_DIR — не прочитан паспорт установки}" \
        "$(( ${MERGE_QUEUE_WAIT_MIN:-30} * 60 ))" || exit 1
fi
# Метка выпуска — до ворот (у поезда они в train_board): пул тяжёлых прогонов держит
# потомкам выпуска их долю мест, и ворота не стоят в очереди за помощниками.
[ "$TRAIN" = 1 ] || take_release_mark
# Поезд: срез, прошлый выпуск и ворота по разнице — первыми. Кнопка просится после зелёных
# ворот и на срез, а не на HEAD, поэтому слияния после среза её не сжигают.
# Почему у поезда ворота идут ДО замка 6в (у обычного хода — после): ворота поезда судят срез
# минуты, а не часы, и их вердикт нужен при любом исходе заметок. Отказ 6в («нет записи»,
# «не тот номер») чинится правкой пакета и новым срезом; стой ворота за ним, вердикт среза
# прятался бы за отказом заметок, и о красном коде узнавали бы лишь после правки заметок.
if [ "$TRAIN" = 1 ]; then
    [ -z "$TYPICAL_BG_PID" ] || say "ворота поезда · старт $(date -Is)"
    train_board "${LOG_DIR:?пуст LOG_DIR — не прочитан паспорт установки}" "$TRAIN_ARG" \
        "$(( ${MERGE_QUEUE_WAIT_MIN:-30} * 60 ))"; TRAIN_RC=$?
    [ -z "$TYPICAL_BG_PID" ] || say "ворота поезда · конец $(date -Is)"
    typical_background_join || { TRAIN_STATE="чек-лист"; TRAIN_RC=1; }
    [ "$TRAIN_RC" = 0 ] || exit 1
fi
# Заметки и номер выпуска — до кнопки и до ворот: правка заметок после «Да» сдвигает
# пакет и сжигает кнопку, а ворота идут десятки минут.
train_timed заметки build_in_scratch --заметки || exit 1

# ── Замок 1: ворота ────────────────────────────────────────────────────────
# Свежесть согласия спрашивается ДО ворот (не тратя «да»), а тратится после:
# ворота идут 10–40 минут, и «да», полученное перед запуском, к замку 2 иначе
# старело. Прогон ворот — часть той же попытки, поэтому возраст судится на
# момент её начала.
POPYTKA_NACHATA=$(date +%s)
# Нет кнопки — ворота просят её сами (--просить), но не в проверке: --проверка сеть и владельца не трогает.
PREFLIGHT_ASK=""
[ "$CHECK_ONLY" = 1 ] || PREFLIGHT_ASK="--просить"
# Замок 2: согласие владельца ИМЕННО на публикацию. Судит КОД ВОЗВРАТА ворот: 0 — согласие есть,
# любой другой (1, 2, упавший python) — стоп. Суд по тексту ответа пропускал всякий отказ,
# сказанный другими словами.
if [ "$TRAIN" = 1 ]; then
    # Поезд: ворота уже прошли, а допуск судил ход (его train.cut). Один зов двери: «Стоп» владельца
    # после начала окна, срез и — при отказе допуска — просьба о кнопке; нового полного суда нет.
    train_guard_args
    if ! REFUSAL=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие публикация --только-согласие \
            --публикация "$PACKAGE_DIR" "${TRAIN_GUARD_ARGS[@]}" --поезд-согласие $PREFLIGHT_ASK \
            --свежесть-на "$POPYTKA_NACHATA" 2>&1); then
        say "ОТКАЗ: $REFUSAL"
        say "после кнопки «Да» — тот же срез: bash scripts/publish.sh --поезд $TRAIN_SLICE_PACKAGE${TRAIN_NOTES_FILE:+ --заметки-поезда $TRAIN_NOTES_FILE}"
        exit 1
    fi
else
    # Кнопка просится до ворот (не тратя «да»), а ворота идут 10–40 минут: после них замок судит заново.
    PREFLIGHT_REFUSAL=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие публикация --только-согласие \
            --публикация "$PACKAGE_DIR" $PREFLIGHT_ASK 2>&1) || {
        say "ОТКАЗ: $PREFLIGHT_REFUSAL"
        exit 1
    }
    zamok_vorot "${LOG_DIR:?пуст LOG_DIR — не прочитан паспорт установки}" || exit 1
    PAKET_SHA=$(git -C "$PACKAGE_DIR" rev-parse HEAD 2>/dev/null) \
        || { say "ОТКАЗ: HEAD пакета $PACKAGE_DIR не прочитан — публиковать нечего"; exit 1; }
    if ! REFUSAL=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPTS_REAL/deploy_guard.py" --действие публикация --только-согласие \
            --публикация "$PACKAGE_DIR" --свежесть-на "$POPYTKA_NACHATA" 2>&1); then
        say "ОТКАЗ: $REFUSAL"
        exit 1
    fi
fi
# Предмет, по которому открыт замок, ворота печатают строкой «предмет: …»; перед пушем он пересчитывается.
PREDMET_ZAMKA=$(printf '%s\n' "$REFUSAL" | sed -n 's/^предмет: //p' | tail -1)
# Основание замка 2: оглашать непроверенное вправе только согласие поезда (спека поезда §5.2);
# поезд, открытый ручкой или кнопкой, судится замком 3 как обычная публикация (F10).
TRAIN_BY_CONSENT=0
printf '%s\n' "$REFUSAL" | grep -qx 'основание: согласие поезда' && TRAIN_BY_CONSENT=1
say "замок 2 · согласие владельца на публикацию есть"

# ── Замок 3: на витрину — только проверенное владельцем ────────────────────
# Момент, на котором стоит публичная ветка, даёт public_cutoff_point (выше). Нет ветки — нет и
# точки отсчёта: первую выбирает владелец, а не скрипт (вопрос задан 11.09.2026).
public_cutoff_point
if [ -z "$SINCE" ] && [ "$FIRST" = 0 ]; then
    say "ОТКАЗ: публичной ветки «$PUBLIC_BRANCH» ещё нет — первую точку отсечки называет владелец"
    say "Владелец сказал публиковать как есть? Тогда: bash scripts/publish.sh --первая"
    exit 1
fi
if [ -n "$SINCE" ] && [ "$FIRST" = 1 ]; then
    say "ОТКАЗ: публичная ветка «$PUBLIC_BRANCH» уже есть — --первая больше не про неё"
    exit 1
fi
if [ "$FIRST" = 1 ]; then
    # «--since=1970-01-01» git понимает как ПУСТОЙ диапазон (проверено: 0 против
    # 202 трейлеров без него) — счёт выходил нулевым и врал владельцу.
    CHISLO=$(непроверенные_с "" | grep -c . || true)
    say "ПЕРВАЯ ПУБЛИКАЦИЯ по слову владельца: уезжает как есть, задач без его"
    say "проверки — $CHISLO. Это записано; следующие публикации судит замок 3."
fi
# При первой публикации замку 3 судить не по чему: отсекать нечего, и число
# непроверенных уже названо вслух выше. Дальше он работает как обычно.
PENDING=""
[ "$FIRST" = 0 ] && PENDING=$(непроверенные_с "$SINCE")
if printf '%s' "$PENDING" | grep -q "ОТКАЗ-ИСТОРИИ"; then
    say "ОТКАЗ: историю проекта прочитать не удалось — замку судить не по чему"
    exit 2
fi
if printf '%s' "$PENDING" | grep -q "НЕТ-PyYAML"; then
    say "ОТКАЗ: нет PyYAML — статусы задач проверить нечем (замок судить не может)"
    exit 2
fi
if [ -n "$PENDING" ] && [ "$PO_SLOVU" = 0 ] && propustit_statusy_po_slovu "$LOG_DIR" "$PENDING"; then
    PENDING=""
fi
if [ -n "$PENDING" ] && [ "$PO_SLOVU" = 1 ]; then
    say "ПО СЛОВУ ВЛАДЕЛЬЦА: уезжает непроверенное им — $(printf '%s\n' "$PENDING" | grep -c .) задач(и):"
    printf '%s\n' "$PENDING" | sed 's/^/  • /'
    SPISOK=$(printf '%s\n' "$PENDING" | nazvaniya_neproverennyh)
    HARNESS_SENDER=scripts/publish.sh bash "$SCRIPTS_REAL/tg_send.sh" "Публикую по твоему слову. В публичную ветку уезжает непроверенное тобой: $SPISOK" --вид ответ >/dev/null 2>&1 || true
    PENDING=""
fi
# Поезд: согласие владельца (замок 2) уже дано, и непроверенное им едет названным (спека поезда
# §5.2): список — в выводе, сообщение владельцу шлёт release-train.py одно на ход. done не ставится.
TRAIN_UNVERIFIED=0
if [ -n "$PENDING" ] && [ "$TRAIN_BY_CONSENT" = 1 ]; then
    TRAIN_UNVERIFIED=$(printf '%s\n' "$PENDING" | grep -c .)
    say "замок 3 · поезд: уезжает непроверенное тобой — $TRAIN_UNVERIFIED задач(и):"
    printf '%s\n' "$PENDING" | sed 's/^/  • /'
    PENDING=""
fi
if [ -n "$PENDING" ]; then
    say "ОТКАЗ: в публичную ветку попали бы задачи, которых владелец НЕ проверял:"
    printf '%s\n' "$PENDING" | sed 's/^/  • /'
    say "И-4: непроверенное не выдаётся за проверенное. Пусть владелец проверит и скажет — тогда статус станет done."
    exit 1
fi
if [ "$FIRST" = 1 ]; then
    say "замок 3 · первая публикация: не судит, число непроверенных названо выше"
elif [ "$TRAIN_UNVERIFIED" != 0 ]; then
    say "замок 3 · поезд: непроверенных $TRAIN_UNVERIFIED — оглашены, done не ставится"
else
    say "замок 3 · все задачи диапазона проверены владельцем"
fi

if [ "$CHECK_ONLY" = 1 ]; then
    build_in_scratch --сухо || exit 1
    TRAIN_STATE="проверка"
    exit 0
fi

# ── Публикация: собранное дерево, а не пакет ───────────────────────────────
опубликовать_сборку || exit 1
TRAIN_STATE="нечего везти"
[ -z "$RELEASE_TAG" ] || TRAIN_STATE="выпущен"

