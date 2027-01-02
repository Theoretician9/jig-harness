#!/usr/bin/env bash
#
# deploy.sh — выкатка одной командой в гарантированном порядке.
#
# Это живой код выката: запускают именно этот файл, копии получают его с обновлением
# харнеса. Одноимённый файл в UNIFIED/templates — только заготовка для новой установки.
#
# Имена контейнеров и команды стека — данные: /etc/harness/harness.conf, секция STACK_*.
# На сервере без продукта скрипт говорит «выкатывать нечего» и выходит нулём: харнес ставится
# раньше продукта и не имеет права врать, будто что-то выкатил.
#
# Порядок (менять нельзя, каждый шаг стоит на случившемся отказе; стоимость отказа растёт слева
# направо, необратимое — после «Да», спека эталонного выката §5.1):
#   ЗАМОК ДЕРЕВА (flock, от выбора предмета до конца прохода; берёт и --проверка)
#   → предмет (S) → секреты по диапазону от живого выката (X) → ранний суд занятости → снимок образов → сборка (B, одна, образы :<sha12>)
#   → тесты продукта (T) → скан образа (D/I)
#   → ЛОК (flock, до ворот — К-3) → ворота (G) → грязь прода → ДАМП БАЗЫ → тег и запись в журнал выкатов
#   → грязь прода под локом → пуш тега и ветки в хранилище → pull дерева прода → продвижение
#   :<sha12> в :latest → миграции → пересоздание служб → health циклом (при провале — откат на образ
#   прошлого живого выката) → фронт → расписание продукта → reload прокси → смоук.
# Сборка и тесты идут ДО лока и ворот: красные тесты не стоят «Да» владельца. Прод они не трогают:
# образ лежит под :<sha12>, :latest и службы двигаются только после ворот и дампа.
#
# Почему дамп именно здесь, а не в демоне бэкапа: откатить образы можно, а
# миграцию — нет. `alembic upgrade head` меняет схему необратимо, и при
# провале health авто-откат возвращает СТАРЫЙ код на НОВУЮ схему (И-1).
#
# Граница: выкат продукта не судит и не пишет харнес (карта, ворота, автопамять) —
# ему принадлежит только репозиторий продукта (спека эталонного выката §5.4).
#
# Запуск: ./scripts/deploy.sh [--силой] [--ветка <имя>]   (--силой — единственный ключ, который уходит в ворота)
#         ./scripts/deploy.sh --план [--ветка <имя>]   что сделал бы: шаги и команды, без ворот и выката
#         ./scripts/deploy.sh --проверка [--ветка <имя>]   предмет, секреты, сборка, тесты: без лока, ворот, тега,
#                                                         пуша и служб; итог — записка deploy-checks.jsonl, выкат
#                                                         того же sha читает её и наборы не повторяет
# --ветка <имя>: предмет выката — вершина ветки в хранилище STACK_REMOTE, а не HEAD дерева.
set -euo pipefail

