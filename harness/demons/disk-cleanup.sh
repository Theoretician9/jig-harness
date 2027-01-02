#!/usr/bin/env bash
#
# disk-cleanup.sh — автоматическая уборка диска.
#
# Что держит: диск не дорастает до аварии незаметно. Появился 03.08.2026 после
# аварии: диск дорос до 95%, память кончилась, своп забился, load average
# улетел до 201 — и всё это накопилось незаметно, потому что никто ничего
# не убирал, а мониторинг хост не видел вовсе.
#
# Откуда взят: UNIFIED/templates/disk-cleanup.sh — СЕМЯ первой установки, а не
# живой код: оно отстало и не обновляется (замер 27.09.2026), плейсхолдеры
# заменены на чтение /etc/harness/{install,harness}.conf.
# Чем доказывается: прогоном --dry-run на приёмке (01-SPEC §9) и первым
# ночным прогоном; порог «диск всё ещё занят» — сообщением в канал.
#
# Что делает (в порядке от самого безопасного к самому заметному):
#   1. Подрезает разросшиеся логи своих контейнеров, у которых нет предела
#   2–3. (docker-образы, контейнеры и кеш сборок здесь не чистятся — см. шаг 10б)
#   4. Оставляет по KEEP_ROLLBACK свежих датированных тега на сервис, остальные сносит
#   5. Чистит кеши пакетных менеджеров пользователя
#   6. Снимает осиротевших помощников инструментария (см. шаг 6)
#   7. Убирает отходы службы истории разговоров (каталоги задаются в harness.conf)
#   11. Снимает опись «чьё место» (disk-owners.py): она только читает; лишнее из неё удаляет кнопка владельца
#
# Чего НЕ делает намеренно:
#   - не трогает образы, на которых работают контейнеры
#   - не трогает теги :latest и :previous (это откат, он должен быть всегда)
#   - не трогает тома с данными (базы, minio, метрики)
#   - не останавливает и не пересоздаёт контейнеры
#
# Запуск: cron, ночью, от имени $AGENT_USER (в группе docker — когда docker
# появится), и ПОЧАСОВО с ключом --по-давлению (тот же код, но молчит, пока
# диску не тесно: порог DISK_TRIGGER_PCT). Флаг --dry-run показывает, что было
# бы сделано, ничего не меняя.
#
# ОТСТУПЛЕНИЕ ОТ ШАБЛОНА, осознанное: в шаблоне set -uo (без -e), здесь по
# норме демонов харнеса set -euo pipefail — поэтому каждый шаг, которому
# позволено не получиться (docker ещё не установлен, кеша нет), обёрнут явно,
# и его отказ оставляет строку в логе, а не роняет уборку молча.
set -euo pipefail

# По самому скрипту, а не по PROJECT_DIR: стенд проб подменяет PROJECT_DIR.
HERE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
REPORT="$HERE/../../scripts/disk-report.py"

# ── самотест: больной случай в песочнице ────────────────────────────────────
# Разбирается ДО flock и до любого touch: самотест удаляющего демона не смеет
# трогать боевое. Сам демон запускается в песочнице с чужими конфигами и
# заглушками инструментов; боевой диск и каналы ему не видны.
if [ "${1:-}" = "--selftest" ]; then
    T=$(mktemp -d)
    trap 'rm -rf "$T"' EXIT
    mkdir -p "$T/bin" "$T/hb" "$T/log" "$T/proj" "$T/mem-logs" "$T/mem-sessions" "$T/root"
    cat > "$T/install.conf" <<CONF
PROJECT_NAME="selftest"
PROJECT_DIR="$T/proj"
AGENT_USER="selftest"
SECRETS_DIR="$T"
TG_TOKEN_FILE=""
TG_CHAT_ID=""
AUTONOMY="semi"
HEARTBEAT_DIR="$T/hb"
LOG_DIR="$T/log"
CONF
    cat > "$T/harness.conf" <<CONF
DISK_MAX_PCT="85"
DISK_TRIGGER_PCT="80"
MEM_LOG_DIR="$T/mem-logs"
MEM_SESSION_DIR="$T/mem-sessions"
TMP_SWEEP_ENABLED="0"
DOCKER_SWEEP_ENABLED="0"
VAR_TMP_SWEEP_ENABLED="0"
CONF
    cat > "$T/bin/df" <<'DF'
#!/usr/bin/env bash
case "$*" in
    *pcent*) printf 'Use%%\n %s%%\n' "$SELFTEST_DF_PCT" ;;
    *used*)  printf ' Used\n 1000000\n' ;;
    *)       exec /usr/bin/df "$@" ;;
esac
DF
    for tool in docker npm pip uv curl; do printf '#!/usr/bin/env bash\nexit 0\n' > "$T/bin/$tool"; done
    printf '#!/usr/bin/env bash\nexit 1\n' > "$T/bin/pgrep"
    # Опись тревоги меряет du по настоящему диску минутами: подменяем, sudo не пускаем.
    cp "$T/bin/pgrep" "$T/bin/sudo"
    printf '#!/usr/bin/env bash\nprintf "100\\t/\\n"\n' > "$T/bin/du"
    chmod +x "$T/bin/"*

    selftest_fail() { echo "САМОТЕСТ ПРОВАЛЕН: $*"; exit 1; }
    selftest_run() {  # $1 = занятость диска в %; код демона не судим — судится его след
        env -i PATH="$T/bin:/usr/local/bin:/usr/bin:/bin" HOME="$T/root" LC_ALL=C.UTF-8 \
            HARNESS_HOME="$T/root" HARNESS_INSTALL_CONF="$T/install.conf" HARNESS_CONF="$T/harness.conf" \
            SELFTEST_DF_PCT="$1" bash "$HERE/$(basename "${BASH_SOURCE[0]}")" --по-давлению >/dev/null 2>&1 || true
    }

    printf 'x\n' > "$T/mem-logs/old.log"
    printf 'x\n' > "$T/hb/disk-cleanup"
    touch -d '2020-01-01 00:00' "$T/mem-logs/old.log" "$T/hb/disk-cleanup"
    # Копии ротации: старая, чей журнал уже стёрт; свежая; хроника; улика из invariants.yaml; не ротация.
    mkdir -p "$T/proj/harness/config"
    cp "$HERE/../config/retention.yaml" "$HERE/../config/invariants.yaml" "$T/proj/harness/config/"
    # Слой копии назвал свою хронику; «events a.log.1» из двух слов не уносит файл с именем первого слова.
    mkdir -p "$T/root/agent"
    printf 'пути:\n  - {маска: "audit.log", хозяин: "проба", уборщик: "нет", потолок_мб: 1, срок_дней: 0}\n' \
        > "$T/root/agent/retention.local.yaml"
    for name in gone.log.3.gz fresh.log.1 guard_exceptions.log.2.gz backup.log.2.gz gone.log.bak audit.log.1 audit.log \
                gone.log.2026-12-01.jsonl gone.log.1.lock events "events a.log.1"; do
        printf 'x\n' > "$T/log/$name"
        [ "$name" = fresh.log.1 ] || touch -d '2020-01-01 00:00' "$T/log/$name"
    done
    ln -s "$T/log/gone.log.bak" "$T/log/link.log.1"
    touch -h -d '2020-01-01 00:00' "$T/log/link.log.1"
    # Срок запусков и выводов помощников не назначен — не удаляются и старые.
    touch -d '2020-01-01 00:00' "$T/log/old.launch" "$T/log/old.stdout"
    OLD_MTIME=$(stat -c %Y "$T/hb/disk-cleanup")

    # 50% при пороге 80%: убирать нечего, старое остаётся, метку ночной уборки не двигаем.
    selftest_run 50
    [ -e "$T/mem-logs/old.log" ] || selftest_fail "при 50% (порог 80%) удалён старый файл"
    [ "$(stat -c %Y "$T/hb/disk-cleanup")" = "$OLD_MTIME" ] || selftest_fail "при 50% сдвинута метка disk-cleanup"
    # 95%: давление есть, старый файл обязан уйти.
    selftest_run 95
    [ ! -e "$T/mem-logs/old.log" ] || selftest_fail "при 95% старый файл не удалён"
    left=$(cd "$T/log" && ls -- *.log.* | LC_ALL=C sort | tr '\n' ' ')
    [ "$left" = "audit.log.1 backup.log.2.gz fresh.log.1 gone.log.1.lock gone.log.2026-12-01.jsonl gone.log.bak guard_exceptions.log.2.gz link.log.1 " ] \
        || selftest_fail "копии ротации: остались «$left»"
    [ -e "$T/log/audit.log" ] || selftest_fail "хроника из слоя копии удалена"
    [ -e "$T/log/events" ] || selftest_fail "имя с пробелом унесло чужой файл"
    [ -e "$T/log/old.launch" ] && [ -e "$T/log/old.stdout" ] \
        || selftest_fail "запуски и выводы помощников удалены, а срока им не назначено"
    sed -i '/маска: "\*\.launch|\*\.stdout"/,/срок_дней:/s/срок_дней: 0/срок_дней: 14/' \
        "$T/proj/harness/config/retention.yaml"
    selftest_run 95
    [ ! -e "$T/log/old.launch" ] && [ ! -e "$T/log/old.stdout" ] \
        || selftest_fail "срок 14 назначен, а старые запуски и выводы помощников целы"
    echo "САМОТЕСТ ПРОЙДЕН: 50% — не тронуто, 95% — убрано; копии ротации — по сроку, хроники и улики целы"
    exit 0
