#!/usr/bin/env bash
#
# session-warden.sh — надзиратель сессий: ротация по заполнению окна и тишине.
#
# Что держит: правило «сессия не доживает до авто-компакта» (UNIFIED/13,
# И-инварианты карты носителей). Контекст, пережатый компактом больше
# MAX_COMPACTS раз, теряет решения владельца; сессия, молчащая при непустой
# очереди, — потерянные часы. Оба отказа должен ловить механизм, не внимание.
#
# Откуда взят: собран для стартового пакета по нормам UNIFIED/13 (ротация)
# и UNIFIED/08 (мягкий отказ оставляет след); приём «фоновый claude -p без
# MCP-серверов» — улика из devmap-selfheal.sh: telegram-плагин допускает
# одного потребителя getUpdates и убивает живой канал, поэтому headless-вызовы
# здесь идут строго со --strict-mcp-config и пустым набором серверов.
#
# Чем доказывается: МЕХАНИКА ЗАМЕРА ОКНА — ЭВРИСТИКА (байты JSONL ≈ окно),
# доказывается принудительной ротацией на этапе приёмки (03-ЗАДАНИЕ §первая
# ротация): порог CTX_WINDOW_BYTES калибруется по живому замеру и вписывается
# в harness.conf. Тишина и режимы semi/full доказываются больными случаями
# при установке (01-SPEC §9).
#
# Запуск: cron, каждые 15 минут, от имени $AGENT_USER. Лог — в stdout,
# cron перенаправляет в $LOG_DIR/session-warden.log.
set -euo pipefail

# Каталог скриптов харнеса — от пути САМОГО демона, а не от PROJECT_DIR: в
# пакете демон лежит под harness/, после раскладки — в корне проекта, а
# самотест идёт РАНЬШЕ загрузки паспорта, и обращение к PROJECT_DIR роняло его
# под `set -u` (живой прогон 14.09.2026, после снятия умолчания с чужим путём).
WARDEN_HOME="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
HARNESS_SCRIPTS="$WARDEN_HOME/../../scripts"
[ -d "$HARNESS_SCRIPTS" ] || HARNESS_SCRIPTS="$WARDEN_HOME/../scripts"

usage() {
    cat <<'EOF'
session-warden.sh — сторож сессий. Без ключа — обход: ротация, толчки, присмотр за панелью (зовёт cron).

  --rotate-now [--owner]        сменить сессию сейчас; --owner — слово владельца, мимо ворот помощников
  --account-switch              владелец выбрал аккаунт: пройти обход и сменить сессию в тишине
  --kick                        отдать новой сессии пинок «подхвати работу»
  --досмотр-выхода <sid>        дождаться позднего выхода и поднять преемника
  --признак-диалога <сессия>    узнаётся ли на экране вопрос о фоновых задачах (только чтение)
  --признак-лимита <сессия>     узнаётся ли на экране лимит подписки (только чтение)
  --selftest                    самопроверка решений
  --help, -h                    эта справка
EOF
}
# До загрузки частей и конфига: опечатка в ключе не должна обернуться обходом с нажатиями в панель.
case "${1:-}" in
    ""|--rotate-now|--account-switch|--kick|--досмотр-выхода|--признак-диалога|--признак-лимита|--selftest) ;;
    --help|-h) usage; exit 0 ;;
    *) printf 'session-warden: незнакомый ключ «%s» — обхода не делаю\n\n' "$1" >&2; usage >&2; exit 2 ;;
esac

# ── доставка текста в панель агента ─────────────────────────────────────────
# Копия функции из scripts/tg-dispatcher.sh — оба скрипта самодостаточны
# (демон и сервис живут в разных каталогах и не имеют общей библиотеки).
# Улика 11.08.2026: `tmux send-keys -t сессия "$текст" Enter` теряет текст
# двумя способами. Без -l tmux разбирает аргумент как ИМЯ КЛАВИШИ, если оно
# совпало: пинок со словом «Enter» стал нажатием Enter, а «C-c» оборвал бы
# сессию агента. И одним вызовом финальный Enter теряется — TUI ещё разбирает
# вставку и нажатия не видит, текст остаётся в строке ввода непосланным.
# Переводы строки — в пробел: в TUI каждый \n это отправка.
# Нажатия в панель агента и признак «кто в панели» — ОБЩЕЙ дверью
# (scripts/lib/pane.sh). Эти семь строк лежали побайтово равной копией здесь и
# в диспетчере канала, а третьей копией стали бы у ежеминутного сторожа лимита;
# подключается ВЫШЕ самотеста, потому что самотест их и зовёт.
source "$HARNESS_SCRIPTS/lib/pane.sh"
source "$HARNESS_SCRIPTS/lib/say.sh"
source "$HARNESS_SCRIPTS/lib/agent_pane_log.sh"

# Функции сторожа — частями, scripts/lib/warden_*.sh; здесь — порядок обхода. Все части
# читаются до первого ожидания: ротация длится до 15 минут, и часть, прочитанная после
# него, могла бы прийти уже из новой версии харнеса, легшей посреди обхода.
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_signs.sh"
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_verdicts.sh"
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_agent.sh"

# ── `--признак-диалога <tmux-сессия>`: сверка признака с ЖИВЫМ экраном ──────
# Улика 11.09.2026: самотест был зелёным на ВЫДУМАННОМ образце экрана, а живой
# CLI печатает маркер «❯» вместо «>» — за ротацию 02:00 диалог не распознан ни
# разу, владелец вышел руками. Самотест ловит только то, что в него вписали;
# этот режим спрашивает настоящую панель и ничего в неё не шлёт.
# Проверка перед выкатом правок в распознавание:
#   tmux new-session -d -s проба claude … → задача в фоне → «/exit»
#   session-warden.sh --признак-диалога проба   → ждём «диалог: ДА»
if [ "${1:-}" = "--признак-диалога" ]; then
    PANE_SESSION="${2:-}"
    [ -n "$PANE_SESSION" ] || { echo "нужно имя tmux-сессии: $0 --признак-диалога <сессия>" >&2; exit 2; }
    tmux has-session -t "$PANE_SESSION" 2>/dev/null \
        || { echo "tmux-сессии «$PANE_SESSION» нет" >&2; exit 2; }
    SCREEN=$(tmux capture-pane -p -t "$PANE_SESSION" 2>/dev/null || true)
    if диалог_выхода_в "$SCREEN"; then
        echo "диалог: ДА"
        echo "подсвечено: $(подсвеченный_пункт_в "$SCREEN")"
        echo "номер пункта выхода: $(номер_пункта_выхода "$SCREEN")"
        echo "клавиши на 1-й попытке: $(клавиши_подтверждения 1)"
        exit 0
    fi
    echo "диалог: НЕТ"
    # Три признака порознь: по ним видно, какой именно не сошёлся, а не «просто нет».
    printf '%s\n' "$SCREEN" | grep -qE '^[[:space:]]*Background work is running[[:space:]]*$' \
        && echo "  заголовок: есть" || echo "  заголовок: НЕТ"
    printf '%s\n' "$SCREEN" | grep -qE "$RE_EXIT_ITEM" \
        && echo "  пункт выхода: есть" || echo "  пункт выхода: НЕТ"
    printf '%s\n' "$SCREEN" | grep -qE "$RE_CONFIRM_HINT" \
        && echo "  приглашение подтвердить: есть" || echo "  приглашение подтвердить: НЕТ"
    exit 1
fi

# ── `--признак-лимита <tmux-сессия>`: сверка признака лимита с ЖИВЫМ экраном ─
# Тот же урок, что и с диалогом выхода: признак по чужому экрану обязан быть
# проверяем на настоящем экране, иначе слепоту видно только по последствию.
if [ "${1:-}" = "--признак-лимита" ]; then
    PANE_SESSION="${2:-}"
    [ -n "$PANE_SESSION" ] || { echo "нужно имя tmux-сессии: $0 --признак-лимита <сессия>" >&2; exit 2; }
    tmux has-session -t "$PANE_SESSION" 2>/dev/null \
        || { echo "tmux-сессии «$PANE_SESSION» нет" >&2; exit 2; }
    SCREEN=$(tmux capture-pane -p -t "$PANE_SESSION" 2>/dev/null || true)
    if признак_лимита_в "$SCREEN"; then
        echo "лимит: ПОХОЖЕ ДА"
        echo "строка: $(строка_лимита_в "$SCREEN")"
        echo "ВНИМАНИЕ: это лишь половина признака — вторая половина (немота транскрипта) проверяется сторожем"
        exit 0
    fi
    echo "лимит: нет"
    exit 1
fi

if [ "${1:-}" = "--selftest" ]; then
    # shellcheck disable=SC1091
    source "$HARNESS_SCRIPTS/lib/warden_selftest.sh"
    # shellcheck disable=SC1091
    source "$HARNESS_SCRIPTS/lib/warden_selftest_rotation.sh"
fi

# Остальные части — после самотеста: до разреза эти функции определялись ниже него, и
# настоящий tg_send самотесту виден быть не должен.
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_channel.sh"
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_rotation_gate.sh"
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_successor.sh"
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_rotate.sh"
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/warden_nudges.sh"