# ── конфиги ─────────────────────────────────────────────────────────────────
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/config.sh"
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/events.sh"
konf_dveri_puti "${BASH_SOURCE[0]}"
[ -r "$INSTALL_CONF" ] || { echo "deploy: нет $INSTALL_CONF — установка не завершена (01-SPEC §0)"; exit 1; }
# shellcheck disable=SC1090
# Конфиги грузятся так, чтобы ОКРУЖЕНИЕ было старше файла: иначе проба с
# подставным путём судит БОЕВУЮ установку (улика 12.09.2026).
# shellcheck disable=SC1091
# Путь берётся по РЕАЛЬНОМУ файлу (readlink -f): pre-commit подключён в
# .git/hooks симлинком, и dirname дал бы .git/hooks, где библиотеки нет.
# Поймано первым же коммитом после правки, 12.09.2026.
konf_zagruzit_dveri PROJECT_DIR LOG_DIR TMUX_SESSION SECRETS_DIR AGENT_START_CMD DOCKER_SWEEP_ENABLED BACKUP_DIR BACKUP_DBS BACKUP_LOCK_WAIT_SEC DB_ADMIN_USER DEVMAP_AUDIT_DAYS HARNESS_LOG_DIR PRODUCT_DIR PRODUCT_REPO STACK_BUILD_CMD STACK_BUILD_NOCACHE_CMD STACK_CRON_SRC STACK_DB_DUMP_CMD STACK_DB_RESTORE_HINT STACK_HEALTH_CMD STACK_HEALTH_URL STACK_IMAGES STACK_MANIFESTS STACK_MIGRATE_CMD STACK_PROXY_RELOAD_CMD STACK_RELEASE_CMD STACK_UP_CMD PRODUCT_PATH
konf_zagruzit_dveri STACK_REMOTE STACK_BRANCH DEPLOY_HEALTH_WAIT_SEC PROJECT_NAME STACK_RUN_AS STACK_STEP_TIMEOUTS STACK_CHECKS_FILE STACK_CHECKS_ONLY STACK_CHECK_MIN_FREE_MB STACK_CHECK_UID STACK_STAND_IMAGES STACK_STAND_ENV_PREFIX STACK_STAND_PG STACK_SMOKE_CMD STACK_FRONTEND_CMD STACK_ROLLBACK_CMD STACK_SCAN_CMD STACK_SCAN_POLICY DEPLOY_HEALTH_ONCE_SEC STACK_NOT_DEPLOYED DEPLOY_LIVE_FILE STACK_BUSY_CMD STACK_BUSY_WAIT_SEC DEPLOY_ANNOUNCE_CHAT DEPLOY_ANNOUNCE_RETRY_SEC
# Ключи тестового этапа и сборки: читают их части lib/door_*.sh.
konf_zagruzit_dveri DEPLOY_CHECK_CEILING_MAX_SEC DEPLOY_CHECK_CEILING_MIN_SEC DOCKER_SWEEP_PROTECT SERVICE_LOCKS_SUBDIR STACK_BUILD_MIN_FREE_MB STACK_CHECK_CPUS STACK_CHECK_CPU_SHARES STACK_CHECK_ENV STACK_CHECK_FAST_FIRST STACK_CHECK_HOLD_SLOTS STACK_CHECK_IO_WEIGHT STACK_CHECK_LOAD_MAX_PER_CPU STACK_CHECK_LOAD_WAIT_SEC STACK_CHECK_LOG_MAX_MB STACK_CHECK_MEMORY STACK_CHECK_MEMORY_MAX STACK_CHECK_MIN_FREE_GB STACK_CHECK_NICE STACK_CHECK_PARALLEL STACK_CHECK_PIDS STACK_CHECK_PIDS_MAX STACK_CHECK_RETRY_FAILED STACK_CHECK_STALL_SEC STACK_CHECK_WALL_MAX_SEC STACK_KEEP_RELEASE_TAGS STACK_MANIFESTS_BY_SERVICE STACK_REMOTE_API_CLIENT STACK_REMOTE_API_CONCURRENT STACK_REMOTE_API_SUITES
# harness.conf несёт секцию STACK_*; без него продукт заведомо не задан.
# HARNESS_ROOT нужен одному месту — предупреждению --план (Г7); предметом выката харнес не служит.
: "${PROJECT_DIR:?в install.conf пуст PROJECT_DIR}" "${LOG_DIR:?пуст LOG_DIR}"; HARNESS_ROOT=$(readlink -f -- "$PROJECT_DIR")

SCRIPT_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
# Путь к себе считается ДО `cd "$PRODUCT_TREE"`: относительный `$0` после смены каталога
# указывал бы в дерево продукта, и перезапуск под sg звал бы несуществующий файл.
# shellcheck disable=SC2034  # читает ensure_docker из lib/door_stages.sh
DEPLOY_SELF="$(readlink -f "$0")"
konf_dver_ograda
DEPLOY_LOG="$LOG_DIR/deploy.log"
mkdir -p "$LOG_DIR" "$LOG_DIR/locks"

# shellcheck disable=SC2034,SC1091
SAY_LOG="$DEPLOY_LOG"
# shellcheck disable=SC2034
SAY_TEE=1
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib/say.sh"

# Ворота, загрузка ключей и сверка секретов остаются здесь: их судят по тексту этого файла.
# shellcheck disable=SC1091
source "$SCRIPT_DIR/lib/door_stages.sh"