fi

# ── конфиги ─────────────────────────────────────────────────────────────────
# shellcheck disable=SC1091
source "$HERE/../../scripts/lib/config.sh"
DOCKER=(/bin/sh "$HERE/../../scripts/lib/docker_road.sh")
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { echo "disk-cleanup: нет $INSTALL_CONF — установка не завершена (01-SPEC §0)"; exit 1; }
[ -r "$HARNESS_CONF" ] || { echo "disk-cleanup: нет $HARNESS_CONF — скопируйте harness/config/harness.conf в $(konf_koren)/"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit
: "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}" "${LOG_DIR:?пуст LOG_DIR}"

KEEP_ROLLBACK="${KEEP_ROLLBACK:-2}"          # сколько датированных тегов отката хранить на сервис
LOG_TRUNCATE_MB="${LOG_TRUNCATE_MB:-20}"     # логи контейнеров крупнее — оставлять последний 1 МБ
# Возраст, с которого осиротевший помощник считается брошенным (шаг 6). Сутки:
# живой сеанс столько не держит помощника без родителя.
# 08.08 переменной здесь НЕ БЫЛО, хотя шаг 6 ею пользуется. При `set -u` первая
# же найденная сирота роняла бы скрипт с `unbound variable` — вместе с итогом
# уборки и оповещением «диск всё ещё забит». Проверено больным случаем: до
# правки шаг падал с кодом 1, после — снимает сироту и доходит до конца.
ORPHAN_MIN_AGE_SEC="${ORPHAN_MIN_AGE_SEC:-86400}"
# Шаблон имён вспомогательных процессов инструментария (шаг 6). Дефолт (в
# harness.conf) — помощники плагина памяти claude-mem; имена другие — поменяй
# ТАМ, не здесь: пороги — данные, не код.
ORPHAN_PATTERN="${ORPHAN_PATTERN:-chroma-mcp|claude-mem/[^ ]*/scripts/(mcp-server|worker)}"
# Порог «после уборки всё ещё тесно» — тот же, что у гигиены (harness.conf).
DISK_MAX_PCT="${DISK_MAX_PCT:-85}"
# Порог ПОЧАСОВОЙ уборки по давлению (ключ --по-давлению). Ниже него почасовой
# прогон уходит одной строкой: ночной уборки хватает.
DISK_TRIGGER_PCT="${DISK_TRIGGER_PCT:-80}"
# На сколько пунктов ниже порога карточка о неснятом давлении гасится.
PRESSURE_REARM_PP=5
# С этой занятости владельцу пишут, даже когда предложить нечего (то же число — CRITICAL_PCT у disk-report.py).
DISK_CRITICAL_PCT=95
# Удаление в /tmp включается только данными: умолчание в коде тоже 0.
TMP_SWEEP_ENABLED="${TMP_SWEEP_ENABLED:-0}"
# Уборка docker и /var/tmp включена и без ключа: копия, чей конфиг старше ключа, иначе не
# убирала бы ничего. Обе снимают только своё — по списку своих и маскам создателей
# retention.yaml; нет списка или реестра — не снимается ничего.
# Тома — отдельный выключатель: том может хранить данные, образ и кэш пересобираются.
DOCKER_SWEEP_ENABLED="${DOCKER_SWEEP_ENABLED:-1}"
VAR_TMP_SWEEP_ENABLED="${VAR_TMP_SWEEP_ENABLED:-1}"
# Сети харнеса — отдельный выключатель внутри уборки docker: 0 оставляет образы и контейнеры.
DOCKER_SWEEP_NETWORKS="${DOCKER_SWEEP_NETWORKS:-1}"
DOCKER_SWEEP_VOLUMES="${DOCKER_SWEEP_VOLUMES:-0}"
# Кэш сборки — свой ход и свой ключ: ни уборка docker, ни тома его не включают, и он не включает их.
DOCKER_CACHE_SWEEP_ENABLED="${DOCKER_CACHE_SWEEP_ENABLED:-0}"
DOCKER_CACHE_KEEP_H="${DOCKER_CACHE_KEEP_H:-168}"
DOCKER_CACHE_KEEP_GB="${DOCKER_CACHE_KEEP_GB:-5}"
DOCKER_SWEEP_PROTECT="${DOCKER_SWEEP_PROTECT:-}"
# Список СВОИХ (регулярка по compose-проекту или имени): пустой — боевой ход отказывает.
DOCKER_SWEEP_OWN="${DOCKER_SWEEP_OWN:-}"
DOCKER_IMAGE_KEEP_H="${DOCKER_IMAGE_KEEP_H:-168}"
# Настройкой можно держать больше версий, но не меньше: работающая и два шага отката — предел защиты.
DOCKER_KEEP_VERSIONS="${DOCKER_KEEP_VERSIONS:-3}"
[[ "$DOCKER_KEEP_VERSIONS" =~ ^[0-9]{1,3}$ ]] && [ "$DOCKER_KEEP_VERSIONS" -ge 3 ] || DOCKER_KEEP_VERSIONS=3
DOCKER_IMAGE_PRESSURE_H="${DOCKER_IMAGE_PRESSURE_H:-48}"
DOCKER_STOPPED_KEEP_H="${DOCKER_STOPPED_KEEP_H:-24}"
DOCKER_VOLUME_KEEP_DAYS="${DOCKER_VOLUME_KEEP_DAYS:-14}"

DRY_RUN=0
# Уборка ПО ДАВЛЕНИЮ: тот же код, но прогон молчит, пока диску не тесно. Нужна
# потому, что мусор появляется не по расписанию: 04.10.2026 сборки стенда
# поставки за два часа дали 17,5 ГБ висячих образов, диск ушёл с 69% на 92%, а
# ближайшая ночная уборка была через 17 часов — забитый диск нашёл владелец.
BY_PRESSURE=0
case "${1:-}" in
    --dry-run)      DRY_RUN=1 ;;
    --по-давлению)  BY_PRESSURE=1 ;;
    --опись)        exec python3 "$REPORT" --опись ;;    # только чтение
    "")             : ;;    # обычный ночной прогон
    # Незнакомый ключ ПРОВАЛИВАЛСЯ в настоящую уборку: реестр обещал
    # «--selftest», которого здесь нет, и команда проверки демона чистила диск
    # и трогала метку свежести (ревью кода 13.10.2026, критическое). Отказ
    # называет законные ключи — иначе опечатка стоит настоящей уборки.
    *)              printf 'незнакомый ключ «%s». Законные: --dry-run (показать, ничего не удаляя), --по-давлению (убрать, если диску тесно), --опись (где лежит место), --selftest (проверка на песочнице, боевое не трогает), без ключа — обычный прогон\n' "$1" >&2
                    exit 2 ;;
esac