# ── конфиги: два, оба обязательны, отказ внятный ────────────────────────────
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/config.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { echo "session-warden: нет $INSTALL_CONF — установка не завершена (01-SPEC §0), работать не с чем"; exit 1; }
[ -r "$HARNESS_CONF" ] || { echo "session-warden: нет $HARNESS_CONF — скопируйте harness/config/harness.conf в $(konf_koren)/ (01-SPEC этап 3)"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit

# Выбор модели — общей функцией из scripts/lib/models.sh: четыре копии одной
# функции разъезжаются при первой же правке (находка ревью кода 12.09.2026).
# shellcheck disable=SC1091
[ -r "$PROJECT_DIR/scripts/lib/models.sh" ] && source "$PROJECT_DIR/scripts/lib/models.sh"
# Метка «идёт выпуск» — для тишины скорости: пул тяжёлых прогонов при выпуске
# мест не даёт (scripts/lib/release_mark.sh). Путь — от самого сторожа, как у
# pane.sh: у стенда и копии в PROJECT_DIR библиотеки может не быть, а source
# мимо файла под set -e роняет весь обход.
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/release_mark.sh"
# shellcheck disable=SC1091
source "$HARNESS_SCRIPTS/lib/repeat_alarm.sh"
# Работа по подменённому конфигу — законна (смоук ротации), но обязана быть
# видна: тот же прогон с чужими порогами выглядит в журнале как штатный.
[ "$HARNESS_CONF" = "$(konf_koren)/harness.conf" ] || \
    say "ВНИМАНИЕ: конфиг ПОДМЕНЁН — $HARNESS_CONF (боевой: $(konf_koren)/harness.conf)"
: "${AGENT_USER:?в install.conf пуст AGENT_USER}" "${PROJECT_DIR:?в install.conf пуст PROJECT_DIR}"
: "${LOG_DIR:?пуст LOG_DIR}" "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}"
# Пороги с дефолтами: конфиг мог быть скопирован до появления этих ключей.
AGENT_START_CMD="${AGENT_START_CMD:-claude --dangerously-skip-permissions}"
AGENT_START_TIMEOUT_SEC="${AGENT_START_TIMEOUT_SEC:-120}"
# Выход агента раньше этого срока после ввода команды запуска — тревога с хвостом панели.
AGENT_EARLY_EXIT_SEC="${AGENT_EARLY_EXIT_SEC:-300}"
SERVICE_LOCKS_SUBDIR="${SERVICE_LOCKS_SUBDIR:-services}"
# Пороги присмотра за панелью — ЗДЕСЬ, после загрузки конфига. Стояли выше,
# и общий загрузчик (окружение старше файла) возвращал их ПОСЛЕ source: четыре
# ключа harness.conf стали мёртвыми данными, правка порога владельцем не
# действовала и молчала (ревью кода 12.09.2026, F1-gen-01).
AGENT_DEAD_MIN="${AGENT_DEAD_MIN:-15}"
AGENT_DEAD_RESPECT_ATTACHED="${AGENT_DEAD_RESPECT_ATTACHED:-1}"
AGENT_DEAD_COOLDOWN_MIN="${AGENT_DEAD_COOLDOWN_MIN:-120}"
AGENT_ATTACHED_IDLE_MIN="${AGENT_ATTACHED_IDLE_MIN:-10}"
TRAIN_STALL_MIN="${TRAIN_STALL_MIN:-20}"

# Ротация с преемником (спека ротация-ждёт-помощников, раздел 14). 1 — преемник
# поднимается сразу после передачи, старая смена дорабатывает помощников в
# переименованной tmux-сессии; 0 — прежний путь (ожидание помощников, «/clear»):
# старый код остаётся путём отката. ROTATE_FINISHING_MAX_MIN — срок, после которого
# старая без помощников и с молчащим транскриптом закрывается, чем бы ни кончился её
# ход; с живым помощником — только запись в журнал.
ROTATE_SUCCESSOR="${ROTATE_SUCCESSOR:-1}"
ROTATE_FINISHING_MAX_MIN="${ROTATE_FINISHING_MAX_MIN:-360}"
# Имя сессии оркестратора: обновить_роль подменяет TMUX_SESSION на время ротации
# роли, а флаг, хуки и юнит помнят только это имя.
ROTATION_MAIN_SESSION="${TMUX_SESSION:-agent}"



# Переезд копии на папку версии, убитый посреди замены файлов, возвращается сам: прежде остальных шагов —
# сторожа и хуки до возврата из двух версий сразу. Нечего досматривать — дверь выходит сразу; идёт живой
# переезд — её не пускает его замок. Фоном: досмотр длится до 10 минут.
if [ -z "${1:-}" ] && [ -d "$PROJECT_DIR/.harness" ] && [ -f "$PROJECT_DIR/scripts/switch-release.py" ]; then
    setsid nohup python3 "$PROJECT_DIR/scripts/switch-release.py" --досмотреть \
        >> "$LOG_DIR/update-watch.log" 2>&1 < /dev/null &
fi

# П-2 (ревью №2): делитель замера окна; ноль, пустота или не-число валили
# прогон делением на ноль без диагноза. Гейт до всякой работы: внятный красный,
# rc=1, метка heartbeat НЕ ставится.
if ! [[ "${CTX_WINDOW_TOKENS:-}" =~ ^[0-9]+$ ]] || [ "$CTX_WINDOW_TOKENS" -eq 0 ]; then
    say "CTX_WINDOW_TOKENS не задан или 0 — почини harness.conf (сейчас: '${CTX_WINDOW_TOKENS:-пусто}')"
    exit 1
fi

ROTATION_LOG="$LOG_DIR/rotation.jsonl"
mkdir -p "$LOG_DIR" "$HEARTBEAT_DIR"

# Флаг «ротация ждёт / идёт» лежит там же, где пауза владельца и очередь хука
# (PANEL_STATE_DIR, дверь стенда — HARNESS_PANEL_STATE): туда пишет и агент, и
# панель, а /var/lib/harness агенту закрыт. Хук очереди читает его через
# scripts/lib/rotation_flag.py и по нему кладёт новые запуски помощников в очередь.
ROTATION_STATE_DIR="${HARNESS_PANEL_STATE:-$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import config; print(config.panel_state_dir())' "$HARNESS_SCRIPTS/lib" 2>/dev/null || true)}"
ROTATION_FLAG="$ROTATION_STATE_DIR/rotation-waits-helpers.json"
FLAG_EXTRA=()

# Метка «меня запустили» — ответ на вопрос «cron бежит?», отдельный от метки
# успеха в конце файла. Улика 04–10.09.2026: ротация держит лок до 24 минут,
# все плановые прогоны это время выходят «лок занят» без метки, и sentinel
# 59 раз объявлял живой cron стоящим (ни в одном из 59 случаев cron не был
# неактивен) — с письмом владельцу «демоны присмотра стояли». Один признак
# отвечал на два вопроса и не различал их.
# Метку ставит ТОЛЬКО плановый прогон — тот, что зовёт cron, то есть без
# аргументов. Ручные вызовы (`--rotate-now` агента, `--kick`, `--досмотр-выхода`,
# самотест) и спасательный прогон sentinel её не трогают: иначе они гасят чужую
# тревогу — при вставшем cron уходящий агент своей же ротацией «доказывал» бы,
# что cron жив, и настоящая остановка присмотра осталась бы невидимой
# (ревью 10.09.2026, ops-15).
if [ "${SENTINEL_RESCUE:-0}" != 1 ] && [ -z "${1:-}" ]; then
    touch "$HEARTBEAT_DIR/session-warden.запуск"
fi

# ── `--rotate-now`: законный способ агента уйти со сменой ───────────────────
# Улика 11.08.2026, 22:51: окно доросло до 139%, сторож молчал (был подавлен
# антиповтором), и агент завершил себя сам командой в свою панель. Выход у
# него получился, смена — нет: поднимать преемника умеет только сторож.
# Теперь у агента есть вызов, который делает ОБА действия, — и уходить иначе
# незачем (голый выход отменяет сторож команд guard_bash).
#
# Отвязка обязательна: команду запускает уходящий агент, и его выход убил бы
# процесс, которому осталось поднять преемника, — та же потеря смены.
#
# Помощники живут внутри процесса claude: выход оборвал бы их. Поэтому ворота
# спрашиваются ДО отвязки — после неё уходящий агент ответа уже не увидит, а
# отложенную смену никто бы не объяснил. Слово владельца (`--owner`) ворот не
# спрашивает: потерять работу помощников — его решение.
ROTATE_OWNER_OVERRIDE=0
FORCE_ROTATE=0
ACCOUNT_ROTATION=0
ACCOUNT_EMERGENCY=0
ROTATION_ACCOUNT_LIMITED=0
# ── `--account-switch`: владелец выбрал аккаунт в боте (account-switch.py --хочу) ─
# Только толчок: отвязаться и пройти плановый разбор. Без ворот на входе и без
# принуждения — `--rotate-now` подал бы «/exit» без поручения передачи и оборвал бы
# помощников, а выбор владельца этого не отменяет. Смену заберёт раздел 5 через
# `account-switch.py --ждёт`, когда помощники закончат и передача написана.
if [ "${1:-}" = "--account-switch" ] && [ "${WARDEN_DETACHED:-0}" != 1 ]; then
    WARDEN_DETACHED=1 setsid nohup "$0" "$@" \
        >> "$LOG_DIR/session-warden.log" 2>&1 < /dev/null &
    echo "смена аккаунта: сторож запущен отдельным процессом, перейдёт в тишине."
    exit 0
fi
# Разбужен дверью (выбор владельца): плановый прогон может держать лок, и тогда
# выйти молча значило бы отложить переход до следующего cron. Метка живёт и у
# отвязанного процесса — доводом он получает тот же `--account-switch`.
WOKEN_BY_DOOR=0
if [ "${1:-}" = "--account-switch" ]; then WOKEN_BY_DOOR=1; fi
if [ "${1:-}" = "--rotate-now" ]; then
    FORCE_ROTATE=1
    [ "${2:-}" != "--owner" ] || ROTATE_OWNER_OVERRIDE=1
    if [ "${WARDEN_DETACHED:-0}" != 1 ]; then
        rotate_now_gate || exit 1
        WARDEN_DETACHED=1 setsid nohup "$0" "$@" \
            >> "$LOG_DIR/session-warden.log" 2>&1 < /dev/null &
        echo "ротация запущена отдельным процессом: завершение сессии + подъём преемника."
        echo "След — $LOG_DIR/session-warden.log и $ROTATION_LOG."
        exit 0
    fi
fi

# ── лок на весь прогон (Б-4е): ротация ждёт завершения до 15 минут, а cron
# стартует каждые 15 — без лока второй прогон продублирует команды в tmux.
# Каталог сервисных локов: ворота deploy_guard смотрят только $LOG_DIR/locks/.
SERVICE_LOCK_DIR="$LOG_DIR/locks/$SERVICE_LOCKS_SUBDIR"
mkdir -p "$SERVICE_LOCK_DIR"
exec 8>> "$SERVICE_LOCK_DIR/session-warden.lock"
# Досмотр позднего выхода живёт до получаса и лока НЕ берёт: он почти всё это
# время только смотрит, а держать лок значило бы остановить плановые прогоны
# на три цикла cron. Действует он одним вызовом start_agent, а тот идемпотентен
# («в панели уже claude — агент запущен без меня»).
LATE_WATCH=0
[ "${1:-}" = "--досмотр-выхода" ] && LATE_WATCH=1
# Плановый прогон уступает дорогу молча — через 15 минут придёт следующий.
# Запрошенная агентом ротация ЖДЁТ: уступить значило бы отказать молча, а
# агент уже считает, что уходит со сменой. Сам отказ разбирается ниже, когда
# определена доставка в канал, — молчаливым он не остаётся ни в одном случае.
LOCK_TAKEN=1
if [ "$LATE_WATCH" = 1 ]; then
    exec 8>&-
elif [ "$FORCE_ROTATE" = 1 ]; then
    flock -w "${ROTATE_LOCK_WAIT_SEC:-900}" 8 || LOCK_TAKEN=0
elif [ "$WOKEN_BY_DOOR" = 1 ]; then
    # Выбор владельца не уступает дорогу плановому прогону молча: ждёт лок. Держатель
    # выходит из ожидания хода, как только ключ смены в лимите (shift_key_limited),
    # поэтому 120 с хватает; не дождался — выбор заберёт плановый прогон.
    if ! flock -n 8; then
        say "разбужен дверью: лок занят плановым прогоном — жду лок до ${ACCOUNT_LOCK_WAIT_SEC:-120} с"
        flock -w "${ACCOUNT_LOCK_WAIT_SEC:-120}" 8 || LOCK_TAKEN=0
    fi
elif ! flock -n 8; then
    # Уступить дорогу СВОЕМУ прогону — норма. Но 12.08.2026 лок держал чужой
    # процесс (tmux-сервер, унаследовавший дескриптор), и сторож молча выходил
    # девять прогонов подряд: 40 минут мёртвого сторожа заметил человек, а не
    # харнес. Молчание в логе — не сигнал. Поэтому здесь проверяется, КТО
    # держит: свой — молчим, чужой — чиним и говорим владельцу.
    # fuser отдаёт ВСЕ pid одной строкой через пробелы; склеить их в одно
    # число — получить несуществующий процесс, пустое имя и молчаливый выход
    # по ветке «свой прогон». Поймано пробой 12.08.2026 (`flock` + `sleep`
    # дали два pid). Берём первый: любого из держателей довольно, чтобы
    # понять, наш он или чужой.
    # «|| true» обязателен: под `set -euo pipefail` пустой grep роняет ВЕСЬ
    # скрипт кодом 1, и ни одна строка ниже не печатается — сторож мёртв и
    # молчит. Пустой ответ fuser законен: держателя чужого пользователя он без
    # root не покажет ([[a-setting-ignored-in-silence]] — молчание не сигнал).
    HOLDER=$(fuser "$SERVICE_LOCK_DIR/session-warden.lock" 2>/dev/null | tr -s ' ' '\n' | grep -m1 '[0-9]' || true)
    HOLDER_CMD=$([ -n "$HOLDER" ] && ps -o comm= -p "$HOLDER" 2>/dev/null || echo "")
    # Пустой держатель — не «свой прогон», а «не разобрал». Разводим: свой
    # выход обычен, неразобранный говорит о себе в лог, иначе разница между
    # здоровой уступкой дороги и мёртвым сторожем видна только человеку.
    if [ -z "$HOLDER" ]; then
        say "лок session-warden занят, а держателя не видно (fuser молчит — обычно чужой пользователь) — выхожу без действий"
        exit 0
    fi
    case "$HOLDER_CMD" in
        ""|*bash*|*session-warden*)
            say "другой прогон session-warden ещё работает (лок занят, держит $HOLDER) — выхожу без действий"
            exit 0 ;;
    esac
    # Чужой держатель лока не отпустит его никогда — он не знает, что держит.
    # Лок пересоздаётся: flock живёт на inode, поэтому новый файл свободен, а
    # старый остаётся у держателя и никому не мешает.
    say "лок session-warden держит ЧУЖОЙ процесс $HOLDER ($HOLDER_CMD) — сторож был бы мёртв навсегда; пересоздаю лок"
    mv -f "$SERVICE_LOCK_DIR/session-warden.lock" \
          "$SERVICE_LOCK_DIR/session-warden.lock.занят-$HOLDER_CMD-$HOLDER" 2>/dev/null || true
    exec 8>> "$SERVICE_LOCK_DIR/session-warden.lock"
    flock -n 8 || { say "новый лок тоже занят — выхожу"; exit 1; }
    LOCK_RECREATED="$HOLDER ($HOLDER_CMD)"
fi

# Пересозданный лок — не мелочь механики: до этой минуты сторож не работал, а
# значит не работала и ротация. Владелец узнаёт об этом сразу, а не когда
# сессия дорастёт до автокомпакта.
if [ -n "${LOCK_RECREATED:-}" ]; then
    jlog "lock_recreated" "?" "лок держал чужой процесс $LOCK_RECREATED"
    tg_send "Сторож сессий был заблокирован: лок держал чужой процесс $LOCK_RECREATED (обычно tmux-сервер, унаследовавший дескриптор). Лок пересоздан, сторож снова работает. Ротация всё это время не срабатывала." --вид служебное || true
fi