# ── 0. Продукт задан? Три ветви ─────────────────────────────────────────────
# Выкат судит ПРОДУКТ: его репозиторий PRODUCT_REPO — предмет тега, сверки секретов,
# манифестов и файла расписания. Каталог харнеса предметом не служит ни при каких
# ключах: тег deploy-* в его репозитории и сверка не того дерева были бы выкатом
# мимо продукта (спека эталонного выката §5.4, Г1, Г2).
# (а) Ничего не объявлено — продукта ещё нет. Честный выход нулём, а не имитация
#     выката: харнес ставится на чистый сервер раньше первой строки кода продукта.
# (б) Продукт ОБЪЯВЛЕН (PRODUCT_DIR, PRODUCT_REPO или PRODUCT_PATH — последний кладёт
#     установщик, находка копии сети 10.11.2026), а STACK_BUILD_CMD пуст — не «нечего», а
#     выкат мимо ворот: нуль здесь читался как «выкачено» (И-2).
# (в) Сборка задана, а репозиторий продукта нет — отказ до ворот с именем ключа.
if [ -z "${STACK_BUILD_CMD:-}" ]; then
    if [ -z "${PRODUCT_DIR:-}${PRODUCT_REPO:-}${PRODUCT_PATH:-}" ]; then
        say "продукта нет (STACK_BUILD_CMD, PRODUCT_DIR, PRODUCT_REPO, PRODUCT_PATH пусты) — выкатывать нечего; заполни ключи продукта в $HARNESS_CONF с первой задачей продукта"
        exit 0
    fi
    say "ОШИБКА: продукт объявлен (PRODUCT_DIR=${PRODUCT_DIR:-}, PRODUCT_REPO=${PRODUCT_REPO:-}, PRODUCT_PATH=${PRODUCT_PATH:-}), а STACK_BUILD_CMD в $HARNESS_CONF пуст — заполни секцию STACK_*, деплой вслепую не выкатывает"
    say "  заготовка секции из compose продукта: python3 $SCRIPT_DIR/stack-template.py '${PRODUCT_PATH:-<каталог продукта>}' --в $HARNESS_CONF"
    exit 1
fi
if [ -z "${PRODUCT_REPO:-}" ]; then
    say "ОШИБКА: STACK_BUILD_CMD задан, а PRODUCT_REPO в $HARNESS_CONF пуст — выкату нужен репозиторий продукта (тег, сверка секретов, манифесты); каталог харнеса продуктом не служит, выкат отменён до ворот"
    exit 1
fi
PRODUCT_TREE="$PRODUCT_REPO"
cd "$PRODUCT_TREE"

# ── 0а. Ключи со значением: --ветка <имя> ───────────────────────────────────
# Разбираются отдельно от остальных: цикл ниже судит ключи по одному слову, а имя ветки
# он принял бы за незнакомый ключ.
BRANCH=""
WANT_PLAN=0
CHECK_ONLY=0
REST_KEYS=()
ARGV=("$@")
for ((i = 0; i < ${#ARGV[@]}; i++)); do
    case "${ARGV[i]}" in
        --ветка)
            i=$((i + 1))
            BRANCH="${ARGV[i]:-}"
            { [ -n "$BRANCH" ] && [ "${BRANCH:0:2}" != "--" ]; } \
                || { say "--ветка требует имя ветки — выкат отменён"; exit 1; } ;;
        --план) WANT_PLAN=1 ;;
        --проверка) CHECK_ONLY=1 ;;
        *) REST_KEYS+=("${ARGV[i]}") ;;
    esac
done