# `tee` писал и в файл, и в поток, а крон льёт поток в ТОТ ЖЕ файл — каждая
# строка выходила дважды, и лог выглядел так, будто уборка запускалась дважды.
# Пишем только в поток: крон сам направит его в лог, а при ручном запуске видно
# на экране.
# `|| true`: поток журнала может быть закрыт (диск полон) — уборка не должна умирать на строке.
# Поэтому своя, а не lib/say.sh: там printf без `|| true`, и под `set -e` отказ остановил бы уборку.
say() { printf '%s  %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" || true; }
run() {
    if [ "$DRY_RUN" = 1 ]; then
        say "  [пробный запуск] $*"
    else
        # Отказ шага — строка в логе, не молчание и не падение всей уборки.
        "$@" >/dev/null 2>&1 || say "  (шаг не удался: $*)"
    fi
}

# Один прогон за раз (Д-10, единый паттерн демонов): две уборки наперегонки
# делят одни и те же docker-объекты. Лок — сервисный каталог (конвенция К-1б).
LOCK_FILE="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}/disk-cleanup.lock"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>>"$LOCK_FILE"
LOCK_FREE=1; flock -n 9 || LOCK_FREE=0

used_kb() { df --output=used / | tail -1 | tr -d ' '; }
pct()     { df --output=pcent / | tail -1 | tr -d ' %'; }

# Перевзвод тревоги гасит задачу модели; нет писателя — уборка не падает.
alert_task() {
    [ -f "${PROJECT_DIR:-/nonexistent}/scripts/alert-task.py" ] || return 0
    python3 "$PROJECT_DIR/scripts/alert-task.py" "$@" </dev/null >/dev/null 2>&1
}
# Замер занятого места: по нему весть считает, на сколько дней хватит диска.
[ "$DRY_RUN" = 1 ] || python3 "$REPORT" --замер >/dev/null 2>&1 || say "замер места не записан: прогноз роста будет неполным"

# Порядок действий смены: карточка называет его путём, слова в ней короче предела карты.
DISK_ORDER="Порядок: harness/шаблоны-задач/disk-full.md. Опись: python3 scripts/disk-owners.py --показать. Безопасное убери сама, прочее — кнопкой владельца, подбери настройки уборки."
disk_task() {  # --key <ключ> <заголовок> <что случилось>; открытую карточку повтор не плодит. 1 — задачи нет нигде
    local rc=0
    [ -f "${PROJECT_DIR:-/nonexistent}/scripts/alert-task.py" ] || { say "карточка о диске не заведена: нет alert-task.py"; return 1; }
    # Линия — та, над которой смена работает: карточку неактивной линии будильник смене не называет.
    alert_task "$1" "$2" --title "$3" --text "$DISK_ORDER $4" --line "${ACTIVE_LINE:-harness}" || rc=$?
    [ "$rc" != 1 ] || { rc=0; alert_task "$1" "$2" --title "$3" --text "$DISK_ORDER $4" || rc=$?; }
    [ "$rc" = 0 ] || say "карточка о диске не заведена сейчас (alert-task.py: код $rc; 4 — отложена в очередь)"
    [ "$rc" = 0 ] || [ "$rc" = 4 ]
}
# Уборка, оборванная до решения тревоги, молчала бы о полном диске каждый час: под set -e её роняет любой
# непредвиденный отказ шага.
DECIDED=0
unfinished() {
    local rc=$? now_pct
    [ "$DECIDED" = 0 ] && [ "$DRY_RUN" = 0 ] || return 0
    now_pct=$(pct) || return 0
    [ "${now_pct:-0}" -ge "$DISK_MAX_PCT" ] || return 0
    disk_task --key disk-cleanup:full "Диск занят, а уборка не дошла до конца" "Занято ${now_pct}%, уборка оборвалась (код $rc), журнал disk-cleanup.log." || true
}
trap unfinished EXIT
if [ "$LOCK_FREE" = 0 ]; then
    say "прогон уже идёт (лок $LOCK_FILE) — выхожу"
    exit 0
fi

pogasit_disk() { alert_task --resolve disk-cleanup:full || true; }

# Метка почасового прогона СВОЯ и ставится ВСЕГДА, даже когда убирать нечего:
# иначе deadman решит, что прогон умер, ровно в самые здоровые дни. Метку
# ночной уборки почасовой прогон не трогает — у них разные обещания.
if [ "$BY_PRESSURE" = 1 ]; then
    touch "$HEARTBEAT_DIR/disk-pressure"
    NOW_PCT=$(pct)
    # Быстрый рост виден раньше порога: к порогу разбираться было бы поздно.
    if GROWTH=$(python3 "$REPORT" --рост 2>/dev/null); then
        say "по давлению: диск быстро растёт: $GROWTH"
        disk_task --key disk-cleanup:growth "Диск быстро растёт и скоро кончится" "Занято ${NOW_PCT}%. $GROWTH" || true
    else
        alert_task --resolve disk-cleanup:growth || true
    fi
    if [ "$NOW_PCT" -lt "$DISK_TRIGGER_PCT" ]; then
        # Перевзвод тревоги — ДО раннего выхода: почасовой прогон видит спад первым.
        if [ -e "$HEARTBEAT_DIR/disk-alert" ]; then
            rearmed=$(python3 "$REPORT" --тревога --занято "$NOW_PCT" --освобождено 0 2>&1 | head -1) || true
            case "$rearmed" in перевзвод*) say "диск ниже порога, тревога перевзведена" ;; esac
        fi
        # Карточку завела и запасная/недоставленная весть — метки тогда нет;
        # диск в норме гасит её в любом случае (гашение идемпотентно).
        pogasit_disk
        # Не на самом пороге: диск, колеблющийся около него, заводил бы новую карточку на каждом переходе.
        [ "$NOW_PCT" -gt $((DISK_TRIGGER_PCT - PRESSURE_REARM_PP)) ] \
            || alert_task --resolve disk-cleanup:pressure || true
        DECIDED=1
        say "по давлению: занято ${NOW_PCT}% (порог ${DISK_TRIGGER_PCT}%) — убирать нечего"
        exit 0
    fi
    say "по давлению: занято ${NOW_PCT}% при пороге ${DISK_TRIGGER_PCT}% — убираю"
fi

# Реестр удержания: сроки путей $LOG_DIR и маски создателей артефактов (шаги 4, 8, 8б, 8в, 9).
RETENTION="$PROJECT_DIR/harness/config/retention.yaml"
RETENTION_READER="$HERE/../../scripts/check-retention.py"
maski_uborshchika() {  # $1 = уборщик → строки «где<TAB>маска<TAB>потолок_мб» или пусто
    python3 "$RETENTION_READER" --данные "$RETENTION" --маски "$1" 2>/dev/null || true
}

BEFORE_KB=$(used_kb)
say "=== уборка начата (занято ${BEFORE_KB} КБ, $(pct)%) ==="

# Сервер начинает чистым: docker появляется только вместе с продуктом
# (01-SPEC §2). Пока его нет, шаги 1–4 пропускаются С ЗАПИСЬЮ — пропуск,
# неотличимый от сделанного, это молчаливый отказ.
if command -v docker >/dev/null 2>&1; then

# --- 1. Логи контейнеров ------------------------------------------------------
# Предел журнала (log-opts max-size) docker берёт при СОЗДАНИИ контейнера: у созданных раньше
# его нет, и журнал растёт без конца. Подрезаем до последнего мегабайта только их журналы, по
# точному id, и только у своих: docker общий на машину. Свои — имя контейнера или compose-проект подходит под
# DOCKER_SWEEP_OWN, как у docker-sweep.py; ключ пуст — STACK_IMAGES и ещё продукт со стендами. Файлы под
# root, а демон без него, поэтому через вспомогательный контейнер; монтирование каталога docker
# на части машин запрещено или поднимает тревогу наблюдателя, и без нужды его нет. Truncate
# безопасен: docker пишет с O_APPEND. Хвост ждёт в памяти, а не в файле: на полном диске файл не
# записался бы. Первая строка хвоста обрезана и отброшена: на ней `docker logs` встал бы. Отброшена и
# последняя без перевода строки: docker её ещё писал, остаток стирает truncate, и к обрывку приклеилась
# бы следующая. echo закрывает недописанную строку либо добавляет пустую, sed снимает ровно её.
# Возврат — одной записью (dd): docker пишет и в этот миг, а куски разорвали бы его строки.
# Чужой журнал не режется никогда, но названный именем и размером находит своего хозяина. Размер читается
# без монтирования: прямо или под sudo, если он дан.
name_foreign_logs() { # $1 = строки «id имя [проект]» чужих контейнеров без предела
    local id name _project file size root unknown=0
    root=$("${DOCKER[@]}" info --format '{{.DockerRootDir}}' 2>/dev/null) || root=""
    while read -r id name _project; do
        [ -n "$id" ] || continue
        file="$root/containers/$id/$id-json.log"
        size=$(stat -c %s "$file" 2>/dev/null || sudo -n stat -c %s "$file" 2>/dev/null) || size=""
        [[ "$size" =~ ^[0-9]+$ ]] || { unknown=$((unknown + 1)); continue; }
        [ "$size" -le $((LOG_TRUNCATE_MB * 1048576)) ] \
            || say "1. логи контейнеров: чужой журнал $name — $((size / 1048576)) МБ без предела; не режу, max-size ставит его хозяин"
    done <<< "$1"
    [ "$unknown" = 0 ] || say "1. логи контейнеров: размер чужих журналов не узнать: $unknown"
}