if [ "${LOCK_TAKEN:-1}" = 0 ] && [ "$WOKEN_BY_DOOR" != 1 ] && ротация_в_ходу; then
    say "--rotate-now: смену уже ведёт другой прогон — просто выхожу, преемника поднимет он"
    jlog "rotate_already_running" "?" "лок держит идущая ротация — агент выходит, не мешая ей"
    # С преемником «/exit» не подаётся: идущий прогон сам поднимет новую сессию, а старая
    # доработает; свой «/exit» оборвал бы её помощников.
    [ "$ROTATE_SUCCESSOR" != 1 ] || exit 0
    agent_rotation_prompt "/exit" || {
        say "команда выхода в панель НЕ ушла — сессия остаётся, смена не состоится"
        tg_send "Смену ведёт сторож, но команда выхода не дошла до панели — сессия жива. Нужно вмешаться." --несмотря-на-лимит --вид авария || true
        exit 1
    }
    exit 0
fi

# Разбуженный дверью не дождался лока: переход довезёт плановый прогон, но
# сказать об этом надо в журнал, а не выйти молча.
if [ "${LOCK_TAKEN:-1}" = 0 ] && [ "$WOKEN_BY_DOOR" = 1 ]; then
    say "--account-switch: лок занят дольше ${ACCOUNT_LOCK_WAIT_SEC:-120}с — перехода сейчас не делаю, выбор владельца заберёт плановый прогон"
    jlog "account_switch_lock_busy" "?" "лок session-warden занят дольше ${ACCOUNT_LOCK_WAIT_SEC:-120}с — переход ждёт планового прогона"
    exit 1
fi

# Лок держит НЕ ротация, а обычный прогон сторожа — смены не будет вовсе.
# Отказ громкий: агент, попросивший смену, ответа уже не увидит — он уходит.
if [ "${LOCK_TAKEN:-1}" = 0 ]; then
    say "--rotate-now: лок занят дольше ${ROTATE_LOCK_WAIT_SEC:-900}с — ротацию не выполняю"
    jlog "rotate_lock_busy" "?" "лок session-warden занят дольше ${ROTATE_LOCK_WAIT_SEC:-900}с"
    tg_send "Агент попросил ротацию, но сторож был занят другим прогоном дольше $(( ${ROTATE_LOCK_WAIT_SEC:-900} / 60 )) мин — смена не состоялась. Сессия работает дальше." --вид авария || true
    exit 1
fi

# Разбудить свежеподнятую сессию: поднять ПРОЦЕСС — не то же, что вернуть
# РАБОТУ. Улика владельца 11.08.2026: «сессия перезагрузилась, но автозапуска
# не произошло» — claude поднимался и молча ждал у пустого приглашения, потому
# что никто ему ничего не говорил. Проверка приёма после ротации идёт
# ОТДЕЛЬНЫМ headless-вызовом и живой панели не касается.
KICK_STAMP="${KICK_STAMP:-${LOG_DIR}/kick.stamp}"

# `--kick`: отдать пинок «подхвати работу» и выйти. Нужен тому, кто поднял
# агента не через сторожа — прежде всего юниту после перезагрузки сервера:
# сессия там встаёт сама, но у ПУСТОГО приглашения, и работа не начинается,
# пока владелец не напишет первым. Механика пинка живёт в одном месте — выше.
if [ "${1:-}" = "--kick" ]; then
    подхватить_работу && exit 0 || exit 1
fi

if [ "$LATE_WATCH" = 1 ]; then
    gone_session="${2:-?}"
    watch_limit="${LATE_EXIT_WATCH_SEC:-1800}"
    watched=0
    say "досмотр позднего выхода сессии $gone_session: смотрю до ${watch_limit}с, шаг 20с"
    while [ "$watched" -lt "$watch_limit" ]; do
        sleep 20; watched=$((watched + 20))
        агента_нет || continue
        say "агент ушёл на ${watched}с после сдачи ротации — поднимаю преемника"
        jlog "late_exit_caught" "$gone_session" "выход случился через ${watched}с после сдачи ротации — дозор поднимает преемника"
        if start_agent; then
            jlog "agent_restarted" "$gone_session" "агент поднят дозором позднего выхода"
            подхватить_работу || say "преемник поднят, но пинок не дошёл"
            tg_send "Отбой по тревоге о ротации: сессия закрылась с задержкой (через $((watched / 60)) мин после моей сдачи), преемник поднят дозором и работу подхватил. Вмешиваться не нужно." --вид авария \
                || say "и отбой не ушёл"
            exit 0
        fi
        jlog "restart_failed" "$gone_session" "дозор позднего выхода: агент не поднялся"
        tg_send "Сессия закрылась после ротации, но преемник не поднялся: в tmux '$TMUX_SESSION' команда «$AGENT_START_CMD» не дала claude. Нужны ваши руки: sudo -u $AGENT_USER -H systemctl restart harness-agent" --вид авария \
            || say "и сигнал не ушёл"
        exit 1
    done
    say "досмотр окончен: сессия $gone_session жива и через $((watch_limit / 60)) мин — дозор снимаю, дальше владелец"
    jlog "late_exit_watch_end" "$gone_session" "за ${watch_limit}с выход так и не случился — дозор снят"
    exit 0
fi

# Каждый прогон подтверждает: сессия агента переживёт его выход. Свойство,
# которое держится только моментом создания, теряется на сессии, поднятой
# кем-то ещё (юнитом, владельцем руками) — а платит за это владелец, которого
# выбрасывает из tmux в момент ротации.
беречь_сессию
check_two_agents || true

# ── 1. Найти транскрипт текущей сессии ЭТОГО проекта ────────────────────────
# Claude Code пишет JSONL-транскрипты в ~/.claude/projects/<кодир-путь>/<uuid>.jsonl,
# где <кодир-путь> — PROJECT_DIR с заменой «/» на «-». Свежайший файл берём
# СТРОГО из каталога этого проекта (Б-4д): «свежайший вообще» подсовывал
# крошечный JSONL headless-прогона чужого каталога, и замер окна врал.
PROJECTS_DIR="${CLAUDE_PROJECTS_DIR:-/home/$AGENT_USER/.claude/projects}"
PROJECT_TRANSCRIPTS=""
# Второй кандидат — на случай кодирования «все не-алфавитно-цифровые → -»
# (так кодируют свежие версии Claude Code; точки и подчёркивания тоже в дефис).
for enc in "${PROJECT_DIR//\//-}" "$(printf '%s' "$PROJECT_DIR" | sed 's/[^a-zA-Z0-9]/-/g')"; do
    if [ -d "$PROJECTS_DIR/$enc" ]; then PROJECT_TRANSCRIPTS="$PROJECTS_DIR/$enc"; break; fi
done
# Раньше ветки доработки: та закрывает окна, а вопрос держит «/exit» и бывает без флага доработки.
finishing_question_step
# До ротации и пинков: открытый вопрос закрывает и «/exit», и любой текст в окно.
main_question_step
# Ветка доработки идёт каждым прогоном и на паузе, ДО выбора транскрипта: у неё свой
# транскрипт (по sid флага), а закрытая ею сессия меняет и сам выбор ниже.
ветка_доработки
TRANSCRIPT=""
# Пока жива дорабатывающая, замер окна и смена — преемник: её журнал свежее, но окно,
# компакты и помощники для ротации считаются у той, что берёт задачи (спека 14.3 п. 5).
FINISHING_SID=""
[ "$(rotation_flag_read этап)" != дорабатывает ] || FINISHING_SID=$(rotation_flag_read сессия)
[ -z "$PROJECT_TRANSCRIPTS" ] || TRANSCRIPT=$(find "$PROJECT_TRANSCRIPTS" -mindepth 1 -maxdepth 1 -name '*.jsonl' -type f -printf '%T@ %p\n' 2>/dev/null \
             | { if [ -n "$FINISHING_SID" ]; then grep -vF "/$FINISHING_SID.jsonl"; else cat; fi; } \
             | sort -nr | head -1 | cut -d' ' -f2- || true)
if [ -z "$TRANSCRIPT" ]; then
    # «Нет транскриптов» — не повод молчать: на свежей установке при мёртвой
    # панели некому и нечем поднять агента, кроме этого прогона. Живость панели
    # проверяется ДО поиска транскриптов; без них остальные шаги (окно, компакты,
    # ротация) смысла не имеют.
    say "транскриптов проекта $PROJECT_DIR в $PROJECTS_DIR нет — сессий ещё не было; панель проверяю"
    WARDEN_RC=0
    OWNER_WAITING=0
    panel_watch
    [ "$WARDEN_RC" != 0 ] || touch "$HEARTBEAT_DIR/session-warden"
    exit "$WARDEN_RC"
fi
# Реестр Claude называет сессию агента точно; свежесть файла — только когда реестр
# молчит или у его sid нет транскрипта.
REGISTRY_SID=$(agent_proc session-of-tmux "$ROTATION_MAIN_SESSION" 2>/dev/null || true)
if [ -n "$REGISTRY_SID" ] && [ -f "$PROJECT_TRANSCRIPTS/$REGISTRY_SID.jsonl" ]; then
    TRANSCRIPT="$PROJECT_TRANSCRIPTS/$REGISTRY_SID.jsonl"
else
    REGISTRY_SID=""
fi
SESSION_ID=$(basename "$TRANSCRIPT" .jsonl)
# Смена — не обязательно самый свежий файл: судья работы и принадлежность флага
# ротации считаются по транскрипту СМЕНЫ; замер окна остаётся на свежайшем.
SHIFT_TRANSCRIPT=$(shift_transcript_in "$PROJECT_TRANSCRIPTS" "$FINISHING_SID")
[ -z "$REGISTRY_SID" ] || SHIFT_TRANSCRIPT="$TRANSCRIPT"
SHIFT_SESSION_ID=$(basename "${SHIFT_TRANSCRIPT:-$TRANSCRIPT}" .jsonl)

# ── 2. Оценить заполнение окна ──────────────────────────────────────────────
# Замер один и точный — usage последнего ответа модели (см. окно_в_токенах).
# Не удалось померить — ротации по окну нет: сессию стоимостью в контекст не
# меняют по догадке. Переполнение при этом не пропущено, его ловит второй,
# независимый триггер — счётчик компактов ниже (компакт случится сам, и его
# запишет хук PreCompact).
CTX_TOKENS=$(окно_в_токенах "$TRANSCRIPT")
if [ -n "$CTX_TOKENS" ]; then
    FILL_PCT=$(( CTX_TOKENS * 100 / CTX_WINDOW_TOKENS ))
    say "сессия $SESSION_ID: контекст $((CTX_TOKENS / 1000))k токенов = ${FILL_PCT}% окна (порог ${CTX_ROTATE_PCT}%)"
else
    FILL_PCT=-1
    say "сессия $SESSION_ID: замера в последних $(( ${CTX_TAIL_BYTES:-2000000} / 1024 )) КБ транскрипта нет (файл $(( $(stat -c '%s' "$TRANSCRIPT") / 1024 )) КБ) — окно не измерено, по нему не ротирую"
fi

# ── 3. Счёт компактов этой сессии ───────────────────────────────────────────
# События pre_compact пишет хук PreCompact в rotation.jsonl; здесь только счёт.
COMPACTS=0
if [ -f "$ROTATION_LOG" ]; then
    COMPACTS=$(grep -c "\"event\":\"pre_compact\".*\"session\":\"$SESSION_ID\"" "$ROTATION_LOG" || true)
fi
say "компактов за сессию: $COMPACTS (потолок $MAX_COMPACTS)"

# ── 4. Свежесть handover ────────────────────────────────────────────────────
# Не триггер сам по себе, но при ротации владелец должен знать, что передача
# устарела: новая сессия встанет на старый след. Вердикт — ЕДИНЫМ источником
# scripts/handover-check.sh (В-5), не собственной inline-копией проверки.
HANDOVER_NOTE=""
HANDOVER_CHECK="$PROJECT_DIR/scripts/handover-check.sh"
if [ -x "$HANDOVER_CHECK" ]; then
    HC_RC=0; HC_OUT=$("$HANDOVER_CHECK" 2>/dev/null) || HC_RC=$?
    if [ "$HC_RC" -eq 1 ]; then
        HANDOVER_NOTE="ВНИМАНИЕ: $HC_OUT"
        say "$HANDOVER_NOTE"
    else
        say "${HC_OUT:-handover-check: вердикта нет (rc=$HC_RC)}"
    fi
else
    say "scripts/handover-check.sh не найден или не исполняем — свежесть передачи не проверена"
fi

# ── 5. Решение о ротации ────────────────────────────────────────────────────
# -ge, не -gt (Б-4г): обещано «больше одного компакта подряд запрещено» —
# достигнутый потолок MAX_COMPACTS уже означает ротацию.
NEED_ROTATE=0; REASON=""
# Причина — слово из закрытого списка (контекст|компакт|обновление|needrestart|аккаунт|
# каталог|агент|владелец), слова остаются в REASON (спека 14.15); роль — данные.
ROTATE_CAUSE=""; REQ_TMUX=""; REQ_ROLE=""
agent_cwd_wrong || true   # заполняет AGENT_CWD; он же ведёт ротацию на тяжёлый путь
WRONG_CWD_MARK="$LOG_DIR/agent-wrong-cwd.rotated"
CWD_ROTATION=0
[ -n "$AGENT_CWD" ] || rm -f "$WRONG_CWD_MARK"
if [ "$FORCE_ROTATE" = 1 ]; then
    # Ротацию запросил сам агент (`--rotate-now`). Пороги и антиповтор — про
    # то, когда сторож решает САМ; здесь решение уже принято, и подавить его
    # значило бы вернуть агента к единственному оставшемуся способу уйти —
    # выходу без смены (улика 11.08.2026, 22:51: вышел сам, преемника нет).
    NEED_ROTATE=1; REASON="ротацию запросил агент (--rotate-now)"
    ROTATE_CAUSE=агент; [ "$ROTATE_OWNER_OVERRIDE" != 1 ] || ROTATE_CAUSE=владелец