# ── 0б. Дамп базы: самотест ─────────────────────────────────────────────────
# Самотест стоит ДО лока и ворот: он ничего не выкатывает, а занимать ими выкат
# не имеет права. Проверяет оба исхода живьём, на временном каталоге.
if [ "${1:-}" = "--selftest-dump" ]; then
    TMP_DIR=$(mktemp -d)
    trap 'rm -rf "$TMP_DIR"' EXIT
    ERRORS=0

    STACK_DB_DUMP_CMD="head -c 4096 /dev/urandom"
    snapshot_db "$TMP_DIR/полный.dump" \
        && say "самотест 1/3: непустой дамп принят — ВЕРНО" \
        || { say "самотест 1/3: непустой дамп отвергнут — ОШИБКА"; ERRORS=$((ERRORS+1)); }

    STACK_DB_DUMP_CMD="true"
    if snapshot_db "$TMP_DIR/пустой.dump"; then
        say "самотест 2/3: ПУСТОЙ дамп принят — ОШИБКА (выкат пошёл бы без точки отката)"
        ERRORS=$((ERRORS+1))
    else
        say "самотест 2/3: пустой дамп отвергнут — ВЕРНО"
    fi

    STACK_DB_DUMP_CMD=""
    RC=0
    snapshot_db "$TMP_DIR/нет.dump" || RC=$?
    if [ "$RC" -eq 2 ]; then
        say "самотест 3/3: незаданная команда названа вслух — ВЕРНО"
    else
        say "самотест 3/3: незаданная команда прошла молча — ОШИБКА"
        ERRORS=$((ERRORS+1))
    fi

    [ "$ERRORS" = 0 ] && { say "самотест дампа: 3/3"; exit 0; }
    say "самотест дампа: ошибок $ERRORS"
    exit 1
fi

# ── 0в. Дерево продукта чистое? ─────────────────────────────────────────────
# Образ собирается из РАБОЧЕГО дерева, а тег ставится на HEAD: незакоммиченная
# правка уехала бы на прод непроверенной, и тег адресовал бы не то, что
# поехало (И-4). Выкатывается только закоммиченное. Чистота судится тем же кодом,
# что считает предмет кнопки: assume-unchanged, skip-worktree и неотслеженные файлы
# прячут правку от голого `status --porcelain`.
TREE_DIRTY=""
if git -C "$PRODUCT_TREE" rev-parse --git-dir >/dev/null 2>&1; then
    TREE_DIRTY=$(python3 -I "$SCRIPT_DIR/lib/door_subjects.py" грязь "$PRODUCT_TREE" 2>&1) \
        || TREE_DIRTY="git не ответил: $TREE_DIRTY"
fi
TREE_NOTE="чисто"
[ -z "$TREE_DIRTY" ] || TREE_NOTE="НЕЗАКОММИЧЕНО $(printf '%s\n' "$TREE_DIRTY" | wc -l) — выкат откажет"