trim_container_logs() {
    local root out unlimited foreign names ids count reason id name project unlimited_all own="$DOCKER_SWEEP_OWN"
    if [ -z "$own" ]; then
        # shellcheck disable=SC2086  # список имён через пробел
        own=$(printf '%s\n' ${STACK_IMAGES:-} ${PRODUCT_DIR:+"$PRODUCT_DIR(-.*)?"} | grep . | sed 's/^/^/; s/$/$/' | paste -sd'|' || true)
    fi
    if [ -z "$own" ]; then say "1. логи контейнеров: свои не названы (DOCKER_SWEEP_OWN, STACK_IMAGES, PRODUCT_DIR пусты) — журналов не трогаю"; own='^/$'; fi   # косой черты в имени не бывает: своих нет
    # Отказ docker — не «таких нет»: иначе лежащий docker выглядел бы здоровьем.
    if ! ids=$("${DOCKER[@]}" ps -aq --no-trunc 2>&1); then say "1. логи контейнеров: НЕ проверены: ${ids:0:200}"; return; fi
    # shellcheck disable=SC2086  # id — слова без пробелов
    # Ненулевой код при непустом ответе — контейнер исчез после ps; остальные описаны.
    if ! unlimited_all=$("${DOCKER[@]}" inspect --format '{{if eq .HostConfig.LogConfig.Type "json-file"}}{{if not (index .HostConfig.LogConfig.Config "max-size")}}{{.Id}} {{slice .Name 1}} {{index .Config.Labels "com.docker.compose.project"}}{{end}}{{end}}' \
                $ids 2>/dev/null) && [ -n "$ids" ] && [ -z "$unlimited_all" ]; then
        say "1. логи контейнеров: НЕ проверены, docker inspect отказал"; return
    fi
    unlimited=$(while read -r id name project; do
                    [ -n "$id" ] || continue
                    if [[ "$name" =~ $own || "$project" =~ $own ]]; then echo "$id $name"; fi
                done <<< "$unlimited_all" || true)
    count=$(($(grep -c . <<< "$unlimited_all" || true) - $(grep -c . <<< "$unlimited" || true)))
    [ "$count" = 0 ] || say "1. логи контейнеров: чужих без предела $count — их журналов не трогаю; свой среди них — впиши имя в DOCKER_SWEEP_OWN"
    foreign=$(awk 'NR == FNR {own[$1]; next} !($1 in own)' <(echo "$unlimited") <(echo "$unlimited_all"))
    [ "$LOG_TRUNCATE_MB" = 0 ] || name_foreign_logs "$foreign"
    if [ -z "$unlimited" ]; then say "1. логи контейнеров: своих без предела нет — подрезать нечего"; return; fi
    names=$(cut -d' ' -f2 <<< "$unlimited" | paste -sd' ')
    say "1. логи контейнеров: без предела $names — пересоздай их с log-opts max-size, и подрезка не понадобится"
    if [ "$LOG_TRUNCATE_MB" = 0 ]; then say "1. логи контейнеров: подрезка выключена (LOG_TRUNCATE_MB=0)"; return; fi
    if [ "$DRY_RUN" = 1 ]; then say "1. логи контейнеров: подрезал бы те из них, что крупнее ${LOG_TRUNCATE_MB} МБ"; return; fi
    # Место не угадывается: у docker на своём разделе в /var/lib/docker лежит старое либо ничего.
    root=$("${DOCKER[@]}" info --format '{{.DockerRootDir}}' 2>/dev/null) || root=""
    if [ -z "$root" ]; then say "1. логи контейнеров: НЕ подрезаны, docker не назвал свой каталог"; return; fi
    ids=$(cut -d' ' -f1 <<< "$unlimited")
    # Сценарий постоянный, меняются только доводы: такую команду можно внести в список разрешённых.
    # shellcheck disable=SC2016,SC2086
    out=$("${DOCKER[@]}" run --rm --network none --mount "type=bind,source=$root/containers,target=/c" alpine:3.20 \
        sh -c 'mb=$1; shift; n=0
               for id; do f="/c/$id/$id-json.log"
                   [ -n "$(find "$f" -size "+${mb}M" 2>/dev/null)" ] || continue
                   t=$({ tail -c 1048576 "$f" | tail -n +2; echo; } | sed \$d)
                   truncate -s 0 "$f" || continue
                   n=$((n + 1)); [ -z "$t" ] || printf "%s\n" "$t" | dd of="$f" bs=2M iflag=fullblock oflag=append conv=notrunc 2>/dev/null
               done; echo "$n"' trim "$LOG_TRUNCATE_MB" $ids 2>&1) || true
    count=${out##*$'\n'}
    if [[ "$count" =~ ^[0-9]+$ ]]; then
        say "1. логи контейнеров: подрезано $count файлов крупнее ${LOG_TRUNCATE_MB} МБ, у каждого оставлен последний 1 МБ"
    else
        # Последняя строка отказа docker — подсказка про --help, причина — в строке «docker: …».
        reason=$(grep -m1 '^docker:' <<< "$out" || echo "$count")
        say "1. логи контейнеров: НЕ подрезаны, каталог docker не смонтирован: ${reason:0:200}"
    fi
}
trim_container_logs

# --- 2, 2б, 3. Образы, остановленные контейнеры, кеш сборок -------------------
# Здесь их нет: демон docker общий для всех проектов машины, а голый prune не различает
# своё и чужое. Образы и контейнеры убирает только шаг 10б (docker-sweep.py со списком
# своих); кеш сборок хозяина не имеет, его чистит только шаг 10б-к под своим ключом.

# --- 4. Старые теги отката ----------------------------------------------------
# Маску тегов берём у создателя через реестр (retention.yaml, раздел «создатели»,
# уборщик «шаг 4»): своя копия маски расходится с создателем молча. Теги :<sha12>
# снимает дверь выката (prune_release_tags: она знает живой и «был живым»), здесь они
# только называются.
# Оставляем KEEP_ROLLBACK самых свежих на каждый сервис. :latest и :previous не трогаем.
# Репозиторий отрезается по ПОСЛЕДНЕМУ «:», не первому: у реестра с портом
# (host:5000/img:tag) первое двоеточие сидит внутри имени, и awk -F: считал
# репозиторием «host». Сортировка — целыми строками: префикс-репо у строк
# одинаков, значит сортируются фактически теги.
TAG_MASKS=$(maski_uborshchika "harness/demons/disk-cleanup.sh: шаг 4" | cut -f2 | paste -sd'|')
if [ -z "$TAG_MASKS" ]; then
    say "4. теги отката: маски тегов нет в $RETENTION — шаг пропущен"
else
    TAG_RE=":($TAG_MASKS)\$"
    stale_tags=$(
        "${DOCKER[@]}" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
          | grep -E "$TAG_RE" \
          | sed 's/:[^:]*$//' | sort -u \
          | while read -r repo; do
                "${DOCKER[@]}" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null \
                  | grep -E "$TAG_RE" \
                  | while IFS= read -r img; do
                        [ "${img%:*}" = "$repo" ] && printf '%s\n' "$img"
                    done \
                  | sort -r \
                  | tail -n "+$((KEEP_ROLLBACK + 1))"
            done
    ) || stale_tags=""
    if [ -n "$stale_tags" ]; then
        count=$(printf '%s\n' "$stale_tags" | wc -l)
        printf '%s\n' "$stale_tags" | while read -r tag; do run "${DOCKER[@]}" rmi "$tag"; done
        say "4. теги отката: удалено $count устаревших, оставлено по $KEEP_ROLLBACK свежих на сервис"
    else
        say "4. теги отката: лишних нет (храним по $KEEP_ROLLBACK на сервис)"
    fi
fi
DOOR_TAG_MASK=$(maski_uborshchika "scripts/lib/door_stages.sh: prune_release_tags" | cut -f2 | head -1)
if [ -n "$DOOR_TAG_MASK" ] && [ "${STACK_KEEP_RELEASE_TAGS:-3}" = 0 ]; then
    n=$("${DOCKER[@]}" images --format '{{.Tag}}' 2>/dev/null | grep -cxE "$DOOR_TAG_MASK" || true)
    say "4. теги выката :<sha12>: ${n:-0}; снимает их дверь выката, но STACK_KEEP_RELEASE_TAGS=0 — не снимает никто"
fi

else
    say "1–4. docker не установлен (продукт ещё не начат) — шаги пропущены"
fi

# --- 5. Кеши пакетных менеджеров ----------------------------------------------
# Все три восстанавливаются сами при следующей установке — терять нечего.
command -v npm >/dev/null 2>&1 && run npm cache clean --force
command -v pip >/dev/null 2>&1 && run pip cache purge
command -v uv  >/dev/null 2>&1 && run uv cache prune
say "5. кеши npm / pip / uv вычищены (какие есть)"

# --- 5-а. Каталоги установленных возможностей ---------------------------------
# Крупный набор (мобильная разработка и подобные) приносит свои каталоги отходов:
# снимки экрана, кеш сборок Gradle, скачанные результаты прогонов на реальных
# устройствах. Список лежит в самой возможности — файл `уборка.list` со строками
# «КАТАЛОГ<TAB>ДНЕЙ», и читается ТОЛЬКО у установленных (метка `.установлено`).
#
# Отдельным демоном это делать нельзя: набор демонов сверяется с таблицей §9
# спеки при установке, и лишняя строка crontab считалась бы расхождением.
# Уборка возможности — ДАННЫЕ существующего демона, а не новый демон.
#
# Подстановки в путях — только $HOME и $LOG_DIR, и подставляются они заменой
# строки, а не eval: данные из файла оболочка не исполняет.
CAPS_DIR="${PROJECT_DIR:-}/harness/vozmozhnosti"
caps_cleaned=0
caps_found=0
if [ -n "${PROJECT_DIR:-}" ] && [ -d "$CAPS_DIR" ]; then
    for pack in "$CAPS_DIR"/*/; do
        [ -f "${pack}.установлено" ] || continue
        [ -f "${pack}уборка.list" ] || continue
        caps_found=$((caps_found + 1))
        pack_name=$(basename "$pack")
        while IFS=$'\t' read -r target days; do
            case "$target" in ''|\#*) continue ;; esac
            [ -n "$days" ] || { say "5-а. $pack_name: строка «$target» без числа дней — пропущена"; continue; }
            target="${target//\$HOME/$HOME}"
            target="${target//\$LOG_DIR/$LOG_DIR}"
            if [ ! -d "$target" ]; then
                # Пропуск с адресом: каталога может не быть законно (шаг
                # возможности пропускался), но молчать об этом нельзя.
                say "5-а. $pack_name: $target — каталога нет, чистить нечего"
                continue
            fi
            n=$(find "$target" -type f -mtime "+$days" 2>/dev/null | wc -l)
            if [ "$DRY_RUN" = 1 ]; then
                say "5-а. $pack_name: удалил бы ${n} файлов старше ${days} сут в $target"
            else
                find "$target" -type f -mtime "+$days" -delete 2>/dev/null || \
                    say "5-а. $pack_name: часть файлов в $target не удалилась (права?)"
                say "5-а. $pack_name: удалено ${n} файлов старше ${days} сут в $target"
            fi
            caps_cleaned=$((caps_cleaned + 1))
        done < "${pack}уборка.list"
    done
fi
if [ "$caps_found" = 0 ]; then
    say "5-а. установленных возможностей со своей уборкой нет"
fi

# --- 6. Осиротевшие процессы инструментария -----------------------------------
# 08.08: своп забился на 91%, и крупнейшим держателем оказался НЕ сервис, а
# `chroma-mcp` из плагина памяти Claude Code — 722 МБ, запущен 34 дня назад,
# породивший его сеанс давно умер, а процесс висел на systemd. Третий подобный
# случай за неделю.
#
# Условия сложены так, чтобы под нож не попало ничего живого:
#   * имя из узкого списка помощников (chroma-mcp / mcp-server плагинов);
#   * возраст больше суток;
#   * родитель — systemd (то есть сеанс, который его запустил, умер).
# Живой сеанс держит своих помощников сам, и его родитель — не systemd.
orphans=0
# Шаблон включает и РОДИТЕЛЯ (worker плагина): 08.08 я снял его детей, а он
# через минуту породил трёх новых по 460 МБ. Убирать надо того, кто плодит.
for pid in $(pgrep -f "$ORPHAN_PATTERN" 2>/dev/null || true); do
    ppid=$(awk '{print $4}' "/proc/$pid/stat" 2>/dev/null) || continue
    [ "$ppid" = "1" ] || continue
    # Оболочка помощником не бывает: под шаблон может попасть чужая командная
    # строка, просто упоминающая имя (проверка 08.08 поймала собственный pgrep).
    comm=$(cat "/proc/$pid/comm" 2>/dev/null) || continue
    case "$comm" in bash|sh|dash|zsh|pgrep|grep) continue ;; esac
    age=$(ps -o etimes= -p "$pid" 2>/dev/null | tr -d ' ') || continue
    [ -n "$age" ] && [ "$age" -gt "$ORPHAN_MIN_AGE_SEC" ] || continue
    swap_kb=$(awk '/VmSwap/{print $2}' "/proc/$pid/status" 2>/dev/null) || swap_kb=0
    say "6. осиротевший помощник pid=$pid (${age}с, своп ${swap_kb:-0} КБ) — снимаю"
    # Вежливо, потом жёстко: TERM → подождать до 5 с → KILL, если не ушёл.
    # Сразу KILL нельзя (процесс не сбросит состояние), только TERM — мало:
    # зависший в свопе помощник TERM игнорирует и висит дальше.
    run kill "$pid"
    if [ "$DRY_RUN" = 0 ]; then
        for _ in 1 2 3 4 5; do
            kill -0 "$pid" 2>/dev/null || break
            sleep 1
        done
        if kill -0 "$pid" 2>/dev/null; then
            say "  pid=$pid не ушёл по TERM за 5с — добиваю KILL"
            run kill -9 "$pid"
        fi
    fi
    orphans=$((orphans + 1))
done
if [ "$orphans" = 0 ]; then say "6. осиротевших помощников нет"; fi

# --- 7. Побочный продукт службы истории разговоров -----------------------------
# Замер 08.08 (владелец спросил «что лежит мёртвым грузом»): служба истории
# накопила 148 МБ собственных логов в 76 файлах — ротации у неё нет вообще, —
# и 775 МБ стенограмм наблюдательских сессий: 479 файлов меньше чем за месяц,
# примерно 26 МБ в день. Знания службы хранятся не в них, а в её базе; это
# именно отходы, и их не убирал никто.
#
# Возраст, а не размер: свежие нужны для разбора «что было вчера».
# Каталоги ЗАДАЮТСЯ в harness.conf: пустые, пока служба памяти не поставлена.
MEM_LOGS_KEEP_D="${MEM_LOGS_KEEP_D:-14}"
MEM_SESSIONS_KEEP_D="${MEM_SESSIONS_KEEP_D:-7}"
# Каталоги — переменными, чтобы больной случай можно было построить на подделке,
# не дожидаясь двух недель и не рискуя настоящими файлами.
MEM_LOG_DIR="${MEM_LOG_DIR:-}"
MEM_SESSION_DIR="${MEM_SESSION_DIR:-}"

# Подпись включает НОМЕР шага: вшитая «7.» внутри заставила бы копировать всю
# функцию ради восьмого шага — так и случилось 10.09.2026, ревью поймало дубль.
clean_old() {   # каталог, шаблон, дни, подпись (с номером шага)
    dir="$1"; pattern="$2"; days="$3"; label="$4"
    # Ненастроенный шаг обязан оставить след, иначе он неотличим от сделанного.
    [ -n "$dir" ] || { say "$label: КАТАЛОГ НЕ ЗАДАН — шаг не работает, задайте его"; return; }
    [ -d "$dir" ] || { say "$label: каталога $dir нет — пропускаю"; return; }
    n=$(find "$dir" -maxdepth 1 -name "$pattern" -type f -mtime "+$days" 2>/dev/null | wc -l)
    if [ "${n:-0}" = 0 ]; then say "$label: старше ${days} дн. нет"; return; fi
    mb=$(find "$dir" -maxdepth 1 -name "$pattern" -type f -mtime "+$days" -printf '%s\n' 2>/dev/null \
         | awk '{s+=$1} END {printf "%.0f", s/1048576}')
    say "$label: удаляю ${n} файлов старше ${days} дн. (${mb:-0} МБ)"
    if [ "$DRY_RUN" = 1 ]; then
        say "  [пробный запуск] find $dir -maxdepth 1 -name '$pattern' -mtime +$days -delete"
    else
        find "$dir" -maxdepth 1 -name "$pattern" -type f -mtime "+$days" -delete 2>/dev/null || true
    fi
}

# То же, что clean_old, но с чёрным списком имён (регэксп для grep -Ev).
# Отдельная функция, а не флаг: у семи вызовов clean_old исключений нет вовсе,
# и лишний позиционный параметр читался бы хуже, чем имя, называющее разницу.
clean_old_except() { # каталог, шаблон, дни, подпись, регэксп-исключение[, регэксп имени целиком]
    dir="$1"; pattern="$2"; days="$3"; label="$4"; skip="$5"; only="${6:-.*}"
    [ -d "$dir" ] || { say "$label: каталога $dir нет — пропускаю"; return; }
    # Имя идёт строкой: с переводом строки внутри оно назвало бы чужой файл.
    list=$(find "$dir" -maxdepth 1 -name "$pattern" ! -name $'*\n*' -type f -mtime "+$days" 2>/dev/null \
           | grep -E "/($only)$" | grep -Ev "/($skip)$" || true)
    n=$(printf '%s' "$list" | grep -c . || true)
    if [ "${n:-0}" = 0 ]; then say "$label: старше ${days} дн. нет"; return; fi
    # Файл мог исчезнуть после поиска: отказ stat под pipefail оборвал бы всю уборку.
    mb=$(printf '%s\n' "$list" | xargs -r -d '\n' stat -c '%s' 2>/dev/null | awk '{s+=$1} END {printf "%.0f", s/1048576}') || true
    say "$label: удаляю ${n} файлов старше ${days} дн. (${mb:-0} МБ)"
    if [ "$DRY_RUN" = 1 ]; then
        say "  [пробный запуск] удаление не выполняется"
    else
        printf '%s\n' "$list" | xargs -r -d '\n' rm -f 2>/dev/null || true
    fi
}

clean_old "$MEM_LOG_DIR"     '*.log'   "$MEM_LOGS_KEEP_D"     "7. логи службы истории"
clean_old "$MEM_SESSION_DIR" '*.jsonl' "$MEM_SESSIONS_KEEP_D" "7. стенограммы наблюдателя"

# ── 8. Логи харнеса ─────────────────────────────────────────────────────────
# У пути записи обязан быть ХОЗЯИН: до этого шага 1185 одноразовых логов
# прогонов (33 МБ) не убирал никто, а гейт удержания уже называл этого хозяина
# по имени — то есть обещал уборку, которой не было. Срок берётся ОТТУДА ЖЕ,
# из harness/config/retention.yaml: два источника разъехались бы молча.
srok_iz_retention() {  # $1 = маска; печатает срок_дней или пусто
    [ -r "$RETENTION" ] || return 0
    python3 "$RETENTION_READER" --данные "$RETENTION" --срок "$1" 2>/dev/null || true
}
LOG_KEEP=$(srok_iz_retention '*.log')
if [ -n "$LOG_KEEP" ] && [ "$LOG_KEEP" -gt 0 ] 2>/dev/null; then
    # Хроники не трогаем НИКОГДА (ревью 10.09.2026): guard_exceptions.log —
    # единственный след fail-open сторожа, install-*.log — протокол приёмки.
    # Их политика в retention.yaml стоит отдельной строкой со сроком 0.
    n_chr=$(find "$LOG_DIR" -maxdepth 1 -type f -mtime "+$LOG_KEEP" \
            \( -name 'guard_exceptions.log' -o -name 'install-*.log' -o -name 'rotation-forced.log' \) \
            2>/dev/null | wc -l)
    [ "${n_chr:-0}" -gt 0 ] && say "8. хроник старше ${LOG_KEEP} дн: ${n_chr} — не трогаю (история, не мусор)"
    # Журналы, названные в invariants.yaml, — улики жизни механизмов: покрытие
    # ищет в них след срабатывания. Удалив их по сроку, уборка сама и создала бы
    # красное «следа нет» ровно в день, когда след становится обязателен
    # (ревью 10.09.2026). Список читается ОТТУДА ЖЕ, а не переписывается сюда.
    INV="$PROJECT_DIR/harness/config/invariants.yaml"
    KEEP_LOGS=$(python3 -c "
import sys, re
sys.path.insert(0, sys.argv[2])
import copy_layer
d = copy_layer.load_registry('invariants', sys.argv[1])
имена = {i.get('журнал') for i in d['инварианты'] if str(i.get('журнал','')).endswith('.log')}
print('|'.join(sorted(re.escape(n) for n in имена if n)))" "$INV" "$HERE/../../scripts/lib" 2>/dev/null) || KEEP_LOGS="?"
    # Хроники со сроком 0 называет и слой копии: срок «*.log» на них не действует.
    CHRONICLES=$(python3 "$RETENTION_READER" --данные "$RETENTION" --хроники 2>/dev/null) || CHRONICLES=""
    # Без списков улики и хроники не отличить от мусора: чистить нечем, но и уборку это не роняет.
    if [ "$KEEP_LOGS" = "?" ] || [ -z "$CHRONICLES" ]; then
        say "8. логи харнеса: список улик из $INV или хроник из $RETENTION не прочитан — не чищу"
    else
        KEPT_LOGS="guard_exceptions\.log|install-.*\.log|rotation-forced\.log|$CHRONICLES${KEEP_LOGS:+|$KEEP_LOGS}"
        clean_old_except "$LOG_DIR" '*.log' "$LOG_KEEP" "8. логи харнеса" "$KEPT_LOGS"
        # logrotate считает копии живого журнала, а копии стёртого не видит, и без root его не позвать.
        # Только номерные копии ротации: прочее под «*.log.*» бывает замком или рабочим файлом.
        ROTATED_KEEP=$(srok_iz_retention '*.log.*')
        if [ "${ROTATED_KEEP:-0}" -gt 0 ]; then
            clean_old_except "$LOG_DIR" '*.log.[0-9]*' "$ROTATED_KEEP" "8. копии ротации" \
                "$KEPT_LOGS|($KEPT_LOGS)\.[0-9].*" '.*\.log\.[0-9]{1,3}(\.gz)?'
        fi
    fi
else
    say "8. срок хранения логов не прочитался из $RETENTION — шаг пропущен"
fi

# ── 8б. Журнал потерь ───────────────────────────────────────────────────────
# lost.jsonl растёт без предела строками mangled: каждое событие с вычищенным значением
# оставляет строку. Сворачивает его писатель (events.py: lost и ack — как есть, повторы
# mangled — строкой с числом), потолок — из реестра создателей.
LOST_CAP=$(maski_uborshchika "harness/demons/disk-cleanup.sh: шаг 8б" | cut -f3 | head -1)
if [ -z "$LOST_CAP" ]; then
    say "8б. журнал потерь: потолка нет в $RETENTION — шаг пропущен"
elif [ "$DRY_RUN" = 1 ]; then
    say "8б. журнал потерь: [пробный запуск] events.py lost --свернуть $LOST_CAP"
else
    say "8б. журнал потерь: $(python3 "$HERE/../../scripts/events.py" lost --свернуть "$LOST_CAP" 2>&1 | head -1)"
fi

# ── 8в. Копии перед обновлением ─────────────────────────────────────────────
# Обновление кладёт в $BACKUP_DIR целый пакет. Остаются BACKUP_UPDATE_KEEP новейших целых;
# что целое и что лишнее, решает scripts/lib/copy_seal.py. Копию, которую назвала
# незаконченная постановка, она не отдаёт никогда. Меньше двух держать нельзя: откат снимает
# свою копию и лишь потом читает прежнюю. Брошенные обрывки (.part) уходят первыми, если
# обновление сейчас не идёт.
clean_update_copies() {  # $1 = каталог копий, $2 = маска
    local dir="$1" mask="$2" keep="${BACKUP_UPDATE_KEEP:-2}" extra name judge="$HERE/../../scripts/lib/copy_seal.py" dead="" update_lock
    if [ ! -d "$dir" ]; then say "8в. копии обновлений: каталога «$dir» нет — пропускаю"; return; fi
    # Замок держим до конца удаления: обновление, начатое посреди него, подождёт или откажет само.
    mkdir -p "$LOG_DIR/locks"; exec {update_lock}>> "$LOG_DIR/locks/update.lock"
    if ! flock -n "$update_lock"; then say "8в. копии обновлений: обновление идёт — не снято ничего"; exec {update_lock}>&-; return; fi
    if [ "$keep" = 1 ] || ! extra=$(python3 "$judge" surplus "$dir" "$mask" "$keep" --records "$dir/раскладка"); then
        say "8в. копии обновлений: BACKUP_UPDATE_KEEP=«$keep» (нужно целое от 2) или каталог либо запись обновления не прочитаны — не снято ничего"; exec {update_lock}>&-; return
    fi
    dead=$(python3 "$judge" parts "$dir" "$mask" --records "$dir/раскладка") || dead=""
    while IFS= read -r name; do
        [ -d "$dir/$name" ] && [ -n "$name" ] || continue
        if [ "$DRY_RUN" = 1 ]; then say "8в. копии обновлений: убрал бы $name"; continue; fi
        rm -rf --one-file-system -- "${dir:?}/${name:?}" 2>/dev/null || true
        if [ -e "$dir/$name" ]; then say "8в. копии обновлений: НЕ УДАЛОСЬ убрать $dir/$name (права?)"
        else say "8в. копии обновлений: убрана $name (лишняя или брошенная)"; fi
    done <<< "$dead"$'\n'"$extra"
    exec {update_lock}>&-
}
UPDATE_MASK=$(maski_uborshchika "harness/demons/disk-cleanup.sh: шаг 8в" | head -1 | cut -f2)
if [ -z "$UPDATE_MASK" ] || [ -z "${BACKUP_DIR:-}" ]; then
    say "8в. копии обновлений: нет маски в $RETENTION или пуст BACKUP_DIR — шаг пропущен"
else
    clean_update_copies "$BACKUP_DIR" "$UPDATE_MASK"
fi

# ── 8г. Копии настроек перед правкой ────────────────────────────────────────
# Писатели настроек кладут копию <имя>.<ГГГГММДД-ЧЧММСС> перед каждой записью; откат берёт
# новейшие. По умолчанию (0) не удаляется ничего: копии — данные, срок им назначает владелец.
# Число задано — на каждое имя остаётся столько новейших по дате в имени и всё моложе суток;
# имя другой формы человек дал сам — его не трогаем.
clean_conf_copies() {  # $1 = каталог копий
    local dir="$1" keep="${CONF_COPIES_KEEP:-0}" day_ago extra name n
    [ -d "$dir" ] || return 0
    if [ "$keep" = 0 ]; then say "8г. копии настроек: уборка выключена (CONF_COPIES_KEEP=0)"; return; fi
    if ! [[ "$keep" =~ ^[1-9][0-9]*$ ]]; then say "8г. копии настроек: CONF_COPIES_KEEP=«$keep» — не снято ничего"; return; fi
    day_ago=$(date -d '-1 day' +%Y%m%d-%H%M%S)
    extra=$(find "$dir" -maxdepth 1 -type f -printf '%f\n' \
        | LC_ALL=C sed -nE 's/^(.+)\.([0-9]{8}-[0-9]{6})$/\2\t\1/p' | LC_ALL=C sort -r \
        | LC_ALL=C awk -F'\t' -v keep="$keep" -v young="$day_ago" '++seen[$2] > keep && $1 < young { print $2 "." $1 }')
    n=$(grep -c . <<< "$extra" || true)
    if [ "$n" = 0 ]; then say "8г. копии настроек: лишних нет (храним по $keep на файл)"; return; fi
    if [ "$DRY_RUN" = 1 ]; then say "8г. копии настроек: убрал бы $n, по $keep новейших на файл остаётся"; return; fi
    while IFS= read -r name; do rm -f -- "${dir:?}/${name:?}" || true; done <<< "$extra"
    say "8г. копии настроек: убрано $n, оставлено по $keep новейших на файл"
}
clean_conf_copies "$LOG_DIR/панель-копии"

# ── 8д. Метки «уже сказано» хука конца хода ─────────────────────────────────
# Своя у каждой сессии (scripts/hooks/stop_reminder.sh). Срок 0 в реестре — не удалять.
RUNS_KEEP=$(srok_iz_retention '*.launch|*.stdout')
if [ "${RUNS_KEEP:-0}" -gt 0 ] 2>/dev/null; then
    clean_old "$LOG_DIR" '*.launch' "$RUNS_KEEP" "8е. запуски помощников"
    clean_old "$LOG_DIR" '*.stdout' "$RUNS_KEEP" "8е. выводы помощников"
else
    say "8е. запуски и выводы помощников: срок в $RETENTION 0 или не прочитан — не снято ничего"
fi
SEEN_KEEP=$(srok_iz_retention 'stop-reminder*.seen')
if [ -n "$SEEN_KEEP" ] && [ "$SEEN_KEEP" -gt 0 ] 2>/dev/null; then
    clean_old "$LOG_DIR" 'stop-reminder*.seen' "$SEEN_KEEP" "8д. метки конца хода"
else
    say "8д. метки конца хода: срок в $RETENTION 0 или не прочитан — не снято ничего"
fi

# ── 9. Секреты из канала ────────────────────────────────────────────────────
# Ключ, который владелец прислал в канал, агент перекладывает на место
# (`secret-intake.py --переложить` удаляет копию). Забытая копия — второй
# экземпляр секрета, держать её вечно незачем. Срок — оттуда же, где политика.
# Удаление непереложенного ключа владелец узнаёт сам: иначе он считал бы, что
# ключ в работе. Удаление остаётся — второй экземпляр секрета хуже повторной
# присылки.
skazat_vladeltsu() {  # текст
    local -x HARNESS_SENDER=harness/demons/disk-cleanup.sh
    if [ "$DRY_RUN" = 1 ]; then say "  [пробный запуск] владельцу: $1"; return 0; fi
    if [ -x "${PROJECT_DIR:-/nonexistent}/scripts/tg_send.sh" ] \
       && "$PROJECT_DIR/scripts/tg_send.sh" "$1" --вид авария >/dev/null 2>&1; then
        say "  владельцу сказано (tg_send.sh)"
    else
        say "  владельцу НЕ сказано: дверь tg_send.sh недоступна или отказала: $1"
    fi
}
ubrat_sekrety_kanala() {  # каталог, дни
    local dir="$1" days="$2" metki
    if [ -d "$dir" ]; then
        metki=$(find "$dir" -maxdepth 1 -type f -mtime "+$days" -printf '%f ' 2>/dev/null || true)
        if [ -n "$metki" ]; then
            say "9. секреты из канала: не переложены за ${days} дн. — сообщения ${metki% }"
            skazat_vladeltsu "Ключ из канала (сообщения ${metki% }) не переложен за ${days} дн. — удалён. Нужен — пришли заново."
        fi
    fi
    clean_old "$dir" '*' "$days" "9. секреты из канала"
}
SECRET_KEEP=$(srok_iz_retention 'inbox/секреты/*')
if [ -n "$SECRET_KEEP" ] && [ "$SECRET_KEEP" -gt 0 ] 2>/dev/null; then
    ubrat_sekrety_kanala "$LOG_DIR/inbox/секреты" "$SECRET_KEEP"
else
    say "9. срок хранения секретов из канала не прочитался из $RETENTION — шаг пропущен"
fi

# ── 10. Уборка /tmp ─────────────────────────────────────────────────────────
# Отдельный ход со своим журналом и карантином (scripts/tmp-sweep.py): правила и
# защита — в его данных. Отказ уборки /tmp не останавливает остальную уборку.
# Дверь для стенда проб: без неё проба тревоги гнала бы боевую уборку по боевому /tmp.
if [ "$TMP_SWEEP_ENABLED" = 1 ]; then
    TMP_SWEEP="${TMP_SWEEP_SCRIPT:-$HERE/../../scripts/tmp-sweep.py}"
    TMP_MODE="--ночь"
    [ "$BY_PRESSURE" = 1 ] && TMP_MODE="--давление"
    TMP_ARGS=("$TMP_MODE")
    [ "$DRY_RUN" = 1 ] && TMP_ARGS+=(--dry-run)
    python3 "$TMP_SWEEP" "${TMP_ARGS[@]}" || say "10. уборка /tmp отказала (код $?)"
    # 10в. Снимки ворот (~/gates-snapshots) — тоже временное, тот же выключатель: без
    # прогона ворот их никто не убирал. Самый свежий остаётся (gates-snapshot.sh).
    # Дверь — для стенда проб, как у TMP_SWEEP_SCRIPT.
    if [ "$DRY_RUN" != 1 ]; then
        SNAP_OUT="$(bash "${GATES_SNAPSHOT_SCRIPT:-$HERE/../../scripts/gates-snapshot.sh}" --убрать 2>&1)" \
            || SNAP_OUT="уборка снимков ворот отказала (код $?): $SNAP_OUT"
        say "10в. $SNAP_OUT"
    fi
else
    say "10. уборка /tmp выключена (TMP_SWEEP_ENABLED=0)"
fi

# ── 10а. Уборка /var/tmp ────────────────────────────────────────────────────
# Только имена, объявленные создателями в retention.yaml (scripts/persistent-tmp-sweep.py).
# Дверь VAR_TMP_SWEEP_SCRIPT — для стенда проб.
if [ "$VAR_TMP_SWEEP_ENABLED" = 1 ] || [ "$DRY_RUN" = 1 ]; then
    VAR_TMP_ARGS=(--ночь)
    [ "$BY_PRESSURE" = 1 ] && VAR_TMP_ARGS=(--давление)
    if [ "$DRY_RUN" = 1 ]; then VAR_TMP_ARGS+=(--dry-run); else VAR_TMP_ARGS+=(--разрешено); fi
    python3 "${VAR_TMP_SWEEP_SCRIPT:-$HERE/../../scripts/persistent-tmp-sweep.py}" "${VAR_TMP_ARGS[@]}" \
        --реестр "$RETENTION" || say "10а. уборка /var/tmp отказала (код $?)"
else
    say "10а. уборка /var/tmp выключена (VAR_TMP_SWEEP_ENABLED=0)"
fi

# ── 10б. Уборка docker ──────────────────────────────────────────────────────
# Свой ход со своим журналом (scripts/docker-sweep.py). Дверь DOCKER_SWEEP_SCRIPT — для
# стенда проб: без неё проба гнала бы боевую уборку по боевому docker. Под выключателем 0
# ход не зовётся вовсе, а --dry-run демона даёт сухой ход без права удалять.
if [ "$DOCKER_SWEEP_ENABLED" = 1 ] || [ "$DRY_RUN" = 1 ]; then
    if [ "$DOCKER_SWEEP_ENABLED" = 1 ] || command -v docker >/dev/null 2>&1; then
        DOCKER_SWEEP="${DOCKER_SWEEP_SCRIPT:-$HERE/../../scripts/docker-sweep.py}"
        DOCKER_MODE="--ночь"
        [ "$BY_PRESSURE" = 1 ] && DOCKER_MODE="--давление"
        DOCKER_ARGS=("$DOCKER_MODE" --образы-ч "$DOCKER_IMAGE_KEEP_H"
                     --образы-давление-ч "$DOCKER_IMAGE_PRESSURE_H"
                     --контейнеры-ч "$DOCKER_STOPPED_KEEP_H" --хранить-версий "$DOCKER_KEEP_VERSIONS"
                     --тома-дней "$DOCKER_VOLUME_KEEP_DAYS" --свои "$DOCKER_SWEEP_OWN"
                     --метки "$LOG_DIR/уборка-docker-метки.json")
        [ "$DOCKER_SWEEP_NETWORKS" = 1 ] && DOCKER_ARGS+=(--реестр "$RETENTION")
        [ -n "$DOCKER_SWEEP_PROTECT" ] && DOCKER_ARGS+=(--защита "$DOCKER_SWEEP_PROTECT")
        [ "$DOCKER_SWEEP_VOLUMES" = 1 ] && DOCKER_ARGS+=(--тома)
        if [ "$DRY_RUN" = 1 ]; then DOCKER_ARGS+=(--dry-run); else DOCKER_ARGS+=(--разрешено); fi
        HARNESS_LOG_DIR="$LOG_DIR" python3 "$DOCKER_SWEEP" "${DOCKER_ARGS[@]}" || say "10б. уборка docker отказала (код $?)"
    fi
else
    say "10б. уборка docker выключена (DOCKER_SWEEP_ENABLED=0)"
fi

# ── 10б-к. Кэш сборки docker ────────────────────────────────────────────────
# После 10б: снятый образ отпускает свои слои кэша. Сколько вернёт выключенный ключ, говорит
# тревога диска (disk-report.py).
if [ "$DOCKER_CACHE_SWEEP_ENABLED" = 1 ]; then
    CACHE_ARGS=(--кэш --срок-ч "$DOCKER_CACHE_KEEP_H" --оставить-гб "$DOCKER_CACHE_KEEP_GB")
    if [ "$DRY_RUN" = 1 ]; then CACHE_ARGS+=(--dry-run); else CACHE_ARGS+=(--разрешено); fi
    HARNESS_LOG_DIR="$LOG_DIR" python3 "${DOCKER_SWEEP_SCRIPT:-$HERE/../../scripts/docker-sweep.py}" "${CACHE_ARGS[@]}" \
        || say "10б-к. чистка кэша сборки отказала (код $?)"
else
    say "10б-к. чистка кэша сборки выключена (DOCKER_CACHE_SWEEP_ENABLED=0)"
fi

# --- итог ---------------------------------------------------------------------
AFTER_KB=$(used_kb)
FREED_MB=$(( (BEFORE_KB - AFTER_KB) / 1024 ))
# Диск рос быстрее, чем шла уборка: освобождено ноль, а не «-0».
[ "$FREED_MB" -gt 0 ] || FREED_MB=0
say "=== уборка завершена: освобождено ${FREED_MB} МБ, занято $(pct)% ==="

# Уборка по давлению, не снявшая давления, не «завершена»: место держит то, чего она не трогает.
# До DISK_MAX_PCT владельцу не пишем — разбирает смена, по карточке; выше карточку заводит тревога.
if [ "$BY_PRESSURE" = 1 ] && [ "$DRY_RUN" = 0 ] && [ "$(pct)" -ge "$DISK_TRIGGER_PCT" ]; then
    BIGGEST=$(python3 "$REPORT" --крупнейшее 2>/dev/null) || BIGGEST="крупнейшее не названо: disk-report.py отказал"
    STUCK="давление не снято: занято $(pct)% при пороге ${DISK_TRIGGER_PCT}%, освобождено ${FREED_MB} МБ; ${BIGGEST}"
    say "по давлению: $STUCK"
    [ "$(pct)" -ge "$DISK_MAX_PCT" ] \
        || disk_task --key disk-cleanup:pressure "Уборка по давлению не освобождает диск" "$STUCK" || true
fi

# ── Опись: чьё место ────────────────────────────────────────────────────────
# Раз в сутки, по частям и только на спокойном сервере; весть ниже берёт готовое и сама не меряет.
# В почасовой прогон опись попадает, лишь когда диску тесно: в норме хватает ночи.
if [ "$DRY_RUN" = 0 ]; then
    OWNERS_OUT=$(nice -n 19 ionice -c 3 python3 "$HERE/../../scripts/disk-owners.py" --обход 2>&1) \
        || OWNERS_OUT="опись диска отказала (код $?): ${OWNERS_OUT:0:300}"
    say "11. $OWNERS_OUT"
fi

# Оповещение владельцу. Успех только при ok:true (норма 01-SPEC §7). Отказ
# двери (правила сторожа канала или сбой транспорта) — недоставка, а не повод её
# обойти: прямой путь ниже — только когда двери нет вовсе.
tg_send() {
    local -x HARNESS_SENDER=harness/demons/disk-cleanup.sh
    local text="$1"
    if [ -x "${PROJECT_DIR:-/nonexistent}/scripts/tg_send.sh" ]; then
        "$PROJECT_DIR/scripts/tg_send.sh" "$text" --вид авария >/dev/null && return 0
        say "tg_send.sh отказал — оповещение не доставлено"
        return 1
    fi
    # shellcheck source=../../scripts/lib/channel_send.sh
    source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/channel_send.sh"
    channel_send_direct "$HARNESS_SENDER" "$text"
}

# Разбирает диск смена, поэтому сперва карточка ей. Владельцу уходит только список с кнопками или срочное
# (95 %): весть «занято, ждёт слова» работы не двигает.
# Решение тревоги — у disk-report.py: одна весть на пересечение порога, повтор по
# метке, перевзвод при спаде. Метка пишется только после того, как канал принял
# весть: недоставленная обязана повториться.
NOW_PCT=$(pct)
DECIDED=1
NO_TASK_TEXT="Автоуборка отработала, но диск всё ещё занят на ${NOW_PCT}%. Освободить удалось ${FREED_MB} МБ — нужен разбор вручную."
if [ "$DRY_RUN" = 0 ]; then
    rc=0
    DECISION=$(python3 "$REPORT" --тревога --занято "$NOW_PCT" --освобождено "$FREED_MB" 2>&1) || rc=$?
    first=${DECISION%%$'\n'*}
    case "$rc:$first" in
        0:весть*)
            disk_task --key disk-cleanup:full "Диск занят после уборки" "Занято ${NOW_PCT}% при пороге ${DISK_MAX_PCT}%. Список с кнопками владельцу уходит сейчас." || true
            say "ВНИМАНИЕ: после уборки занято ${NOW_PCT}% (порог ${DISK_MAX_PCT}%) — шлю оповещение (${first})"
            if tg_send "${DECISION#*$'\n'}"; then
                python3 "$REPORT" --отправлено --занято "$NOW_PCT" >/dev/null 2>&1 || say "метка тревоги не записалась"
                say "оповещение доставлено (ok:true)"
                say "$(python3 "$REPORT" --кнопки 2>&1 | paste -sd';' || true)"
            else
                say "оповещение НЕ доставлено — весть отложена до следующего прогона"
                exit 1
            fi ;;
        4:задача*)
            say "${first}: разбирает смена"
            disk_task --key disk-cleanup:full "Диск занят после уборки" "Занято ${NOW_PCT}% при пороге ${DISK_MAX_PCT}%, владельцу предложить пока нечего." \
                || { tg_send "$NO_TASK_TEXT" || exit 1; } ;;
        3:молчу*)     say "${first#молчу: }"
            # Закрытая карточка при полном диске — не конец работы: заводится новая; открытую повтор не плодит.
            disk_task --key disk-cleanup:full "Диск всё ещё занят" "Занято ${NOW_PCT}% при пороге ${DISK_MAX_PCT}%, список владельцу уже ушёл." || true ;;
        3:перевзвод*) say "диск ниже порога, тревога перевзведена"; pogasit_disk ;;
        3:*)          [ "$NOW_PCT" -ge "$DISK_MAX_PCT" ] || pogasit_disk ;;
        *)
            # Поломку разбирает смена. Владельца поднимают диск, который вот-вот встанет, и задача, которую
            # завести не удалось: иначе о полном диске не узнал бы никто.
            say "решение тревоги сломано: ${first}"
            if [ "$NOW_PCT" -ge "$DISK_MAX_PCT" ]; then
                raised=1
                disk_task --key disk-cleanup:full "Диск занят, а решение тревоги сломано" "Занято ${NOW_PCT}%, disk-report.py отказал." || raised=0
                [ "$raised" = 1 ] && [ "$NOW_PCT" -lt "$DISK_CRITICAL_PCT" ] || tg_send "$NO_TASK_TEXT" || exit 1
            fi ;;
    esac
fi

# Метка heartbeat — только при успешном завершении (пробный запуск не в счёт:
# он ничего не убирал, засчитывать его страховкой нельзя).
[ "$DRY_RUN" = 1 ] || touch "$HEARTBEAT_DIR/disk-cleanup"