elif [ -n "$AGENT_CWD" ] && [ -e "$WRONG_CWD_MARK" ]; then
    # Ротация по этой причине уже была, а каталог прежний: вторая такая же
    # ничего не изменит и пойдёт по кругу. Говорим владельцу, не вращаем.
    say "агент всё ещё запущен не из $PROJECT_DIR (из $AGENT_CWD) после ротации — вторую не делаю, говорю владельцу"
    alarm_once agent-wrong-cwd-still "Агент и после перезапуска запущен не из $PROJECT_DIR, а из $AGENT_CWD: CLAUDE.md, память и скилы проекта не загружены. Повторно не перезапускаю — нужны ваши руки: закройте агента в панели (/exit) и выполните bash $PROJECT_DIR/scripts/start-agent.sh --в-панель" session-warden:wrong-cwd
elif [ -n "$AGENT_CWD" ]; then
    # Сессия без CLAUDE.md, памяти и скилов проекта: чинится только новой
    # сессией, запущенной из PROJECT_DIR (start_agent входит туда сам).
    NEED_ROTATE=1; CWD_ROTATION=1; REASON="агент запущен не из $PROJECT_DIR, а из $AGENT_CWD"; ROTATE_CAUSE=каталог
    : > "$WRONG_CWD_MARK"
    alarm_once agent-wrong-cwd "Агент запущен не из $PROJECT_DIR, а из $AGENT_CWD: CLAUDE.md, память и скилы проекта не загружены. Перезапускаю смену в верном каталоге." session-warden:wrong-cwd
elif [ "$COMPACTS" -gt 0 ] && [ "$COMPACTS" -ge "$MAX_COMPACTS" ]; then
    NEED_ROTATE=1; REASON="компактов $COMPACTS ≥ потолка $MAX_COMPACTS"; ROTATE_CAUSE=компакт
elif [ "$FILL_PCT" -ge "$CTX_ROTATE_PCT" ]; then
    NEED_ROTATE=1; REASON="окно ≈${FILL_PCT}% ≥ ${CTX_ROTATE_PCT}%"; ROTATE_CAUSE=контекст
fi

# Выбор аккаунта владельцем: дверь отвечает 0 + цель (ротировать), 3 (процесс уже на
# цели — только итог), 1 (выбора нет). Пороги выше решают, когда сторож меняет сессию
# САМ; выбор владельца — отдельная причина, и решение о ней принимает дверь.
ACCOUNT_WAIT_RC=0
ACCOUNT_TARGET=$(python3 "$HARNESS_SCRIPTS/account-switch.py" --ждёт 2>/dev/null) || ACCOUNT_WAIT_RC=$?
case "$(выбор_по_ждёт "$ACCOUNT_WAIT_RC")" in
    ротировать)
        ACCOUNT_ROTATION=1
        # Откат ли это — спрашиваем, только если правило включено (дверь ротации учтёт свежесть смены).
        if [ "${ACCOUNT_ROLLBACK_FRESH_MIN:-15}" -gt 0 ]; then
            ACCOUNT_ROLLBACK=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import accounts; print(1 if ((accounts.состояние() or {}).get("переключение") or {}).get("откат") else 0)' \
                "$HARNESS_SCRIPTS/lib" 2>/dev/null) || ACCOUNT_ROLLBACK=0
        fi
        # Причина автоперехода — слова самого перехода («<аккаунт> в лимите до …»): выбор владельца здесь ни при чём.
        ACCOUNT_WHY=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import accounts; п = (accounts.состояние() or {}).get("переключение") or {}; print("автопереход: " + п.get("причина", "") if п.get("авто") else "")' \
            "$HARNESS_SCRIPTS/lib" 2>/dev/null) || ACCOUNT_WHY=""
        [ "$NEED_ROTATE" = 1 ] || { NEED_ROTATE=1; REASON="${ACCOUNT_WHY:-владелец выбрал аккаунт $ACCOUNT_TARGET}"; }
        # Аварийная ручка владельца (account-switch.py --аварийно): смена может висеть на вопросе
        # Claude Code или стоять без оплаты — передачи от неё не дождаться. Слово владельца, как
        # у `--rotate-now --owner`: мимо паузы, антиповтора и ворот помощников; передачу снимает слепок.
        ACCOUNT_EMERGENCY=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import accounts; print(1 if ((accounts.состояние() or {}).get("переключение") or {}).get("аварийно") else 0)' \
            "$HARNESS_SCRIPTS/lib" 2>/dev/null) || ACCOUNT_EMERGENCY=0
        if [ "$ACCOUNT_EMERGENCY" = 1 ]; then
            FORCE_ROTATE=1; ROTATE_OWNER_OVERRIDE=1
            REASON="аварийный переход владельца на $ACCOUNT_TARGET — без передачи дел, передача снята слепком"
        fi
        # Ключ входа читается только при старте процесса: причина — аккаунт, чем бы ни совпала ротация.
        ROTATE_CAUSE=аккаунт ;;
    итог)
        say "выбор аккаунта: ротация не нужна (код $ACCOUNT_WAIT_RC) — подтверждаю итог без неё"
        python3 "$HARNESS_SCRIPTS/account-switch.py" --итог || say "итог смены аккаунта: код $?" ;;
esac

# Заявка ротации (спека 14.15): её ставят те, кто не ведёт ротацию сам — обновление
# харнеса, признаки CLI и needrestart. Живая заявка — NEED_ROTATE с её причиной, ролью
# и tmux; исполненная ротация снимает заявку (обновить_роль). Заявка — не этап флага:
# блокера скорости не даёт и новых задач не останавливает до начала передачи.
if [ "$ROTATE_SUCCESSOR" = 1 ] && [ "$NEED_ROTATE" != 1 ]; then
    REQ_JSON=$(python3 "$HARNESS_SCRIPTS/lib/rotation_flag.py" --request-state 2>/dev/null) || REQ_JSON=""
    if [ -n "$REQ_JSON" ]; then
        ROTATE_CAUSE=$(jq -r '.["причина"] // empty' <<<"$REQ_JSON" 2>/dev/null || true)
        REQ_TMUX=$(jq -r '.tmux // empty' <<<"$REQ_JSON" 2>/dev/null || true)
        REQ_ROLE=$(jq -r '.["роль"] // empty' <<<"$REQ_JSON" 2>/dev/null || true)
        REQ_DETAIL=$(jq -r '.["подробно"] // empty' <<<"$REQ_JSON" 2>/dev/null || true)
        if [ -n "$ROTATE_CAUSE" ]; then
            NEED_ROTATE=1; REASON="заявка ротации: $ROTATE_CAUSE${REQ_DETAIL:+ ($REQ_DETAIL)}"
        fi
    fi
fi

if работа_на_паузе; then WORK_PAUSED=1; else WORK_PAUSED=0; fi

меню_бота_сверить
ROTATE_SUPPRESSED=0

# Флаг «ротация ждёт / идёт». Флаг ушедшей смены снимается любым прогоном:
# падение или перезапуск руками обходят все прочие пути снятия. Флаг своей
# смены — это назревшая ротация: окно могло не дотянуть до порога, а помощники
# уже закончили. Принуждённый (`--rotate-now` при помощниках) доводится как
# принудительный — мимо антиповтора и паузы, как и сам явный вызов.
ROTATION_WAITED_AT=$(date +%s); ROTATION_WAITED_SEC=0; ROTATION_HELD=0
[ "$ROTATE_OWNER_OVERRIDE" != 1 ] || jlog "rotate_owner_override" "$SESSION_ID" "слово владельца: ворота помощников не спрашиваются"
if [ -e "$ROTATION_FLAG" ]; then
    FLAG_SESSION=$(rotation_flag_read сессия)
    if [ "$(rotation_flag_read этап)" = дорабатывает ]; then
        # Флаг дорабатывающей ведёт ветка доработки; сессия в нём — старая смена, и
        # «чужая сессия» здесь норма, а не ушедшая смена (спека 14.3 п. 8).
        :
    elif [ -n "$FLAG_SESSION" ] && [ "$FLAG_SESSION" != "$SHIFT_SESSION_ID" ]; then
        rotation_flag_clear "флаг ушедшей смены $FLAG_SESSION"
    else
        [ "$NEED_ROTATE" = 1 ] || { NEED_ROTATE=1; REASON="$(rotation_flag_read причина) (ротация ждала помощников)"; ROTATE_CAUSE=$(причина_слово "$(rotation_flag_read причина)"); }
        [ "$(rotation_flag_read принуждена)" != 1 ] || FORCE_ROTATE=1
        ROTATION_WAITED_SEC=$(rotation_waited_sec "$(rotation_flag_read ждали_сек)" \
            "$(rotation_flag_read проверено)" "$ROTATION_WAITED_AT" "$WORK_PAUSED")
    fi
fi
if [ "$NEED_ROTATE" = 1 ] && [ "$FORCE_ROTATE" != 1 ] && [ "$WORK_PAUSED" = 1 ]; then
    PAUSE_STATE_DIR="${HARNESS_PANEL_STATE:-$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import config; print(config.panel_state_dir())' "$HARNESS_SCRIPTS/lib" 2>/dev/null)}"
    if [ -n "$PAUSE_STATE_DIR" ] && [ ! -e "$PAUSE_STATE_DIR/пауза-сказано-ротация" ]; then
        : > "$PAUSE_STATE_DIR/пауза-сказано-ротация" 2>/dev/null \
            && say "ротация отложена: пауза владельца ($REASON)"
    fi
    NEED_ROTATE=0; ROTATE_SUPPRESSED=1
fi

# Помощников считает один судья, и считает ДО решения: ротация при идущих
# помощниках не начинается. Результат не глотается — отказ ворот гасит ротацию
# (антиповтор и дверь передачи ниже спрашиваются только у разрешённой).
judge_work
# Одна дорабатывающая за раз: новая ротация ждёт её закрытия (спека 14.5). Потолок
# скорости это не трогает — этап «дорабатывает» не блокер.
if [ "$NEED_ROTATE" = 1 ] && [ "$ROTATE_SUCCESSOR" = 1 ] && [ "$(rotation_flag_read этап)" = дорабатывает ]; then
    if [ "$ACCOUNT_ROTATION" = 1 ]; then
        доработку_прервать "$REASON"
    else
        say "ротация ТРЕБУЕТСЯ ($REASON), но ждёт закрытия дорабатывающей '$(rotation_flag_read tmux)'"
        NEED_ROTATE=0; ROTATE_SUPPRESSED=1
    fi
fi
if [ "$NEED_ROTATE" = 1 ] && [ "$ROTATE_SUCCESSOR" != 1 ]; then
    if ! rotation_helpers_gate; then
        NEED_ROTATE=0; ROTATE_SUPPRESSED=1; ROTATION_HELD=1
        rotation_hold_effects
    fi
fi

# Защита от спама — РАЗДЕЛЬНО по видам события. Анонс владельцу (semi) и
# поданная в панель команда (full) — разные вещи: первый ждёт чужого решения,
# вторая уже исполняется. Пока оба писались событием rotate_command, анонс,
# на который владелец не ответил, давил ротацию весь ROTATE_COOLDOWN_MIN.
# Улика 11.08.2026: анонс 22:20 → «повтор не подаю» в 22:30 и 22:40 при окне
# 97% и 114% → контекст переполнился и ушёл в автосжатие, то есть ровно в то,
# что ротация обязана предотвращать. Поэтому и окно у анонса своё, короткое:
# неотвеченный вопрос стоит владельцу одного сообщения, а молчание сторожа —
# потерянной сессии.
if [ "$NEED_ROTATE" = 1 ] && [ "$FORCE_ROTATE" != 1 ] && [ "$ACCOUNT_ROTATION" != 1 ]; then
    read -r VERDICT LAST_EVENT AGE_MIN GAP_MIN <<<"$(подавить_ротацию \
        "$ROTATION_LOG" "$SESSION_ID" "${ROTATE_NEEDS_OWNER:-0}" "$(date +%s)")"
    if [ "$VERDICT" = "да" ]; then
        # Формулировка честная: ротация ТРЕБУЕТСЯ, просто подавлена. Раньше
        # следом печаталось «ротация не требуется» — прибор врал тому, кто
        # придёт читать журнал после отказа.
        say "ротация ТРЕБУЕТСЯ ($REASON), но подавлена антиповтором: $LAST_EVENT был ${AGE_MIN} мин назад (< ${GAP_MIN}); повтор через $(( GAP_MIN - AGE_MIN )) мин"
        NEED_ROTATE=0; ROTATE_SUPPRESSED=1
    fi