# ── 0г. План: что сделал бы — без docker, лока, ворот и выката ─────────────
# Стоит ДО перезапуска под sg: плану docker не нужен, и ключ плана не
# проходит через чужую оболочку, где мог бы исказиться.
if [ "$WANT_PLAN" = 1 ]; then
    # План — сухая проверка копии: ключ, на котором выкат откажет до сборки (шаг потолка не
    # из списка, STACK_RUN_AS = root, учётка стенда), называется здесь, а не после сборки.
    door_preflight || { say "план не составлен: выкат отказал бы по ключам выше — поправь $HARNESS_CONF"; exit 1; }
    say "план выката (ничего не выполняется):"
    say "  репозиторий продукта: $PRODUCT_TREE (тег deploy-…, сверка секретов, манифесты)"
    case "$(readlink -f -- "$PRODUCT_TREE")/" in
        "$HARNESS_ROOT"/*) say "  ПРЕДУПРЕЖДЕНИЕ: репозиторий продукта внутри PROJECT_DIR ($HARNESS_ROOT) — граница продукт/харнес держится только отдельным репозиторием продукта; вынеси продукт рядом с харнесом" ;;
    esac
    say "  дерево продукта: $TREE_NOTE"
    if [ -n "${STACK_REMOTE:-}" ]; then
        door_subject "$BRANCH" план
        say "  хранилище: $STACK_REMOTE, ветка ${STACK_BRANCH:-main} на ${SUBJ_MAIN:0:8}; пуш тега после ворот и дампа, ветки — только fast-forward"
        [ -z "$BRANCH" ] || say "  предмет: ветка $BRANCH, вершина ${SUBJ_TIP:0:8} (дерево переключается на неё при выкате)"
    elif [ -n "$BRANCH" ]; then
        door_subject "$BRANCH" план
    fi
    say "  образы: сборка получает IMAGE_TAG=<sha12>, :<sha12> продвигается в :latest; откат — на образ последнего живого выката"
    say "  образы для снимка :previous: ${STACK_IMAGES:-<пусто — отката не будет>}"
    say "  сборка: $STACK_BUILD_CMD"
    say "  сборка --no-cache (смена манифестов): ${STACK_BUILD_NOCACHE_CMD:-<пусто — обычная сборка>}"
    if [ -n "${STACK_CHECKS_FILE:-}" ]; then
        say "  тесты (этап T): $STACK_CHECKS_FILE — на образе :<sha12>, до лока и ворот"
    else
        say "  тесты (этап T): <пусто — пропущен: не задано STACK_CHECKS_FILE>"
    fi
    if [ -n "${STACK_DB_DUMP_CMD:-}" ] || [ -z "${BACKUP_DBS:-}" ]; then
        say "  дамп базы: ${STACK_DB_DUMP_CMD:-<пусто — без дампа>}"
    fi
    if [ -n "${BACKUP_DBS:-}" ]; then
        say "  дамп базы: все базы BACKUP_DBS через backup.sh --базы-в ${BACKUP_DIR:-/var/backups/harness}/перед-выкатом/<метка>-<sha8>"
    fi
    say "  миграции: ${STACK_MIGRATE_CMD:-<пусто>}"
    say "  пересоздание служб: ${STACK_RELEASE_CMD:-<пусто — службы поднимает сборка>}"
    say "  живость: ${STACK_HEALTH_CMD:-${STACK_HEALTH_URL:-<пусто — выкат откажет>}}"
    say "  фронт (необязательный): ${STACK_FRONTEND_CMD:-<пусто>}"
    say "  подъём при откате: ${STACK_UP_CMD:-<пусто>}"
    say "  восстановление базы (руками): ${STACK_DB_RESTORE_HINT:-команда по виду дампа}"
    say "  reload прокси: ${STACK_PROXY_RELOAD_CMD:-<пусто>}"
    say "  смоук (необязательный): ${STACK_SMOKE_CMD:-<пусто>}"
    [ -z "${DEPLOY_ANNOUNCE_CHAT:-}" ] || say "  объявление группе после зелёного выката: чат $DEPLOY_ANNOUNCE_CHAT"
    exit 0
fi

# Свои ключи deploy.sh разбирает сам, ДО лока и ворот. Служебные ключи ворот
# (--только-согласие, --просить) ставит сам скрипт; пропусти их из командной строки, и
# просьба кнопки ушла бы от чужого имени.
GATE_FORCE=""
for key in ${REST_KEYS[@]+"${REST_KEYS[@]}"}; do
    [ "$key" = "--силой" ] || { say "незнакомый ключ $key; известны: --силой, --план, --проверка, --ветка <имя> — выкат отменён"; exit 1; }
    GATE_FORCE="--силой"
done
[ "$CHECK_ONLY" = 0 ] || [ -z "$GATE_FORCE" ] || { say "--проверка не берёт --силой: у неё нет ворот, которые можно обойти — отменено"; exit 1; }

if [ -n "$TREE_DIRTY" ]; then
    say "ОШИБКА: в $PRODUCT_TREE незакоммиченные правки — выкатывается только закоммиченное, выкат отменён до ворот:"
    printf '%s\n' "$TREE_DIRTY" | head -10 | sed 's/^/    /' | tee -a "$DEPLOY_LOG"
    exit 1
fi

# ── 0г1. Предусловия ДО сборки и тестов ──────────────────────────────────────
# Ключ, который всё равно откажет (STACK_RUN_AS = root, сборка с `up` без STACK_RELEASE_CMD,
# опечатка в потолках), не должен успеть собрать образ и прогнать наборы.
door_preflight || exit 1

# ── 0е. Docker доступен? ────────────────────────────────────────────────────
# Не виден docker — перезапуск под `sg docker` или отказ словами. Нужен и `--проверка`. Стоит ДО
# замка дерева: перезапуск под sg держал бы замок и упёрся бы в него сам.
ensure_docker "$@"

# ── 0г2. Замок дерева продукта и S: какой коммит выкатывается ───────────────
# Замок — до переключения дерева: второй проход с --ветка не должен сдвинуть HEAD под идущей
# сборкой первого. Ловушка выхода возвращает дерево при отказе и пишет итог оборванного выката.
take_tree_lock
trap door_on_exit EXIT
# Сигнал — выход с кодом сигнала, а не молчаливая смерть: ловушка выхода видит 143/129/130, пишет итог
# провалом и возвращает дерево, а `exit` без числа отдал бы ей код 0.
trap 'exit 143' TERM
trap 'exit 129' HUP
trap 'exit 130' INT
# S фиксируется ДО сборки, тестов и ворот: ворота судят кнопку по этому дереву и sha; тег, сборка,
# тесты и сверка ниже — по нему же. С --ветка дерево сначала встаёт на вершину ветки из хранилища.
door_subject "$BRANCH"
DEPLOY_SHA=""
GATE_SUBJECT=()
if git -C "$PRODUCT_TREE" rev-parse --git-dir >/dev/null 2>&1; then
    DEPLOY_SHA=$(GIT_NO_REPLACE_OBJECTS=1 git -C "$PRODUCT_TREE" rev-parse HEAD) \
        || { say "ОШИБКА: HEAD дерева $PRODUCT_TREE не прочитан — выкат отменён до ворот"; exit 1; }
    GATE_SUBJECT=(--выкат "$PRODUCT_TREE" "$DEPLOY_SHA")
fi
door_ff_ok
stage_done S

# ── 0г3. Уже выкачено (§5.3 п. 2): sha последнего живого выката — работы нет ─
# До «Да», дампа, тега и миграций: повтор живого sha не должен ни просить владельца, ни ставить
# второй тег на тот же коммит. `--проверка` ничего не выкатывает и идёт дальше.
LIVE_NOW=$(last_live_release)
if [ "$CHECK_ONLY" = 0 ] && [ -n "$DEPLOY_SHA" ] && [ "$(cut -d' ' -f2 <<<"$LIVE_NOW")" = "${DEPLOY_SHA:0:12}" ]; then
    say "уже выкачено (тег ${LIVE_NOW%% *}, sha ${DEPLOY_SHA:0:12}) — нечего катить"
    # Объявление этого выката могло не уйти: повторный заход его досылает.
    [ ! -s "$LOG_DIR/deploy-announce-pending.json" ] || TAG="${LIVE_NOW%% *}" announce_release
    exit 0
fi

# ── 3а. X: секреты не едут в прод (И-3: check-secrets и в pre-commit, и здесь) ─
# Стоит ДО сборки и ворот: отказ на секретах не тратит ни сборку, ни «Да» (проба возврата согласия
# судит этот порядок). Судится диапазон «sha прошлого живого выката..DEPLOY_SHA»: то, что уже
# выкатывалось, судили тогда; нет живого выката или он вне истории — весь репозиторий, словами.
# Дубль pre-commit не лишний: тот можно обойти (--no-verify), деплой — нельзя. Через bash, а не по биту
# исполнения: в пакете файл лежит 644, и отказ «Permission denied» читался как «секреты найдены».
secrets_base
if [ -n "$RANGE_BASE" ]; then
    say "секреты: судится диапазон ${RANGE_BASE:0:8}..${DEPLOY_SHA:0:8} (от прошлого живого выката)"
else
    say "секреты: прошлого живого выката в истории нет — судится весь репозиторий"
fi
bash "$SCRIPT_DIR/check-secrets.sh" ${RANGE_BASE:+--range "$RANGE_BASE..$DEPLOY_SHA"} "$PRODUCT_TREE" || { say "секреты в репозитории — выкат отменён (И-3)"; exit 1; }
stage_done X

# ── 3б. Ранний суд занятости: отказ по уже идущей работе не стоит минут сборки ──
# Кнопку не просит и лока не берёт. Полный суд ворот (G) остаётся после сборки и тестов: за
# эти минуты может начаться новая работа.
if [ "$CHECK_ONLY" = 0 ]; then
    EARLY_OUT=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPT_DIR/deploy_guard.py" --только-занятость $GATE_FORCE 2>&1) || {
        printf '%s\n' "$EARLY_OUT"
        say "ворота отказали: $(tail -1 <<<"$EARLY_OUT") — выкат отменён до сборки, прод не тронут"
        exit 1
    }
fi

# ── 3. Снимок образов: точка отката ДО сборки ───────────────────────────────
# STACK_IMAGES — имена образов через пробел (данные). Пусто — отката не будет,
# и это говорится вслух, а не выясняется в момент аварии. Ставит ROLLBACK_READY.
# `--проверка` :previous не трогает: она ничего не выкатывает.
if [ "$CHECK_ONLY" = 0 ]; then
    snapshot_images
fi

# ── 4. B: сборка (одна, :<sha12>); смена манифестов зависимостей → --no-cache ─
# CLAUDE.md §9: после изменения зависимостей — только --no-cache. Записка success и готовый
# образ делают сборку лишней (stage_build). Перегруженный хост сборку не начинает: она отняла бы
# процессор у прода.
door_wait_host "$STACK_CHECK_LOAD_WAIT_SEC" || { say "ОШИБКА: $HOST_WHY — сборка не начата, выкат отменён до ворот"; exit 1; }
stage_build

# ── 4в. Сборка шла минуты: коммит за это время — не тот, что выкатывается ────
# Отказ здесь дёшев: ни лока, ни дампа, ни тега, :latest не двигался.
if [ -n "$DEPLOY_SHA" ] && [ "$(tree_head)" != "$DEPLOY_SHA" ]; then
    say "HEAD сдвинулся во время сборки (выкатывался ${DEPLOY_SHA:0:8}, сейчас $(tree_head | cut -c1-8)) — выкат отменён до ворот, прод не тронут"
    exit 1
fi
stage_done B

# ── 4г. T: тесты продукта на образе этапа B — ДО лока и ворот ───────────────
# Красные тесты не должны ни занимать лок, ни тратить «Да» владельца (§5.3 п. 3).
stage_tests
stage_done T

# ── 4г1. D/I: скан образа :<sha12> — до лока и ворот, как тесты ──────────────
stage_scan
stage_done D

if [ "$CHECK_ONLY" = 1 ]; then
    say "проверка по ${DEPLOY_SHA:0:8} закончена: $TESTS_NOTE; лок, ворота, тег, пуш и службы не тронуты"
    exit 0
fi

# ── 1. G: свой лок ДО ворот, атомарно через flock (К-3) ─────────────────────
take_deploy_lock

# ── 1б. Ворота: не катить поверх идущей работы ──────────────────────────────
# 04.08 выкат перезапустил воркер и убил чужую сборку (улика в deploy_guard.py).
GATE_RC=0
# --просить: нет кнопки — ворота сами просят её у владельца; каталог журналов передаётся явно.
GATE_OUT=$(HARNESS_LOG_DIR="$LOG_DIR" python3 -I "$SCRIPT_DIR/deploy_guard.py" --просить $GATE_FORCE ${GATE_SUBJECT[@]+"${GATE_SUBJECT[@]}"} 2>&1) || GATE_RC=$?
printf '%s\n' "$GATE_OUT"
# Код 2 — ворота не поняли ключи (будущий ключ, не прошедший разбор выше):
# «занято» тут было бы ложью о причине.
if [ "$GATE_RC" = 2 ]; then
    say "ворота отказали: $(printf '%s\n' "$GATE_OUT" | tail -1) — выкат отменён"
    exit 1
fi
[ "$GATE_RC" = 0 ] || { say "ворота не пустили (занято или нет кнопки «Да» владельца) — выкат отменён"; exit 1; }

# ── 1в. Выкатывается тот коммит, что одобрен ────────────────────────────────
# Между DEPLOY_SHA и этим местом прошли сборка, тесты, замок и ворота (минуты):
# коммит, пришедший за это время, уехал бы под согласием на другой sha.
if [ -n "$DEPLOY_SHA" ]; then
    NOW_DIRTY=$(python3 -I "$SCRIPT_DIR/lib/door_subjects.py" грязь "$PRODUCT_TREE" 2>&1) || NOW_DIRTY="git не ответил: $NOW_DIRTY"
    if [ "$(tree_head)" != "$DEPLOY_SHA" ] || [ -n "$NOW_DIRTY" ]; then
        say "HEAD сдвинулся или дерево изменилось после согласия — выкат отменён (одобрен ${DEPLOY_SHA:0:8}, сейчас $(tree_head | cut -c1-8))"
        exit 1
    fi
fi

stage_done G

# ── 1г. Грязь прода: до дампа отказ ничего не оставляет ─────────────────────
prod_dirt_gate

# ── 1д. Хост и продукт свободны: до тега и дампа отказ не гасит «Да» ────────
door_wait_host "$STACK_CHECK_LOAD_WAIT_SEC" || { say "ОШИБКА: $HOST_WHY — выкат отменён до тега и дампа, «Да» не погашено"; exit 1; }
product_busy_gate

# ── 4б. K: дамп базы ПЕРЕД миграциями — точка отката схемы (И-1) ─────────────
# Ключ пуст = продукт без базы; это штатно и говорится вслух. Ключ задан, а дамп
# не снялся — выкат останавливается: миграция без точки отката необратима.
name_release_tag
dump_before_migrations
stage_done K

# ── 2. R: тег выката: каждая выкатка адресуема ──────────────────────────────
# Тег на DEPLOY_SHA и запись в журнал выкатов (по нему гасится кнопка «Да»);
# не встал тег или запись — выкат отменён до продвижения в прод. Ставит глобальный TAG.
tag_and_release

# ── 2б. Грязь прода под локом: дамп снимался минуты ─────────────────────────
prod_dirt_gate

# ── 4д. Пуш в хранилище продукта: после ворот, тега и дампа ─────────────────
# Необратим для чужого репозитория, поэтому позже всего, что можно отменить: отказ здесь
# оставляет дамп и не пускает в прод (образы не двигались). Восстановление базы НЕ нужно:
# схема не менялась.
if ! { door_unmoved && door_push; }; then
    exit 1
fi
stage_done R

# ── 4е. P: прод принимает выкат ─────────────────────────────────────────────
prod_pull
# Образ :<sha12> становится :latest только здесь — после «Да», дампа и тега, до миграций:
# откат идёт на образ последнего живого выката, а не на снимок.
promote_images

# ── 5. Миграции ─────────────────────────────────────────────────────────────
run_migrations

# ── 5б. Пересоздание служб ПОСЛЕ миграций ───────────────────────────────────
# Миграции прошли — отказывать поздно: высокая нагрузка здесь только оговорка в итог.
if ! door_wait_host 0; then
    say "$HOST_WHY — службы пересоздаются под нагрузкой (миграции прошли, отказ поздний)"
    DEPLOY_CAVEATS="${DEPLOY_CAVEATS:+$DEPLOY_CAVEATS, }хост перегружен при пересоздании служб"
fi
release_services
stage_done P

# ── 6. M: health циклом; провал → авто-откат на образ прошлого живого выката ─
if [ -n "${STACK_HEALTH_CMD:-}${STACK_HEALTH_URL:-}" ]; then
    if [ "$RELEASE_OK" = 1 ] && health_ok; then
        say "health 200 — выкат жив"
    else
        rollback_flow
    fi
else
    say "STACK_HEALTH_CMD и STACK_HEALTH_URL пусты — живость не проверена; выкат без health-проверки успехом НЕ считается, заполни ключ"
    exit 1
fi

# ── 6б. Фронт: стек жив, витрина обновляется ────────────────────────────────
prod_frontend

# ── 7. Расписание продукта: ночные расчёты ставятся ВЫКАТОМ ────────────────
# Улика 10.09.2026: в crontab сервера было восемь строк, и все восемь —
# служебные, харнесовы. У продукта фона не оказалось ни одного, поэтому
# эталонный прогон на проде датировался 02.09: числа на экране диспетчера
# отставали на неделю, и заметил это владелец, а не система.
#
# Ставится здесь, а не руками при установке: решение, которое требует «чтобы
# кто-то помнил», — не решение. Не блокирует деплой (install_product_cron).
install_product_cron

# ── 8. Reload прокси, если он есть ──────────────────────────────────────────
reload_proxy

# ── 8б. Смоук: необязательный, упал при живом стеке — оговорка, не провал ────
prod_smoke

stage_done M
# «Был живым» — после смоука: упавший смоук ещё может убить стек и увести в откат, а откат
# обязан найти прошлый живой выкат, не этот.
mark_live_images
prune_release_tags
FINAL_WORDS=$(final_words)
record_result ok "$FINAL_WORDS"
# Итоговая строка не приукрашивает: что не прошло — названо (И-4); этапы и наборы — те же, что в записи.
say "deploy ok: тег $TAG — $FINAL_WORDS; наборы $SUITES_NOTE; этапы: $(stages_words)"

# ── 9. Весть группе тестеров: последней, когда итог уже записан и назван ────
announce_release
