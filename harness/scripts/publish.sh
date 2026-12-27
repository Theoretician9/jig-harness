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

# Судья слова владельца — рядом с этим скриптом, а не по окружению: путь от реального файла.
SCRIPTS_REAL="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# Функции двери — частями, scripts/lib/publish_*.sh, по стадиям выпуска; здесь — доводы, замки хода,
# самотест и порядок стадий. Все части читаются разом и до первого шага: прочитанная посреди хода
# могла бы прийти уже из новой версии харнеса. set -e здесь нет, поэтому недочитанную часть ловит ERR.
trap 'echo "publish.sh: часть из $SCRIPTS_REAL/lib не прочиталась (имя — строкой выше): раскладка не закончена" >&2; exit 2' ERR
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_manifest.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_gates.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_queue.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_train.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_notes.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_seals.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_typical.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_push.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_checks.sh"
# shellcheck disable=SC1091
source "$SCRIPTS_REAL/lib/publish_rewrite.sh"
trap - ERR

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
konf_zagruzit_dveri PROJECT_DIR STARTER_DIR PUBLIC_BRANCH PUBLIC_REMOTE PUBLIC_BUILD_DIR PUBLIC_COMMIT_EMAIL PUBLIC_COMMIT_NAME PUBLIC_PASPORT PAKET_SHA PREDMET_ZAMKA TYPICAL_COPY_CHECK MERGE_QUEUE_WAIT_MIN RUNNER_KINDS RUNNER_SHADOW TRAIN_TAKE_MASTER_GATES

PROJECT_DIR="${PROJECT_DIR:?пуст PROJECT_DIR — не прочитан паспорт установки}"
# Имя агента — из паспорта: вшитое сюда, оно след НАШЕЙ установки.
PACKAGE_DIR="${STARTER_DIR:-/home/$(konf_iz_fajla AGENT_USER)/starter/STARTER-PACKAGE}"

# Голая строка без времени — иное поведение, чем у lib/say.sh (та ставит время в начало).
say() { printf '%s\n' "$*"; }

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

# ── Уборка на выходе: один обработчик на весь ход ──────────────────────────
# Шаг, заводящий временное, вписывает его сюда, а не ставит свой trap: второй
# trap на EXIT молча снимает первый.
CLEANUP_DIRS=()
# Вердикты 6г этого хода по ключу (typical_verdict): живут и умирают с ходом, между ходами не переходят.
TYPICAL_RUN_DIR=$(mktemp -d -t publish-typical-run-XXXXXX); CLEANUP_DIRS+=("$TYPICAL_RUN_DIR")
QUEUE_LOCK_HOLDER=""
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

# Стадия хода до ворот — строки train.stage начала и конца: без них журнал поезда молчал 13–16 мин
# между заметками и стартом ворот (замер 12.12), и судья хода не видел, куда ушло время.
# Пишет только ход поезда: голый чек-лист — не ход.
declare -A TRAIN_STAGE_T0=()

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

# Номер версии, файл VERSION и секция CHANGELOG пишутся в сборку ДО коммита: они едут ТЕМ ЖЕ
# коммитом, что и сборка. Имя удалённого передаётся ЯВНО: прошлая версия считается по тегам,
# которые реально опубликованы (локальные пропускали бы номер после упавшей отправки тега).
# Заметки собраны машиной из ЗАГОЛОВКОВ КОММИТОВ ПАКЕТА, а их пишет смена: назвать продукт в
# заголовке легко, как и в коде — поэтому после записи судья чистоты зовётся второй раз.
RELEASE_VERSION=""

# Отказ 6г: причина и хвост вывода судьи — в строку отказа и в находки журнала поезда. Разбор отказа
# 15.12 21:24: поезд записал только «publish.sh: чек-лист», вывода судьи не было нигде.
TYPICAL_TAIL_BYTES=2000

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

# Замки 5, 6, 6в, 6б в копии сборки (индекс уже собран). Зовётся из опубликовать_сборку --чек-лист.
# Сборку помнит CHECKLIST_BUILD: по ней release_checklist судит 6г, когда дешёвые чисты.
CHECKLIST_BUILD=""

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

# Поезд: 6г (здесь или на runner) идёт фоном, ворота — сразу; стена — max(6г, ворота), итог ждёт
# обоих. Перед воротами стенд здесь стоил 10–12 мин каждого хода (v0.20.3, v0.20.8, v0.21.0).
# Конец стадии пишет сам фон: момент конца стенда, а не момент, когда ворота дошли до ожидания.
# Сборку 6г убирает обработчик выхода (она в CLEANUP_DIRS), а не чек-лист: она нужна до конца стенда.
TYPICAL_BG_PID=""

# ── Дверь переписи публичной истории ───────────────────────────────────────
# Обычный путь — только вперёд (ff-only), и это держит обновление у тех, кто
# уже склонировал. Перепись истории — решение владельца, и ей нужна законная
# дверь, а не ручной force: сторож команд пускает к публичному удалённому
# только этот скрипт. Дверь отправляет ГОТОВУЮ копию истории одной атомарной
# отправкой, и каждая ссылка отправляется с арендой на тот sha, что дверь
# прочла: чужой коммит, пришедший между чтением и отправкой, отвергнет всё.
# Срок кнопки на перепись — owner_word.СРОК_ВИДА_МИН (60 мин).

# Согласие владельца на перепись — «Да» кнопкой на предмет переписи (вершина удалённого ДО входит
# в предмет: после переписи прежнее «Да» повторный force-push не откроет). Нет кнопки — ворота
# сами просят её; рабочий каталог двери убирает обработчик выхода.
PREDMET_PEREPISI=""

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
    # Страница тега говорит с человеком: в теле — запись «Что нового» своего выпуска, и только она.
    TELO1=$(git -C "$T/здоровый/удалённый.git" cat-file tag v0.1.0 2>/dev/null)
    TELO2=$(git -C "$T/здоровый/удалённый.git" cat-file tag v0.2.0 2>/dev/null)
    if grep -q '^## .*Выпуск 0.1.0: первый' <<< "$TELO1" && grep -q '^## .*Выпуск 0.2.0: второй' <<< "$TELO2" \
       && ! grep -q 'Выпуск 0.1.0' <<< "$TELO2"; then
        echo "  ок    тег на удалённом несёт запись «Что нового» своего выпуска"
    else
        echo "  ПЛОХО в теге нет записи своего выпуска: «$(head -8 <<< "$TELO2" | tail -3 | tr '\n' ' ')»"; ok=0
    fi
    # БОЛЬНОЙ: заметки со строкой описи — тег прежнего вида, выпуск вышел, в журнале строка.
    proba_dvor "$T/опись-в-заметках"
    sed -i 's/^- Сессия больше не обрывается\.$/&\n- манифест-sha256: чужая опись/' "$T/опись-в-заметках/пакет/ЧТО-НОВОГО.md"
    git -C "$T/опись-в-заметках/пакет" -c user.name=t -c user.email=t@t commit -qam заметки
    OUT=$(proba_publ "$T/опись-в-заметках"); RC=$?
    TELO1=$(git -C "$T/опись-в-заметках/удалённый.git" cat-file tag v0.1.0 2>/dev/null)
    if [ "$RC" = 0 ] && grep -q '^манифест-sha256:$' <<< "$TELO1" && ! grep -q 'Выпуск 0.1.0' <<< "$TELO1" \
       && grep -q 'без «Что нового»' <<< "$OUT"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: строка описи в заметках — тег прежнего вида, причина в журнале"
    else
        echo "  ПЛОХО строка описи в заметках: код $RC, ${OUT: -200}"; ok=0
    fi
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