fi

# Метка живости: хук считает флаг протухшим, если его не трогали
# ROTATE_FLAG_STALE_MIN. Сторож переписывает его на каждом прогоне, и на паузе.
if [ "$NEED_ROTATE" != 1 ] && [ "$ROTATION_HELD" != 1 ] && [ -e "$ROTATION_FLAG" ] \
   && [ "$(rotation_flag_read этап)" != дорабатывает ]; then
    rotation_flag_put "$(rotation_flag_read этап)" "$JUDGE_HELPERS" "$ROTATION_WAITED_SEC"
fi

# Каждая ветка обязана оставить след — ненадёжную механику не глотаем молча.
WARDEN_RC=0
# Один толчок tmux за проход: флаг ставят двери pane.sh, ветка 6д смотрит его последней.
TMUX_KICKED=0
if [ "$NEED_ROTATE" = 1 ]; then
    # Ротация — механика харнеса, не решение владельца: она ничего не теряет
    # и ничего не выкатывает, она лишь меняет сессию. Раньше её судьбу решал
    # общий ключ AUTONOMY, и в semi владелец получал «скомандуйте агенту
    # завершение» — харнес перекладывал на него свою работу (улика 11.08.2026).
    # Развилки полуавтомата (выкат, необратимое) живут отдельно и этим ключом
    # не затрагиваются.
    if [ "${ROTATE_NEEDS_OWNER:-0}" = 1 ] && [ "$FORCE_ROTATE" != 1 ]; then
        say "нужна ротация: $REASON (ROTATE_NEEDS_OWNER=1 — спрашиваю владельца)"
        rotate_semi || WARDEN_RC=1
    else
        say "нужна ротация: $REASON — выполняю сам (ROTATE_NEEDS_OWNER=0)"
        if [ "$ROTATE_SUCCESSOR" = 1 ]; then
            # Преемник сразу: помощники ротацию не держат (спека 14.4, 14.15). Флаг «идёт»,
            # заявка и весь путь — в обновить_роль; причина и роль — данные.
            ROTATE_RC=0
            обновить_роль "${REQ_TMUX:-$TMUX_SESSION}" "${REQ_ROLE:-оркестратор}" "${ROTATE_CAUSE:-контекст}" || ROTATE_RC=$?
            [ "$ROTATE_RC" = 0 ] || [ "$ROTATE_RC" = 2 ] || WARDEN_RC=1
        else
            # С этой секунды хук кладёт новые запуски помощников в очередь: помощник,
            # запущенный под коммит регламента, оборвался бы выходом так же.
            rotation_flag_put идёт "$JUDGE_HELPERS" "$ROTATION_WAITED_SEC" "$FORCE_ROTATE"
            jlog "rotation_flag_set" "$SHIFT_SESSION_ID" "этап идёт: помощников $JUDGE_HELPERS, ждали ${ROTATION_WAITED_SEC}с"
            # Признаки для выбора пути собираются здесь, решение принимает чистая
            # функция способ_ротации (её 8 путей проверяются самотестом без tmux).
            HOOKS_CHANGED=0
            for f in "$PROJECT_DIR/.claude/settings.json" "$PROJECT_DIR/scripts/hooks"/*; do
                [ -e "$f" ] || continue
                [ "$f" -nt "$TRANSCRIPT" ] && { HOOKS_CHANGED=1; break; }
            done
            VERSION_CHANGED=$(version_changed "$HEARTBEAT_DIR/.полный-перезапуск")
            # Имя с точки: это метка СОБЫТИЯ (когда в последний раз перезапускали
            # смену целиком), а не отметка живого демона. Обходы меток берут «*»
            # и скрытые файлы пропускают — иначе она попадает в список сторожей и
            # «устаревает», не имея никакого периода (владелец 13.09.2026 увидел
            # её в панели среди протухших).
            FULL_STAMP="$HEARTBEAT_DIR/.полный-перезапуск"
            if [ -f "$FULL_STAMP" ]; then
                HOURS_SINCE_FULL=$(( ( $(date +%s) - $(stat -c '%Y' "$FULL_STAMP") ) / 3600 ))
            else
                # Метки нет — процесс живёт с раскладки или дольше суток: тяжёлый путь.
                HOURS_SINCE_FULL=999
            fi
            # Каталог claude меняет только перезапуск процесса, не «/clear».
            [ -z "$AGENT_CWD" ] || HOURS_SINCE_FULL=999
            MODE=$(способ_ротации "$HOOKS_CHANGED" "$VERSION_CHANGED" "$HOURS_SINCE_FULL" \
                                    "${FULL_RESTART_MAX_HOURS:-24}" 0 "$FORCE_ROTATE" "$(reboot_would_fit)" "$ACCOUNT_ROTATION")
            say "способ смены: $MODE (хуки=$HOOKS_CHANGED версия=$VERSION_CHANGED часов_с_полного=$HOURS_SINCE_FULL принудительно=$FORCE_ROTATE)"
            if [ "$MODE" = clear ]; then
                # Страховка: быстрый путь не удался — тяжёлый доводит смену до конца.
                # Но код 2 — это НЕ неудача, а ЗАПРЕТ (передачи нет): подхватывать
                # его тяжёлым путём значит разрушить контекст другой рукой.
                ROTATE_RC=0; rotate_clear || ROTATE_RC=$?
                if [ "$ROTATE_RC" = 2 ]; then
                    say "ротация запрещена дверью — тяжёлый путь тоже не идёт"
                elif [ "$ROTATE_RC" != 0 ]; then
                    say "быстрый путь не удался — перехожу на полный перезапуск"
                    ROTATE_RC=0; rotate_full || ROTATE_RC=$?
                    [ "$ROTATE_RC" = 0 ] || [ "$ROTATE_RC" = 2 ] || WARDEN_RC=1
                fi
            else
                ROTATE_RC=0; rotate_full || ROTATE_RC=$?
                [ "$ROTATE_RC" = 0 ] || [ "$ROTATE_RC" = 2 ] || WARDEN_RC=1
            fi
        fi
        # Переход подтверждает только процесс на новом ключе: итог судит дверь.
        if [ "$ACCOUNT_ROTATION" = 1 ] && [ "$ROTATE_RC" = 0 ]; then
            python3 "$HARNESS_SCRIPTS/account-switch.py" --итог --после-ротации --остановлено "${ACCOUNT_STOPPED_HELPERS:-0}" \
                || say "итог смены аккаунта: код $?"
        fi
    fi
elif [ "$ROTATE_SUPPRESSED" != 1 ]; then
    say "ротация не требуется"
fi
# Ротация шла, а флаг остался: сессия не сменилась (отказ двери, неудача), и
# держать запуски помощников незачем. Успешные пути сняли его сами.
# Флаг «дорабатывает» — не отказ: он принадлежит успешной ротации с преемником.
[ "$NEED_ROTATE" != 1 ] || [ "$(rotation_flag_read этап)" = дорабатывает ] || rotation_flag_clear "ротация не состоялась, смена остаётся"
rotation_queue_rescue
[ "$NEED_ROTATE" != 1 ] || [ "${ROTATE_RC:-1}" != 0 ] || shift_leftover_sweep

# ── Пауза владельца: присмотр молчит ────────────────────────────────────────
# Владелец 14.09.2026: «Чтобы я остановил работу и больше лишней активности в
# виде сторожа которой тебя пинает больше не было». Пауза гасит ветки, которые
# ПОДГОНЯЮТ: тишину, лимит-немоту и пульс отчётности. Ветку входящих она
# не гасит, но толчок о сообщении идёт дверью pane_kick_owner, и та на паузе
# отказывает: файл ждёт во входящих, смену не будят. Диспетчер на паузе
# обычное сообщение ДЕРЖИТ, снимает паузу только команда resume («продолжай»).
# Ротацию по порогам пауза тоже гасит (раздел 5, определение паузы там же):
# «если пауза то пауза». Явный --rotate-now паузой не гасится.
if [ "$WORK_PAUSED" = 1 ]; then
    say "работа на паузе по решению владельца: тишину, лимит и пульс не трогаю"
    # Запрос, отправленный до паузы, после неё ответа не ждёт: старая метка дала
    # бы владельцу «не ответила N мин», где N — часы паузы.
    rm -f "$LOG_DIR/pulse.kick" "$LOG_DIR/stall.kick" "$LOG_DIR/stall.replied"
fi

limit_active
access_refused

# Проба личности по событию: на каждом обходе, но модель зовёт только при смене
# ключа и не чаще 4 раз в сутки. На паузе владельца модель не зовём.
[ "$WORK_PAUSED" = 1 ] || self_prompt_live_check

# Отметка хука «смена без личности» → сигнал; снятая отметка → снятие сигнала.
# Дешёвое чтение файла, поэтому и на паузе владельца.
shift_self_mark_check

# ── 5б. Поезд стоит — толчок смене раньше «работы не видно» ────────────────
# Поезд выпусков — первая цель стратегии: стоящий поезд важнее чужой задачи из
# очереди, поэтому этот толчок глушит пинок тишины на том же обходе.
TRAIN_KICKED=0
TRAIN_TOLD="$LOG_DIR/train-stall.told"
if [ "$WORK_PAUSED" != 1 ]; then
    TRAIN_TOLD_AGE=""
    [ -f "$TRAIN_TOLD" ] && TRAIN_TOLD_AGE=$(( ( $(date +%s) - $(stat -c '%Y' "$TRAIN_TOLD") ) / 60 ))
    # Старейший «--ход» держит замок хода; поздние заходы cron выходят сразу.
    TRAIN_PID=$(pgrep -o -f '[r]elease-train.py --ход' 2>/dev/null || true)
    if ! подавлен_кулдауном "$TRAIN_TOLD_AGE" "$TRAIN_STALL_MIN" \
       && TRAIN_TEXT=$(train_stall_text "$LOG_DIR/release-train.jsonl" "$LOG_DIR/release-train.log" \
            "$(date +%s)" "$TRAIN_STALL_MIN" "$TRAIN_PID"); then
        say "поезд стоит — толчок смене: $TRAIN_TEXT"
        if agent_prompt "[сторож сессий] $TRAIN_TEXT"; then
            touch "$TRAIN_TOLD"
            TRAIN_KICKED=1
            jlog "train_stall_kick" "$SESSION_ID" "$TRAIN_TEXT"
        fi
    fi
fi

# ── 6. Silence-watchdog: очередь непуста, а агент молчит ────────────────────
DEVMAP="$PROJECT_DIR/dev-map.yaml"
if [ "$WORK_PAUSED" = 1 ]; then
    :   # на паузе очередь не смотрим: сказано выше, второй раз не повторяем
elif [ -f "$DEVMAP" ]; then
    # Будить агента можно только под РАБОТУ. Ночью 12.08 в очереди стояла одна
    # задача, чью формулировку даёт владелец: пинки уходили каждые
    # SILENCE_MAX_MIN, агент просыпался, отвечал «блокер тот же» и жёг контекст
    # до утра. Признак «ждёт владельца» — поле blocked у задачи в карте.
    QUEUE_OUT=$(python3 "$PROJECT_DIR/scripts/work-queue.py" "$DEVMAP" 2>/dev/null || true)
    WORK=$(printf '%s\n' "$QUEUE_OUT" | sed -n 's/^работа: //p')
    WAITING=$(printf '%s\n' "$QUEUE_OUT" | sed -n 's/^ждут: //p')
    # Прибор не ответил (нет PyYAML, битая карта) — возвращаемся к прежнему
    # признаку: непустая очередь. Молчать из-за сломанного прибора нельзя.
    if ! [[ "${WORK:-}" =~ ^[0-9]+$ ]]; then
        if grep -qE '^queue:' "$DEVMAP" && ! grep -qE '^queue:\s*\[\s*\]\s*$' "$DEVMAP"; then WORK=1; else WORK=0; fi
        say "прибор очереди не ответил — считаю по прежнему признаку (работа=$WORK)"
    fi
    if [ "$WORK" -gt 0 ]; then
        IDLE_MIN="${JUDGE_WORK_MIN:-0}"
        # Пинок «бери следующую» живому помощнику не нужен: главная ждёт его
        # уведомления, и работа идёт; статус у смены просит пульс.
        if [ "$IDLE_MIN" -gt "$SILENCE_MAX_MIN" ] && ! helpers_present && subscription_holds; then
            say "тишина ${IDLE_MIN} мин, $(limit_until_text) — молчу"
        elif [ "$IDLE_MIN" -gt "$SILENCE_MAX_MIN" ] && [ "$MAIN_QUESTION" = 1 ]; then
            say "тишина ${IDLE_MIN} мин: смена стоит на вопросе в своём окне — не пинаю"
        elif [ "$IDLE_MIN" -gt "$SILENCE_MAX_MIN" ] && ! helpers_present && idle_reply_holds; then
            say "тишина ${IDLE_MIN} мин: на прошлый пинок смена ответила, что ждёт, и ничего не изменилось — молчу"
        elif [ "$IDLE_MIN" -gt "$SILENCE_MAX_MIN" ] && ! helpers_present && [ "$TRAIN_KICKED" != 1 ]; then
            say "тишина: очередь непуста, транскрипт молчит ${IDLE_MIN} мин (> ${SILENCE_MAX_MIN}) — пинок в tmux"
            if tmux has-session -t "=$TMUX_SESSION" 2>/dev/null; then
                # Пинок НАЗЫВАЕТ, что брать: владелец 26.09.2026 — «если у
                # тебя блокер, но при этом есть любая другая работа, она должна
                # исполняться, вплоть до следующего блокера». Смена трижды за
                # час ответила «свободной работы нет», хотя прибор держал
                # кандидатов: пинок без ответа переспрашивает, а не направляет.
                CHTO_BRAT=$(python3 "$PROJECT_DIR/scripts/work-queue.py" \
                    "$DEVMAP" --следующая 2>/dev/null | head -1)
                [ -n "$CHTO_BRAT" ] || CHTO_BRAT="Продолжай текущую задачу или назови блокер."
                # «Заблокирована она» верно лишь когда прибор сам сказал «следующей
                # работы нет»; иначе пинок приписывал блокировку свободной задаче.
                # Команда с путём к карте: без него work-queue.py не запускается.
                BLOCKED_HINT=""
                case "$CHTO_BRAT" in
                    "СЛЕДУЮЩЕЙ РАБОТЫ НЕТ"*) BLOCKED_HINT=" Заблокирована она — бери следующую по порядку, и так до следующего блокера." ;;
                esac
                if idle_kick "Работы не видно ${IDLE_MIN} минут. $CHTO_BRAT${BLOCKED_HINT} Порядок работ: python3 $PROJECT_DIR/scripts/work-queue.py $DEVMAP --порядок"; then
                    jlog "silence_kick" "$SESSION_ID" "тишина ${IDLE_MIN} мин при непустой очереди"
                else
                    say "снимок панели: $(сохранить_снимок "выпал-в-оболочку")"
                    tg_send "Очередь непуста, агент молчит ${IDLE_MIN} мин, а в tmux-панели не claude — пинок не отправлен. Похоже, агент выпал в оболочку." --вид авария --task session-warden:no-agent || say "и сигнал не ушёл"
                    WARDEN_RC=1
                fi
            else
                say "пинать некого: tmux-сессии '$TMUX_SESSION' нет — сигнал владельцу"
                tg_send "Очередь в dev-map.yaml непуста, агент молчит ${IDLE_MIN} мин, tmux-сессии нет. Запустить агента?" --вид авария --task session-warden:no-agent || say "и сигнал не ушёл"
                WARDEN_RC=1
            fi
        fi
    elif [ -n "$WAITING" ]; then
        # Работы нет, но очередь не пуста — вся она ждёт владельца. Агента не
        # трогаем (будить нечем), а тишина не должна стать вечной: раз в
        # BLOCKED_TELL_GAP_MIN напоминаем тому, от кого зависит движение.
        TOLD="$LOG_DIR/blocked-queue.told"
        AGE_MIN=""
        [ -f "$TOLD" ] && AGE_MIN=$(( ( $(date +%s) - $(stat -c '%Y' "$TOLD") ) / 60 ))
        # Второй признак: агент ПРОСТАИВАЕТ. «Очередь целиком ждёт владельца»
        # истинно и когда смена занята работой, пришедшей сообщением в канал, —
        # а её в карте очереди нет. В ночь на 11.09 смена работала всю ночь, и
        # владелец в 01:20 получил «работы, которую я могу делать сам, нет».
        # Занятому агенту сигнал не нужен: упрётся — скажет сам.
        BUSY_MIN=0
        [ -f "$TRANSCRIPT" ] && BUSY_MIN="${JUDGE_WORK_MIN:-0}"
        if [ "$BUSY_MIN" -lt "${SILENCE_MAX_MIN:-30}" ]; then
            say "работы для смены нет, всё за блокерами, но агент работает (тишина ${BUSY_MIN} мин < ${SILENCE_MAX_MIN:-30}) — владельца не трогаю"
        elif подавлен_кулдауном "$AGE_MIN" "${BLOCKED_TELL_GAP_MIN:-720}"; then
            say "работы для смены нет, всё за блокерами; сказано $AGE_MIN мин назад — молчу"
        elif tg_send "Работы, которую я могу делать сам, в очереди нет — всё стоит за блокерами: $WAITING. Как блокер снимется, продолжу сам." --вид вопрос; then
            date +%s > "$TOLD"
            say "работы для смены нет, всё за блокерами ($WAITING) — сказал владельцу"
        else
            say "работы для смены нет, и сигнал об этом не ушёл"
            WARDEN_RC=1
        fi
    fi
else
    say "dev-map.yaml нет — очередь проверять не по чему (продукт ещё не начат)"
fi
# Одно состояние на весь обход: пульс и лимитная ветка читают его, а не
# пересчитывают. Без карты и на паузе WORK не задан — прежнее поведение.
BLOCKED_IDLE=0
if [ -f "$TRANSCRIPT" ] && ! helpers_present && blocked_idle "${WORK:-1}" "${WAITING:-}" \
       "$(owner_last_word_epoch)" "$(epoch_from "$LOG_DIR/last_report")" \
       "$(epoch_from "$LOG_DIR/turn-end.stamp")" "$(last_answer_epoch "$TRANSCRIPT")"; then
    BLOCKED_IDLE=1
fi

# Метка конца хода отстала от ответов: видимость отказа носителя метки (хук Stop),
# а не его починка. Свежая метка или смена в ходу — тревога снимается.
if [ -f "$TRANSCRIPT" ]; then
    if turn_stamp_stale "$(last_answer_epoch "$TRANSCRIPT")" "$(epoch_from "$LOG_DIR/turn-end.stamp")" "$(date +%s)" "$(stat -c '%Y' "$TRANSCRIPT" 2>/dev/null)"; then
        say "метка конца хода отстала от ответов больше ${TURN_STAMP_STALE_MIN:-240} мин — blocked_idle слеп"
        alert_task --key session-warden:turn-stamp-stale --watcher session-warden --title "Метка конца хода отстала от ответов" \
            --text "turn-end.stamp старше ответов смены больше ${TURN_STAMP_STALE_MIN:-240} мин, а смена не в ходу: Stop-хук метку не пишет, сторож не отличает простой от работы"
    else
        alert_task --resolve session-warden:turn-stamp-stale
    fi
fi

# ── 6в. Пульс отчётности: работа идёт, а владелец не слышит ────────────────
# Владелец 11.09.2026: «мне нужна ёмкая, лаконичная, но регулярная отчетность,
# как пульс по регулярности, и контроль тоже должен быть системный».
# Метку ставит tg_send при каждой отправке ИЗ СЕССИИ (демоны её не ставят) —
# регулярность перестаёт держаться моей памятью. Порог — число самого владельца от 21.08.2026: «Пиши статусы в
# процессе работы», молчание дольше получаса он назвал отказом.
PULSE_MARK="$LOG_DIR/last_report"
PULSE_MAX_MIN="${PULSE_MAX_MIN:-30}"
# Через сколько минут молчания смены сказать САМОМУ ВЛАДЕЛЬЦУ (порог — данные).
PULSE_OWNER_MIN="${PULSE_OWNER_MIN:-60}"
if [ "$WORK_PAUSED" = 0 ] && tmux has-session -t "=$TMUX_SESSION" 2>/dev/null \
   && [ -f "$TRANSCRIPT" ]; then
    WORK_AGE_MIN="${JUDGE_WORK_MIN:-0}"
    if [ -f "$PULSE_MARK" ]; then
        REPORT_AGE_MIN=$(( ( $(date +%s) - $(stat -c '%Y' "$PULSE_MARK") ) / 60 ))
    else
        REPORT_AGE_MIN=9999
    fi
    # Работает = ответ главной или живого помощника моложе порога тишины. Живой
    # помощник — работа сам по себе, даже если его последний ответ старше порога
    # тишины. Молчащему агенту пинок про отчёт не нужен: его будят другие ветки.
    PULSE_DIGEST_MARK="$LOG_DIR/pulse.digest"
    pulse_rebase "$PULSE_DIGEST_MARK"
    PULSE_WORK_AGE="$WORK_AGE_MIN"
    ! helpers_present || PULSE_WORK_AGE=0
    PULSE_VERDICT=$(pulse_verdict "$PULSE_WORK_AGE" "$REPORT_AGE_MIN" "$BLOCKED_IDLE")
    if [ "$PULSE_VERDICT" = пинок ] && subscription_holds; then
        say "пульс: молчу — $(limit_until_text)"
        PULSE_VERDICT=молчу
    elif [ "$PULSE_VERDICT" = молчу ]; then
        owner_status_pass "$WORK_AGE_MIN" "$REPORT_AGE_MIN"
    fi
    if [ "$PULSE_VERDICT" = пинок ]; then
        PULSE_KICK="$LOG_DIR/pulse.kick"
        KICK_AGE=""
        [ -f "$PULSE_KICK" ] && KICK_AGE=$(( ( $(date +%s) - $(stat -c '%Y' "$PULSE_KICK") ) / 60 ))
        # Доставка статуса проверяется ДО кулдауна пульса: иначе PULSE_MAX_MIN
        # глушит ровно тот обход, где пинок остался без ответа.
        if helpers_present && [ -n "$KICK_AGE" ] \
           && [ "$KICK_AGE" -ge "${KICK_ANSWER_WAIT_MIN:-5}" ] \
           && [ "$(stat -c '%Y' "$PULSE_MARK" 2>/dev/null || echo 0)" -le "$(stat -c '%Y' "$PULSE_KICK")" ]; then
            # Своя метка: pulse.owner глушит аварию «смена не отчитывается», а эта весть под капотом.
            PULSE_UNANSWERED_MARK="$LOG_DIR/pulse.unanswered"
            UNANSWERED_AGE=""
            [ -f "$PULSE_UNANSWERED_MARK" ] && UNANSWERED_AGE=$(( ( $(date +%s) - $(stat -c '%Y' "$PULSE_UNANSWERED_MARK") ) / 60 ))
            if подавлен_кулдауном "$UNANSWERED_AGE" "${PULSE_OWNER_MIN:-60}"; then
                say "пульс: статус на пинок не пришёл $KICK_AGE мин, под капотом записано $UNANSWERED_AGE мин назад — жду"
            else
                date +%s > "$PULSE_UNANSWERED_MARK"
                jlog "pulse_unanswered" "$SESSION_ID" "статус на пинок не пришёл $KICK_AGE мин; работают помощники: $JUDGE_HELPERS"
                tg_send "Смена не ответила на запрос статуса ${KICK_AGE} мин. Работают помощники: ${JUDGE_HELPERS} — $(judge_helpers_text весть). Работа не стоит." --не-досылать --вид служебное \
                    || say "неотвеченный запрос статуса под капот не записан"
            fi
        fi
        PULSE_DIGEST_NOW=$(pulse_digest)
        if ! pulse_moved "$(cat "$PULSE_DIGEST_MARK" 2>/dev/null || true)" "$PULSE_DIGEST_NOW"; then
            say "пульс: молчу — с прошлого статуса ничего не изменилось"
        elif подавлен_кулдауном "$KICK_AGE" "$PULSE_MAX_MIN"; then
            say "пульс: отчёта нет ${REPORT_AGE_MIN} мин, но пинок был $KICK_AGE мин назад — жду"
        else
            date +%s > "$PULSE_KICK"
            printf '%s\n' "$PULSE_DIGEST_NOW" > "$PULSE_DIGEST_MARK"
            say "пульс: работа идёт (${WORK_AGE_MIN} мин), а отчёта владельцу нет ${REPORT_AGE_MIN} мин — прошу статус"
            if helpers_present; then
                jlog "pulse_kick" "$SESSION_ID" "отчёта нет ${REPORT_AGE_MIN} мин при идущей работе; работают помощники: $JUDGE_HELPERS"
                PULSE_TEXT="[сторож сессий] Владельцу нет отчёта ${REPORT_AGE_MIN} мин. Работают помощники: $(judge_helpers_text пинок). Дай статус словами: bash scripts/tg_send.sh --статус \"Сделано: … Делается: … Дальше: …\" (кнопка «Живая карта» приложится сама). Новых помощников ради отчёта не запускай."
            else
                jlog "pulse_kick" "$SESSION_ID" "отчёта нет ${REPORT_AGE_MIN} мин при идущей работе"
                PULSE_TEXT="[сторож сессий] Владельцу нет отчёта ${REPORT_AGE_MIN} минут, а работа идёт. Дай статус словами: bash scripts/tg_send.sh --статус \"Сделано: … Делается: … Дальше: …\" (кнопка «Живая карта» приложится сама). Без разбора своих действий — он идёт в журнал."
            fi
            agent_prompt "$PULSE_TEXT" \
                || say "пинок про пульс не ушёл (${PANE_REFUSAL:-в панели: $(pane_cmd)})"
            # Пинки не помогли — сказать ВЛАДЕЛЬЦУ. Улика 12.09.2026: агент
            # работал и не отчитывался 180 минут, сторож честно пинал его
            # восемнадцать раз подряд — и ни разу не сказал владельцу. Тот
            # остался гадать и решил, что кончился лимит подписки. Сигнал,
            # который идёт только виновнику, владельца не бережёт. Судит прошлый
            # пинок: после него отчёта не было. Первый пинок за молчание — ещё не
            # беда: смена без новостей молчит по правилу и ответить не успела.
            if [ -n "$KICK_AGE" ] && [ "$KICK_AGE" -lt "$REPORT_AGE_MIN" ]; then
                сказать_владельцу_о_молчании "$REPORT_AGE_MIN" "$WORK_AGE_MIN"
            fi
        fi
    fi
elif [ "$WORK_PAUSED" = 1 ]; then
    say "пульс: молчу — пауза"
fi

# ── 6б. Лимит подписки: сказать владельцу и поднять работу самим ───────────
# Задача владельца 11.09.2026. Прежде этого не было вовсе: сторож пинал агента
# ТОЛЬКО при непустой незаблокированной очереди, а при исчерпанном лимите
# очередь обычно уже стоит — будить было некому, и смена молча умирала до
# прихода владельца.
# Механика намеренно простая: пока агент нем — повторять пинок. Лимит кончится
# сам, очередной пинок пройдёт, работа продолжится. Это лечит не только лимит,
# а любую немоту сессии, и не требует угадывать чужой текст.
# Имя метки знает ОДИН судья (scripts/limit_mark.py), здесь его нет.
MARK="python3 $PROJECT_DIR/scripts/limit_mark.py"
LIMIT_STALL_MIN="${LIMIT_STALL_MIN:-20}"
LIMIT_RETRY_MIN="${LIMIT_RETRY_MIN:-10}"
# Предохранитель: при НЕИЗВЕСТНОМ сроке сброса дольше этого сторож не молчит.
LIMIT_KICK_MAX_MIN="${LIMIT_KICK_MAX_MIN:-60}"
if [ "$WORK_PAUSED" = 0 ] && tmux has-session -t "=$TMUX_SESSION" 2>/dev/null \
   && [ -f "$TRANSCRIPT" ]; then
    # Немота = работа_мин судьи (главная ИЛИ живой помощник); судья не ответил —
    # judge_work уже свёл её к главной или к возрасту файла: хуже, чем судья, но
    # лучше слепоты.
    STALL_MIN="${JUDGE_WORK_MIN:-0}"
    PANE_NOW=$(tmux capture-pane -p -t "=$TMUX_SESSION:" 2>/dev/null || true)
    LIMIT_SEEN=0
    признак_лимита_в "$PANE_NOW" && LIMIT_SEEN=1
    # Журнал сессии важнее экрана: 429 — факт, экранный текст — догадка.
    # Свежая запись об отказе по лимиту (моложе порога немоты) означает лимит,
    # даже если панель показывает что угодно (улика 12.09.2026: 160 минут
    # лимита при «в панели claude — агент на месте»).
    # Лимит ДЕЙСТВУЕТ — по единому судье (limit_active, один раз за обход):
    # отказ 429, заметка CLI или метка limit-watch. Иначе прошедший лимит
    # поднял бы тревогу владельцу на ровном месте, а лимит, названный только
    # заметкой (за десятки минут до первого 429), не был бы доказан вовсе.
    # «Упёрся в лимит» владельцу говорят после машинного отказа (LIMIT_PROVEN):
    # заметка CLI без отказа лишь глушит пинки (LIMIT_ACTIVE).
    LIMIT_PROVEN=$LIMIT_REFUSED
    [ "$LIMIT_ACTIVE" != 1 ] || LIMIT_SEEN=1
    # Отказ доступа 403 — такой же машинный факт, как 429: владельцу говорят
    # через LIMIT_SAY_MIN, а не через двадцать минут немоты, и возобновления
    # при нём нет. Повод метки — свой (stall_reason → access).
    [ "$ACCESS_REFUSED" != 1 ] || LIMIT_PROVEN=1
    # Будим по НЕМОТЕ, а признак лимита нужен лишь для слов владельцу. Прежде
    # пинок был заперт за признаком лимита — текста CLI при исчерпании я не
    # наблюдал, и «работа поднимется сама» не выполнялось ни разу (задача
    # владельца 11.09: «после обновления лимитов автоматического запуска не
    # произошло»). Немота при живой панели — достаточное основание разбудить:
    # работающий агент пишет в транскрипт постоянно.
    # Двадцать минут немоты — порог для ДОГАДКИ по экрану: слово «limit» я и сам
    # печатаю в отчётах, и без немоты оно ничего не значит. Машинный отказ 429 в
    # журнале — не догадка, а факт, и ждать с ним нечего. Улика 12.09.2026:
    # владелец увидел лимит на экране, а сообщение от харнеса пришло через 20
    # минут — ровно этот порог плюс ожидание обхода. Для доказанного лимита
    # порог свой и короткий (LIMIT_SAY_MIN), пинки будят по-прежнему.
    if $MARK --стоит-ли; then MARKED=1; else MARKED=0; fi
    # Тихая метка «blocked» живёт, только пока повод тот же. Появилась работа
    # или признак лимита, а смена молчит, — о немоте и о лимите обязаны
    # сказать; со старой меткой решение дало бы лишь «пинок» без слова.
    if [ "$MARKED" = 1 ] \
       && [ "$(stall_reason "$LIMIT_SEEN" "$BLOCKED_IDLE" "$ACCESS_REFUSED")" != blocked ]; then
        MARK_REASON=$($MARK --повод 2>/dev/null) || MARK_REASON=""
        if [ "$MARK_REASON" = blocked ]; then
            $MARK --снять >/dev/null 2>&1 || true
            MARKED=0
            say "повод «blocked» кончился — тихую метку снял"
        fi
    fi
    # Свежий отказ: срок впереди (судья) либо, без срока, отказ моложе
    # LIMIT_FRESH_MIN — работа помощника после старого отказа без срока лимитом
    # уже не держится.
    if [ -n "$LIMIT_RESET" ] || свежий_отказ "$TRANSCRIPT"; then FRESH=1; else FRESH=0; fi
    VERDICT=$(решение_лимита "$STALL_MIN" "$LIMIT_PROVEN" "$LIMIT_SEEN" "$MARKED" "$FRESH")
    say "решение лимитной ветки: $VERDICT (немота ${STALL_MIN} мин, доказан ${LIMIT_PROVEN}, виден ${LIMIT_SEEN}, метка ${MARKED}, свежий отказ ${FRESH})"
    # Немота без признака лимита — в ДВА шага. Объявить «Работа встала» в том
    # же обходе, что и пинок, значит не дать смене ответить: 25.10.2026 ответ
    # пришёл через 3 секунды после объявления. Первый обход — только пинок и
    # метка stall.kick; владельцу говорим, если за KICK_ANSWER_WAIT_MIN ответа
    # (главной или помощника) не было и помощников нет. Метку гасит работа
    # после пинка (правило ниже), а не любая реплика.
    STALL_KICK="$LOG_DIR/stall.kick"
    STALL_KICK_FIRST=0
    STALL_KICK_AGE_SEC=""
    [ -f "$STALL_KICK" ] && STALL_KICK_AGE_SEC=$(( $(date +%s) - $(stat -c '%Y' "$STALL_KICK") ))
    # Ответ на пинок — реплика, а не работа: главная, которая ждёт вечно, отвечает
    # «Жду.» на каждый пинок, и по одному ответу немота гасилась бы навсегда.
    # Работой после пинка считаются отчёт владельцу новее метки или ответы,
    # продолжавшиеся дольше KICK_ANSWER_WAIT_MIN после неё. Голая реплика метку
    # пинка снимает, но запоминается: если смена снова замолчит в пределах часа
    # без отчёта, второй пинок немоты уже не ждёт — «Работа встала» уходит сразу.
    STALL_REPLIED="$LOG_DIR/stall.replied"
    REPORT_EPOCH=$(stat -c '%Y' "$PULSE_MARK" 2>/dev/null || echo 0)
    if [ -f "$STALL_REPLIED" ] && { [ "$REPORT_EPOCH" -gt "$(stat -c '%Y' "$STALL_REPLIED")" ] \
         || [ $(( $(date +%s) - $(stat -c '%Y' "$STALL_REPLIED") )) -ge $(( ${STALL_REPLY_MEMORY_MIN:-60} * 60 )) ]; }; then
        rm -f "$STALL_REPLIED"
    fi
    if [ -n "$STALL_KICK_AGE_SEC" ]; then
        if [ "$REPORT_EPOCH" -gt "$(stat -c '%Y' "$STALL_KICK")" ] \
           || [ $(( JUDGE_WORK_SEC + ${KICK_ANSWER_WAIT_MIN:-5} * 60 )) -lt "$STALL_KICK_AGE_SEC" ]; then
            rm -f "$STALL_KICK" "$STALL_REPLIED"; STALL_KICK_AGE_SEC=""
        elif [ "$JUDGE_WORK_SEC" -lt "$STALL_KICK_AGE_SEC" ] || [ "$VERDICT" != "объявить-немоту" ]; then
            rm -f "$STALL_KICK"; STALL_KICK_AGE_SEC=""
            date +%s > "$STALL_REPLIED"
        fi
    fi
    if [ "$(stall_reason "$LIMIT_SEEN" "$BLOCKED_IDLE" "$ACCESS_REFUSED")" != nemota ]; then
        rm -f "$STALL_KICK" "$STALL_REPLIED"
    elif [ "$VERDICT" = "объявить-немоту" ]; then
        if [ -z "$STALL_KICK_AGE_SEC" ] && [ ! -f "$STALL_REPLIED" ]; then
            STALL_KICK_FIRST=1
            VERDICT="пинок"
            say "немота ${STALL_MIN} мин: сначала пинок; владельцу скажу, если ответа не будет ${KICK_ANSWER_WAIT_MIN:-5} мин"
        elif [ -z "$STALL_KICK_AGE_SEC" ]; then
            rm -f "$STALL_REPLIED"
            say "немота ${STALL_MIN} мин после ответа на прошлый пинок без отчёта — объявляю сразу"
        elif [ "$STALL_KICK_AGE_SEC" -lt $(( ${KICK_ANSWER_WAIT_MIN:-5} * 60 )) ] || helpers_present; then
            VERDICT="пинок"
            say "немота ${STALL_MIN} мин: пинок был ${STALL_KICK_AGE_SEC} с назад — жду ответа"
        else
            rm -f "$STALL_KICK"
        fi
    fi
    # Причина немоты уже названа владельцу вопросом, а ввод в окно он закрывает.
    if [ "$MAIN_QUESTION$LIMIT_SEEN$ACCESS_REFUSED" = 100 ] && [[ "$VERDICT" = объявить-немоту || "$VERDICT" = пинок ]]; then
        say "немота ${STALL_MIN} мин: смена стоит на вопросе в своём окне — не бужу"
        VERDICT="молчу"
    fi
    if [ "$VERDICT" = "объявить-лимит" ] || [ "$VERDICT" = "объявить-немоту" ] \
       || [ "$VERDICT" = "пинок" ]; then
        if [ "$VERDICT" != "пинок" ]; then
            # В метке второе поле — ПОВОД. Без него сообщение о возобновлении
            # говорило «Лимит обновился» и тогда, когда метку ставила немота
            # без единого признака лимита: владелец 14.09.2026 получил «лимит
            # обновился», хотя лимита не было вовсе, и написал «Хотя лимитов
            # не было никаких».
            POVOD=$(stall_reason "$LIMIT_SEEN" "$BLOCKED_IDLE" "$ACCESS_REFUSED")
            # Формат метки знает ОДИН судья (scripts/limit_mark.py): 27.09.2026
            # это знание жило в двух сторожах сразу, и ежеминутный писал одно
            # поле вместо двух — повод терялся, а владелец получал «признака
            # лимита не было» сразу после «упёрся в лимит».
            #
            # Отказ судьи НЕ гасится: без метки сторож скажет владельцу то же
            # самое на следующем обходе, и так каждые десять минут (ревью
            # 27.09, F-lim-01).
            # Под set -e отказ судьи иначе ронял бы весь обход.
            POSTAVLENO=0
            # Час обновления ложится В МЕТКУ числом: слова о лимите собирает
            # её судья, поэтому у двух сторожей не бывает двух разных первых
            # сообщений (владелец 17.10.2026 получил версию БЕЗ времени — её
            # слал ежеминутный сторож, проснувшийся раньше).
            python3 "$PROJECT_DIR/scripts/limit_mark.py" --поставить "$POVOD" ${LIMIT_RESET:+--сброс "$LIMIT_RESET"} || POSTAVLENO=$?
            if [ "$POSTAVLENO" -ne 0 ]; then
                # Не return: здесь не функция, и выход из скрипта оборвал бы
                # пинок ниже. Просто молчим владельцу.
                say "метку остановки поставить не вышло (код $POSTAVLENO) — владельцу не пишу"
            elif [ "$POVOD" = blocked ]; then
                say "тишина ${STALL_MIN} мин: работы нет, смена у приглашения — метка «blocked», владельцу не пишу"
            elif [ "$POVOD" = access ]; then
                jlog "access_refused" "$SESSION_ID" "подписка отказала в доступе: ${ACCESS_TEXT}; немота ${STALL_MIN} мин"
                # Аккаунт без доступа (неоплата) работать не будет до руки человека — тот же
                # автопереход, что при лимите; дверь разбудит сторожа, ротация пойдёт слепком.
                ACCESS_SWITCH_RC=0
                ACCESS_SWITCH_TO=$(python3 "$HARNESS_SCRIPTS/account-switch.py" --авто --от смена 2>/dev/null) || ACCESS_SWITCH_RC=$?
                if [ "$ACCESS_SWITCH_RC" = 0 ]; then
                    tg_send "Подписка отказала в доступе («${ACCESS_TEXT}») — перехожу на аккаунт ${ACCESS_SWITCH_TO}, передачу сниму слепком." --несмотря-на-лимит --вид авария \
                        || say "о переходе при отказе доступа сказать не удалось"
                else
                    say "отказ доступа: автопереход не начат (account-switch.py --авто, код $ACCESS_SWITCH_RC)"
                    tg_send "Стою: подписка отказала в доступе — нужен вход (/login) или оплата. Ответ подписки: «${ACCESS_TEXT}». Перейти на другой аккаунт не вышло (код $ACCESS_SWITCH_RC); выбрать вручную — /account, кнопка «Аварийно». Как только доступ вернётся, подниму работу сам." --несмотря-на-лимит --вид авария \
                        || say "об отказе доступа сказать не удалось"
                fi
            elif [ "$LIMIT_SEEN" = 1 ]; then
                jlog "limit_reached" "$SESSION_ID" "панель: $(строка_лимита_в "$PANE_NOW"); немота ${STALL_MIN} мин; сброс: ${LIMIT_RESET:-неизвестен}"
                # Время сброса ищется в панели, а если её строка его не
                # назвала — в ЖУРНАЛЕ: там оно лежит числом. Прежде владелец
                # получал «времени сброса CLI не назвал» всякий раз, когда лимит
                # доказан отказом 429 (его слова 27.09.2026: «эта информация
                # пропала»).
                # Слова — у судьи метки: там лежит час обновления, и там же
                # он превращается в 24-часовое время. Владелец 17.10.2026:
                # «одно сообщение - упёрся в лимит подписки, лимит обновится в
                # 15:10, после обновления продолжу». Прежде здесь была ВТОРАЯ
                # формулировка того же — с признаком отказа и часом из чужой
                # строки панели.
                VEST_O_LIMITE=$(python3 "$PROJECT_DIR/scripts/limit_mark.py" --весть-о-лимите 2>/dev/null) \
                    || VEST_O_LIMITE="Упёрся в лимит подписки. Продолжу сам, как только он обновится."
                tg_send "$VEST_O_LIMITE" --несмотря-на-лимит --вид авария \
                    || say "о лимите сказать не удалось"
            else
                jlog "agent_stalled" "$SESSION_ID" "немота ${STALL_MIN} мин, признака лимита на панели нет"
                WAKE_WORDS="Бужу сам каждые ${LIMIT_RETRY_MIN} минут — если дело в лимите, смена поднимется, как только он обновится."
                ! idle_reply_holds || WAKE_WORDS="На прошлый толчок смена ответила, что ждёт: разбужу её снова, когда появится работа или ваше слово, самое позднее — через ${IDLE_REPLY_HOLD_MIN:-120} минут после того толчка."
                tg_send "Работа встала: агент молчит ${STALL_MIN} минут. Признака лимита на экране не видно, причина пока не названа. $WAKE_WORDS" --вид авария \
                    || say "о немоте сказать не удалось"
            fi
        fi
        # Пинок с редким шагом: пока лимит держится, он не пройдёт, но и не
        # стоит ничего. Как только лимит обновится, ближайший пинок оживит смену.
        LIMIT_KICK="$LOG_DIR/лимит-подписки.пинок"
        KICK_AGE=""
        [ -f "$LIMIT_KICK" ] && KICK_AGE=$(( ( $(date +%s) - $(stat -c '%Y' "$LIMIT_KICK") ) / 60 ))
        # Будить НЕЧЕМ, когда работы нет: прибор очереди (ветка 6 выше) уже
        # посчитал, что вся очередь ждёт решения владельца. Смене в этом
        # состоянии нечего продолжать, а каждый пинок — полный шаг агента со
        # всем накопленным контекстом. 26.09.2026 таких пинков пришло три
        # подряд, и все три получили честный ответ «стою, жду его слова».
        # Тот же довод уже записан в ветке 6: «Агента не трогаем (будить нечем)».
        if ! budit_smenu "${WORK:-1}" "${WAITING:-}"; then
            say "тишина ${STALL_MIN} мин, но работы нет — всё за блокерами: смену не бужу"
        elif [ "$LIMIT_SEEN$ACCESS_REFUSED" = 00 ] && idle_reply_holds; then
            say "немота ${STALL_MIN} мин: на прошлый пинок смена ответила, что ждёт, и ничего не изменилось — смену не бужу"
        elif глушить_пинок "$LIMIT_ACTIVE" "$LIMIT_WAKE" "${KICK_AGE:-$STALL_MIN}"; then
            # Срок назван — до подъёма (сброс + LIMIT_KICK_DELAY_SEC) в панель
            # ни слова: пинок заведомо не пройдёт и стоит смене нового отказа.
            # Срок неизвестен — молчим не дольше LIMIT_KICK_MAX_MIN.
            say "$(limit_until_text) — пинка не трачу"
        elif подавлен_кулдауном "$KICK_AGE" "$LIMIT_RETRY_MIN"; then
            say "лимит подписки держится (тишина ${STALL_MIN} мин), пинок был $KICK_AGE мин назад — жду"
        else
            date +%s > "$LIMIT_KICK"
            say "лимит подписки: тишина ${STALL_MIN} мин — пробую разбудить смену"
            # Текст по ПРИЗНАКУ, а не по имени ветки: признака лимита нет —
            # значит и говорить о нём нечего. Владелец 14.09.2026 уже ловил
            # харнес на «лимит обновился» без лимита: «Хотя лимитов не было
            # никаких». Смене такое сообщение стоит того же — она идёт искать
            # лимит, которого не было.
            # Отказ доступа: пинок не пройдёт, пока человек не войдёт, но стоит
            # он один мгновенный 403 — и первый же пинок после входа поднимает смену.
            if [ "$ACCESS_REFUSED" = 1 ]; then
                KICK_TEXT_LIMIT="[сторож сессий] Если доступ к подписке вернулся — продолжай работу с того места, где остановился: сверься с STATE.md и docs/handover/, проверь \$LOG_DIR/inbox/, подними остановленных помощников и скажи владельцу, что работа возобновилась."
            elif [ "$LIMIT_SEEN" = 1 ]; then
                KICK_TEXT_LIMIT="[сторож сессий] Если лимит подписки обновился — продолжай работу с того места, где остановился: сверься с STATE.md и docs/handover/, проверь \$LOG_DIR/inbox/ и скажи владельцу, что работа возобновилась."
            else
                KICK_TEXT_LIMIT="[сторож сессий] Работы не видно ${STALL_MIN} мин, признака лимита нет. Продолжай текущий шаг: сверься с STATE.md и docs/handover/, проверь \$LOG_DIR/inbox/. Если стоишь по причине — назови её владельцу."
            fi
            # Метка пинка немоты ставится ДО отправки (ответ, пришедший за время
            # отправки, должен считаться новее метки) и снимается, если пинок не
            # ушёл: иначе через KICK_ANSWER_WAIT_MIN объявилась бы немота без
            # попытки разбудить смену.
            [ "$STALL_KICK_FIRST" != 1 ] || date +%s > "$STALL_KICK"
            if ! idle_kick "$KICK_TEXT_LIMIT"; then
                [ "$STALL_KICK_FIRST" != 1 ] || rm -f "$STALL_KICK"
                say "пинок не ушёл (${PANE_REFUSAL:-в панели: $(pane_cmd)})"
            fi
        fi
    elif [ "$VERDICT" = "возобновление" ]; then
        # Смена ожила: транскрипт снова растёт И свежего отказа в нём больше
        # нет. Второе условие обязательно: сессия, стоящая в лимите, сама
        # дописывает в журнал записи об отказе — по одной «живости» сторож
        # объявлял возобновление, пока работа стояла, и владелец получал цикл
        # «встала → возобновилась» (его слова 13.09.2026: «Зачем мне этот
        # спам»). Ежеминутный limit-watch.sh чинён тем же условием; здесь была
        # ВТОРАЯ копия того же суждения, и она бы врала дальше.
        # Метку читает, снимает и облекает в слова тот же судья, что её ставил.
        SNYATO=$(python3 "$PROJECT_DIR/scripts/limit_mark.py" --снять --транскрипт "$TRANSCRIPT" 2>/dev/null) || SNYATO=""
        # Пусто — метки не было или судья не ответил. Своей вести здесь нет:
        # четвёртая формулировка вне судьи это четвёртый источник правды, а
        # «возобновилась» без метки — дубль с ложным «0 мин» (ревью 27.09).
        if [ -z "$SNYATO" ]; then
            say "метку снять не вышло или её не было — о возобновлении молчу"
        else
        DOWN_MIN=$(printf '%s' "$SNYATO" | cut -f1)
        POVOD=$(printf '%s' "$SNYATO" | cut -f2)
        VEST=$(printf '%s' "$SNYATO" | cut -f3)
        jlog "limit_cleared" "$SESSION_ID" "работа возобновилась (повод ${POVOD:-неизвестен}), простой ${DOWN_MIN:-?} мин"
        say "работа возобновилась после ${DOWN_MIN:-?} мин простоя (повод ${POVOD:-неизвестен})"
        # Пустая весть — метка устарела (её ставила уже другая смена) или
        # смена ждала владельца: ни то, ни другое не новость для него.
        if [ -z "$VEST" ]; then
            say "весть пуста (повод ${POVOD:-неизвестен}, простой ${DOWN_MIN:-?} мин) — владельцу не пишу"
        else
        # Лимит снялся сам, как и обещала весть о нём, — под капот; о немоте и отказе
        # доступа владельцу била тревога, и отбой обязан дойти туда же.
        VEST_KIND=авария
        [ "$POVOD" != limit ] || VEST_KIND=служебное
        tg_send "$VEST Продолжаю с того места, где остановился." --вид "$VEST_KIND" \
            || say "о возобновлении сказать не удалось"
        fi
        fi
    fi
fi

# Потолок повторов толчка о сообщении на один файл: сессия, трижды получившая
# толчок и не взявшая файл, не возьмёт его и в четвёртый — дальше нужен человек.
INBOX_KICK_CEILING=3

# ── 6а. Входящие владельца: непустой inbox не должен лежать молча ───────────
# Диспетчер складывает сообщения владельца в $LOG_DIR/inbox/ файлами; агент
# переносит прочитанное в inbox/обработано/. Свежий необработанный файл старше
# пары минут — пинок в сессию: сообщение владельца не имеет права ждать.
INBOX_DIR="$LOG_DIR/inbox"
OWNER_WAITING=0   # латиницей намеренно: кириллица в имени переменной bash запрещена
if [ -d "$INBOX_DIR" ]; then
    inbox_cleanup_step
    INBOX_N=$(find "$INBOX_DIR" -maxdepth 1 -type f -mmin +2 2>/dev/null | wc -l | tr -d ' ')
    if [ "$INBOX_N" -gt 0 ]; then
        OWNER_WAITING=1
        inbox_kick_step
    fi
fi

# ── 6д. Скорость: последней из толкающих ───────────────────────────────────
speed_kick_step

# ── 6г. Кнопка панели «ревизия сейчас» ─────────────────────────────────────
knopka_revizii "$LOG_DIR/revizia/запуск" "$PROJECT_DIR/harness/demons/project-revision.sh"

# ── 6б. Агент выпал в оболочку — самостоятельное состояние ──────────────────
# Тело — функция panel_watch выше: её же зовёт шаг 1, когда транскриптов нет.
panel_watch

# Метка heartbeat — ТОЛЬКО при полном успехе прогона.
if [ "$WARDEN_RC" = 0 ]; then
    touch "$HEARTBEAT_DIR/session-warden"
fi
exit "$WARDEN_RC"
