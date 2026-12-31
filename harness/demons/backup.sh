#!/usr/bin/env bash
#
# backup.sh — ежесуточные дампы того, что не восстановить переустановкой.
#
# Что держит: невоспроизводимое состояние сервера. Код переживёт что угодно
# в git-remote, а вот память проекта, handover, паспорт установки и crontab
# живут в одном экземпляре на этой машине — их потеря означает потерю
# контекста агента, и заметили бы её только в момент, когда нужно
# восстанавливаться.
#
# Что дампится:
#   1. $PROJECT_DIR как git bundle (вся история одним файлом) — если это репо;
#   2. память/ + docs/handover/ + STATE.md + dev-map.yaml — tar поверх bundle:
#      bundle несёт только закоммиченное, а память меняется чаще коммитов;
#   2б. следы живой проверки ($LIVE_CHECK_TRACE_ROOT, пусто — $LOG_DIR/живая-проверка):
#      они вне репозитория, bundle их не несёт;
#   2в. сообщения владельца: журналы канала и $LOG_DIR/inbox, кроме inbox/секреты;
#   3. crontab пользователя агента (расписание демонов — 01-SPEC §9);
#   4. /etc/harness (паспорт установки + пороги механики);
#   5. базы продукта — по списку BACKUP_DBS из harness.conf; пустой список —
#      база продукта по данным установки (STACK_DB_DUMP_CMD, compose PRODUCT_PATH),
#      не нашлась и там — честная строка в лог.
#
# Откуда взят: собран для стартового пакета по нормам UNIFIED/08 (мягкий
# отказ оставляет след; успех — проверенный, не заявленный).
# Чем доказывается: прогоном на приёмке (01-SPEC §9) — в $BACKUP_DIR
# появляется датированный каталог, bundle раскрывается обратно
# (git clone из bundle), tar листается; ротация — подделкой старого каталога.
# Целостность каждого ночного прогона скрипт проверяет сам: git bundle verify
# и tar -tzf (секунда работы; битый архив — отказ шага, не «бэкап есть»).
#
# Запуск: cron, ночью, от имени $AGENT_USER.
set -euo pipefail
# Копии несут данные покупателей: права ставит механизм, а не umask вызывающего
# (cron и ручной запуск ходят с 022). Каталоги выйдут 700, файлы 600.
umask 077

# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/config.sh"
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/say.sh"
# shellcheck disable=SC1091
source "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/lib/db_dumps.sh"
INSTALL_CONF="${HARNESS_INSTALL_CONF:-${INSTALL_CONF:-$(konf_koren)/install.conf}}"
HARNESS_CONF="${HARNESS_CONF:-$(konf_koren)/harness.conf}"
[ -r "$INSTALL_CONF" ] || { echo "backup: нет $INSTALL_CONF — установка не завершена (01-SPEC §0)"; exit 1; }
[ -r "$HARNESS_CONF" ] || { echo "backup: нет $HARNESS_CONF — скопируйте harness/config/harness.conf в $(konf_koren)/"; exit 1; }
# Окружение старше конфига: общий загрузчик вместо голого source (улика
# 12.09.2026 — проба с TMUX_SESSION в окружении сменила модель в РАБОЧЕЙ панели).
konf_zagruzit
: "${PROJECT_DIR:?пуст PROJECT_DIR}" "${HEARTBEAT_DIR:?пуст HEARTBEAT_DIR}" "${LOG_DIR:?пуст LOG_DIR}"
: "${BACKUP_DIR:?пуст BACKUP_DIR}" "${BACKUP_KEEP_DAYS:?пуст BACKUP_KEEP_DAYS}"

# Судья конца дампа — общий с дверью выката.
дамп_дочитан() { dump_complete "$1"; }

# Ручные копии, положенные файлами рядом с каталогами ночных копий («до-выката»,
# «перед-уборкой»): ротация их НЕ УБИРАЕТ — файл с таким именем клали руками
# перед необратимым шагом, и судьбу таких данных решает владелец (И-1). Но и
# молчать о них нельзя: живой прогон 28.09.2026 назвал 11 файлов старше срока на
# 218 МБ (всего их 14 на 440 МБ, старший от 2024 года), и диск заполнялся
# незаметно для всех.
старые_файлы_рядом() { # $1 = каталог копий, $2 = сколько дней хранить
    local skolko obyom
    skolko=$(find "$1" -mindepth 1 -maxdepth 1 -type f -mtime "+$2" 2>/dev/null | wc -l)
    [ "$skolko" = 0 ] && return 0
    obyom=$(find "$1" -mindepth 1 -maxdepth 1 -type f -mtime "+$2" -printf '%s\n' 2>/dev/null \
            | awk '{s+=$1} END {printf "%.0f МБ", s/1048576}')
    printf 'ротация: ручных копий файлами старше %s дн. — %s (%s); убрать их может только владелец\n' \
        "$2" "$skolko" "$obyom"
}

# Имя СВОЕЙ копии задано один раз: его печатает создатель каталога (STAMP) и по
# нему же ротация узнаёт своё. Два разных написания разъехались бы молча, и
# фильтр перестал бы узнавать ночные копии, то есть ротация встала бы вся.
COPY_NAME_FORMAT='%Y-%m-%d_%H%M'
OWN_COPY_MASK='20[0-9][0-9]-[01][0-9]-[0-3][0-9]_[0-2][0-9][0-5][0-9]'

# Чужие каталоги рядом с ночными копиями: человек кладёт их перед необратимым
# шагом («konfig-pered-otvyazkoj-…»), и судьбу таких данных решает владелец —
# ровно то же правило, что у ручных копий ФАЙЛАМИ (И-1). Но и молчать нельзя:
# диск заполняется незаметно.
# Каталог архивов раскладчика (layout-door.py) узнаётся ТОЧНЫМ именем, а не
# масками retention.yaml: те писаны для файлов LOG_DIR, и «*.log» спрятал бы
# чужой каталог x.log. Срок его хранения решает владелец (И-1), уборщика нет.
LAYOUT_COPY_DIR="раскладка"
# Каталог дампов двери выката (deploy.sh шаг 4б → `--базы-в`). Ночной ротации по
# сроку он не подлежит и чужим не считается: его ротирует ротация_перед_выкатом — по
# числу, не по дням.
PRE_DEPLOY_DIR="перед-выкатом"
PRE_DEPLOY_KEEP="${BACKUP_PRE_DEPLOY_KEEP:-2}"
# Маски дампов выката — строки реестра создателей, а не своя копия: создатель кладёт
# дампы в две раскладки (`--базы-в` в перед-выкатом/ и дамп одной командой рядом), а
# копия маски расходится с ним молча. Строка: «где<TAB>маска», в «где» — $BACKUP_DIR.
BACKUP_SH_DIR="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
# Печать целой копии и счёт лишних — у одного судьи на все виды копий.
COPY_SEAL="$BACKUP_SH_DIR/../../scripts/lib/copy_seal.py"
PRE_DEPLOY_REGISTRY="$BACKUP_SH_DIR/../config/retention.yaml"
PRE_DEPLOY_ROWS=$(python3 "$BACKUP_SH_DIR/../../scripts/check-retention.py" --данные "$PRE_DEPLOY_REGISTRY" \
                  --маски "harness/demons/backup.sh: ротация_перед_выкатом" 2>/dev/null) || PRE_DEPLOY_ROWS=""
# Дампы выката, лежащие прямо в каталоге копий, — свои, а не чужие.
PRE_DEPLOY_SKIP=()
while IFS=$'\t' read -r gde maska _; do
    # «$BACKUP_DIR» здесь — текст строки реестра, не подстановка.
    # shellcheck disable=SC2016
    if [ "$gde" = '$BACKUP_DIR' ]; then PRE_DEPLOY_SKIP+=(! -name "$maska"); fi
done <<< "$PRE_DEPLOY_ROWS"
чужие_каталоги_рядом() { # $1 = каталог копий, $2 = сколько дней хранить
    local skolko obyom
    skolko=$(find "$1" -mindepth 1 -maxdepth 1 -type d -mtime "+$2" \
             ! -name "$OWN_COPY_MASK" ! -name "$LAYOUT_COPY_DIR" "${PRE_DEPLOY_SKIP[@]}" ! -name "$PRE_DEPLOY_DIR" 2>/dev/null | wc -l)
    [ "$skolko" = 0 ] && return 0
    obyom=$(du -sm $(find "$1" -mindepth 1 -maxdepth 1 -type d -mtime "+$2" \
            ! -name "$OWN_COPY_MASK" ! -name "$LAYOUT_COPY_DIR" "${PRE_DEPLOY_SKIP[@]}" ! -name "$PRE_DEPLOY_DIR" 2>/dev/null) 2>/dev/null \
            | awk '{s+=$1} END {printf "%d МБ", s}')
    printf 'ротация: чужих каталогов старше %s дн. — %s (%s); убрать их может только владелец\n' \
        "$2" "$skolko" "${obyom:-0 МБ}"
}

# Ротация старых копий отдельной функцией: её судит проба, а не глаз. Возвращает
# число НЕудалённых каталогов, чтобы вызывающий мог назвать это неудачей прогона.
#
# Удаляются ТОЛЬКО свои каталоги — по маске имени. Живая проверка механизмов
# 15.10.2026 застала обратное: find шёл без разбора имени и каждые сутки пытался
# снести rm -rf чужую ручную копию, положенную человеком перед необратимым шагом;
# не снёс только из-за прав root, и эта неудача держала весь прогон в отказе.
# Старше срока мало: копия уходит, только когда целых новее неё не меньше, чем дней хранения.
ротация_каталогов() { # $1 = каталог копий, $2 = сколько дней хранить
    local staryj udaleno=0 ne_smog=0 oshibka lishnie
    if ! lishnie=$(python3 "$COPY_SEAL" surplus "$1" "$OWN_COPY_MASK" "$2" --days "$2" --same-files); then
        printf 'ротация: лишних копий не назвать (BACKUP_KEEP_DAYS=«%s», причина строкой выше) — не убрано ничего\n' "$2"
        return 1
    fi
    while IFS= read -r staryj; do
        [ -n "$staryj" ] || continue
        # Причина берётся ОТ rm, а не угадывается: до 28.09.2026 здесь стояло
        # «права или занятость», и точное «cannot remove …: Permission denied»
        # глушилось в /dev/null — улика на пути И-1 стала догадкой.
        staryj="${1:?}/$staryj"
        oshibka=$(rm -rf "$staryj" 2>&1)
        if [ ! -e "$staryj" ]; then
            udaleno=$((udaleno + 1))
        else
            # Отказ удаления НЕЛЬЗЯ печатать только в stderr: до 27.09.2026 три
            # таких строки уходили в журнал, счёт неудач не рос, метка присмотра
            # ставилась — и прогон выглядел здоровым, пока копии копились.
            ne_smog=$((ne_smog + 1))
            printf 'ротация: НЕ УДАЛОСЬ убрать %s — %s\n' "$staryj" \
                "${oshibka:-причина не названа системой}"
        fi
    done <<< "$lishnie"
    printf 'ротация: удалено старых каталогов %s (храним %s дн.)\n' "$udaleno" "$2"
    чужие_каталоги_рядом "$1" "$2"
    [ "$ne_smog" = 0 ] || printf 'ротация: НЕ убрано каталогов %s\n' "$ne_smog"
    # Код возврата — ПРИЗНАК отказа, а не счётчик: код берётся по модулю 256, и
    # ровно 256 неудалённых каталогов объявили бы прогон здоровым. Число
    # каталогов названо строкой выше.
    [ "$ne_smog" = 0 ]
}

# Неполных копий одного состава — не больше трёх новейших: ночи, где отказывает посторонний шаг, забили бы диск,
# на котором стоит и база. При занятом диске они ещё и освобождают место новой; что можно отдать,
# решает copy_seal.py: дамп базы — только когда есть целая копия новее. Дамп выката идёт под тем
# же локом, что и ночь, поэтому пишущихся каталогов рядом нет.
убрать_неполные() { # $1 = каталог копий, $2 = маска, $3 = сколько неполных держать
    local zanyato imya tesno=()
    [ -d "$1" ] || return 0
    zanyato=$(df --output=pcent "$1" | tail -1 | tr -d ' %')
    [ "${zanyato:-0}" -lt "${DISK_MAX_PCT:-85}" ] || tesno=(--tight)
    while IFS= read -r imya; do
        [ -n "$imya" ] || continue
        rm -rf "${1:?}/$imya" 2>/dev/null || true
        if [ -e "$1/$imya" ]; then printf 'диск занят на %s%%: неполную копию %s убрать НЕ УДАЛОСЬ\n' "$zanyato" "$1/$imya"
        else printf 'диск занят на %s%%: неполная копия %s убрана\n' "$zanyato" "$1/$imya"; fi
    done < <(python3 "$COPY_SEAL" leftovers "$1" "$2" --keep "$3" "${tesno[@]}")
}

# Строку берёт утренняя сводка (heartbeat-watch.sh): мёртвая метка сама не скажет, что место заняли неудачи.
сколько_неполных() { # $1 = каталог копий
    local metki skolko obyom
    metki=$(find "$1" -mindepth 2 -maxdepth 3 -name .copy-started 2>/dev/null || true)
    skolko=$(grep -c . <<< "$metki" || true)
    [ "$skolko" = 0 ] && return 0
    obyom=$(xargs -r -d '\n' dirname <<< "$metki" | xargs -r -d '\n' du -sm | awk '{s+=$1} END {print s+0}')
    printf 'неполных копий %s, занимают %s МБ' "$skolko" "$obyom"
}

# Каталоги дампов выката: в каждой раскладке остаются PRE_DEPLOY_KEEP новейших ЦЕЛЫХ по
# дате в имени (mtime подделывается копированием). Трогаются только каталоги
# по маске создателя из реестра: файл, положенный сюда руками, — решение владельца (И-1).
ротация_перед_выкатом() { # $1 = каталог копий, $2 = сколько новейших держать
    local gde PRE_DEPLOY_MASK katalog lishnij lishnie udaleno=0 ne_smog=0
    [ -n "$PRE_DEPLOY_ROWS" ] || {
        printf 'ротация перед-выкатом: масок дампов выката нет в реестре %s — не убрано ничего\n' "$PRE_DEPLOY_REGISTRY"
        return 1
    }
    while IFS=$'\t' read -r gde PRE_DEPLOY_MASK _; do
        katalog=${gde//\$BACKUP_DIR/$1}
        [ -d "$katalog" ] || continue
        # Счёт идёт в арифметику bash: нечисло там — имя переменной (ноль), а «держать
        # 0» снесло бы и дамп только что прошедшего выката. Не целое ≥ 1 — отказ (И-1).
        [[ "$2" =~ ^[1-9][0-9]*$ ]] || {
            printf 'ротация перед-выкатом: BACKUP_PRE_DEPLOY_KEEP=«%s» не целое ≥ 1 — не убрано ничего\n' "$2"
            return 1
        }
        lishnie=$(python3 "$COPY_SEAL" surplus "$katalog" "$PRE_DEPLOY_MASK" "$2" --same-files) || {
            printf 'ротация перед-выкатом: лишних не назвать (причина строкой выше) — не убрано ничего\n'
            return 1
        }
        while IFS= read -r lishnij; do
            [ -n "$lishnij" ] || continue
            if rm -rf "${katalog:?}/$lishnij" 2>/dev/null && [ ! -e "$katalog/$lishnij" ]; then
                udaleno=$((udaleno + 1))
            else
                ne_smog=$((ne_smog + 1))
                printf 'ротация перед-выкатом: НЕ УДАЛОСЬ убрать %s\n' "$katalog/$lishnij"
            fi
        done <<< "$lishnie"
    done <<< "$PRE_DEPLOY_ROWS"
    printf 'ротация перед-выкатом: удалено %s (держим %s новейших целых)\n' "$udaleno" "$2"
    [ "$ne_smog" = 0 ]
}

if [ "${1:-}" = "--selftest" ]; then
    tmp=$(mktemp -d); ok=1
    проба() { # $1=ожидание(да|нет) $2=файл $3=имя случая
        local got=нет
        дамп_дочитан "$2" && got=да
        if [ "$got" = "$1" ]; then printf '  ок    %s\n' "$3"
        else printf '  ПЛОХО %s: ждали «%s», получили «%s»\n' "$3" "$1" "$got"; ok=0; fi
    }
    printf 'CREATE TABLE x();\nCOPY x FROM stdin;\n\\.\n--\n-- PostgreSQL database dump complete\n--\n' > "$tmp/полный.sql"
    # БОЛЬНОЙ СЛУЧАЙ: место кончилось на середине COPY — файл большой, «не пуст», и
    # прежняя проверка звала его бэкапом.
    printf 'CREATE TABLE x();\nCOPY x FROM stdin;\n1\t2\n3\t' > "$tmp/обрезанный.sql"
    : > "$tmp/пустой.sql"
    проба нет "$tmp/обрезанный.sql" "БОЛЬНОЙ СЛУЧАЙ: дамп оборван на середине — не бэкап"
    проба да  "$tmp/полный.sql"     "дамп дочитан до маркера конца — бэкап"
    проба нет "$tmp/пустой.sql"     "пустой файл — не бэкап"
    проба нет "$tmp/нет-такого.sql" "файла нет вовсе — не бэкап"
    # MySQL: шапка и маркер свои. БОЛЬНЫЕ СЛУЧАИ: целый дамп MySQL не должен быть
    # «оборванным», а оборванный — целым, и маркер одного движка не годится другому.
    printf -- '-- MySQL dump 10.13  Distrib 8.0\nCREATE TABLE t (a int);\nINSERT INTO t VALUES (1);\n-- Dump completed on 2026-11-09  10:00:00\n' > "$tmp/my-полный.sql"
    printf -- '-- MySQL dump 10.13  Distrib 8.0\nCREATE TABLE t (a int);\nINSERT INTO t VALUES (1' > "$tmp/my-обрезанный.sql"
    printf -- '-- MariaDB dump 10.19  Distrib 10.11\nCREATE TABLE t (a int);\n-- Dump completed on 2026-11-09 10:00:00\n' > "$tmp/maria-полный.sql"
    printf -- '-- MySQL dump 10.13\nINSERT INTO t VALUES (1);\n-- PostgreSQL database dump complete\n' > "$tmp/my-чужой-маркер.sql"
    printf -- '--\n-- PostgreSQL database dump\n--\nCOPY x FROM stdin;\n-- Dump completed on 2026-11-09\n' > "$tmp/pg-чужой-маркер.sql"
    printf '\n\n\n\nCOPY x FROM stdin;\n1\t2' > "$tmp/пустая-шапка.sql"
    проба нет "$tmp/пустая-шапка.sql"     "БОЛЬНОЙ СЛУЧАЙ: шапка из переводов строк, маркера нет — оборван, а не «дочитан»"
    проба да  "$tmp/my-полный.sql"        "дамп MySQL с маркером конца — бэкап"
    проба да  "$tmp/maria-полный.sql"     "дамп MariaDB с маркером конца — бэкап"
    проба нет "$tmp/my-обрезанный.sql"    "БОЛЬНОЙ СЛУЧАЙ: дамп MySQL оборван — не бэкап"
    проба нет "$tmp/my-чужой-маркер.sql"  "БОЛЬНОЙ СЛУЧАЙ: у MySQL маркер PostgreSQL не засчитывается"
    проба нет "$tmp/pg-чужой-маркер.sql"  "БОЛЬНОЙ СЛУЧАЙ: у PostgreSQL маркер MySQL не засчитывается"
    # pg_dumpall: внутри вывода лежат дампы баз, каждый со своей шапкой и своим маркером конца.
    {
        printf -- '--\n-- PostgreSQL database cluster dump\n--\nCREATE ROLE app;\n\\connect app\n'
        printf -- '--\n-- PostgreSQL database dump\n--\nCREATE TABLE x();\n--\n-- PostgreSQL database dump complete\n--\n'
    } > "$tmp/all-обрезанный.sql"
    { cat "$tmp/all-обрезанный.sql"; printf -- '--\n-- PostgreSQL database cluster dump complete\n--\n'; } > "$tmp/all-полный.sql"
    проба нет "$tmp/all-обрезанный.sql"   "БОЛЬНОЙ СЛУЧАЙ: pg_dumpall оборван после первой базы — не бэкап"
    проба да  "$tmp/all-полный.sql"       "pg_dumpall с маркером конца кластера — бэкап"
    # Роли и следом дамп одной базы в одном файле: конец даёт дамп базы, а не кластер.
    # У целого маркер кластера дальше хвоста, который читает судья, у обрезанного — внутри него.
    {
        printf -- '--\n-- PostgreSQL database cluster dump\n--\nCREATE ROLE app;\n--\n-- PostgreSQL database cluster dump complete\n--\n'
        printf -- '--\n-- PostgreSQL database dump\n--\nCREATE TABLE x();\n'
    } > "$tmp/roles-обрезанный.sql"
    { cat "$tmp/roles-обрезанный.sql"; printf '%5000s\n' ""; printf -- '--\n-- PostgreSQL database dump complete\n--\n'; } > "$tmp/roles-полный.sql"
    проба да  "$tmp/roles-полный.sql"     "БОЛЬНОЙ СЛУЧАЙ: роли и следом дамп базы — бэкап, а не обрыв"
    проба нет "$tmp/roles-обрезанный.sql" "БОЛЬНОЙ СЛУЧАЙ: роли целы, дамп базы за ними оборван — не бэкап"
    # Маркер конца — последняя строка файла, а не слова где-то в хвосте: те же слова бывают в данных
    # и в конце предыдущего куска того же файла.
    printf -- '--\n-- PostgreSQL database dump\n--\nCOPY x FROM stdin;\n1\tPostgreSQL database dump complete\n2\t' > "$tmp/маркер-в-данных.sql"
    printf -- "-- MySQL dump 10.13\nINSERT INTO t VALUES ('-- Dump completed'),(2" > "$tmp/my-маркер-в-данных.sql"
    { cat "$tmp/полный.sql"; printf -- '--\n-- PostgreSQL database dump\n--\nCOPY y FROM stdin;\n1'; } > "$tmp/вторая-оборвана.sql"
    sed -n '1,/cluster dump complete/p' "$tmp/roles-обрезанный.sql" > "$tmp/roles.sql"
    { cat "$tmp/roles.sql"; printf -- '--\n\n--\n'; } > "$tmp/roles-шапка-оборвана.sql"
    { cat "$tmp/roles.sql"; printf -- '--\n'; cat "$tmp/all-обрезанный.sql"; } > "$tmp/roles-all-обрезанный.sql"
    { sed -n '/connect app/,$p' "$tmp/all-обрезанный.sql" | sed 1d; printf '%5000s\n' ""; cat "$tmp/roles.sql"; } > "$tmp/база-роли.sql"
    { cat "$tmp/roles-полный.sql"; printf '\n\\unrestrict abc\n\n'; } > "$tmp/unrestrict.sql"
    sed 's/$/\r/' "$tmp/all-обрезанный.sql" > "$tmp/all-crlf-обрезанный.sql"
    sed 's/$/\r/' "$tmp/полный.sql" > "$tmp/crlf-полный.sql"
    проба нет "$tmp/маркер-в-данных.sql"      "БОЛЬНОЙ СЛУЧАЙ: слова маркера в строке данных, дамп оборван — не бэкап"
    проба нет "$tmp/my-маркер-в-данных.sql"   "БОЛЬНОЙ СЛУЧАЙ: слова маркера MySQL в данных, дамп оборван — не бэкап"
    проба нет "$tmp/вторая-оборвана.sql"      "БОЛЬНОЙ СЛУЧАЙ: в файле два дампа, второй оборван — не бэкап"
    проба нет "$tmp/roles-шапка-оборвана.sql" "БОЛЬНОЙ СЛУЧАЙ: роли целы, шапка базы за ними оборвана — не бэкап"
    проба нет "$tmp/roles-all-обрезанный.sql" "БОЛЬНОЙ СЛУЧАЙ: роли и следом pg_dumpall, оборванный на границе баз — не бэкап"
    проба нет "$tmp/all-crlf-обрезанный.sql"  "БОЛЬНОЙ СЛУЧАЙ: pg_dumpall с концами строк CRLF оборван на границе баз — не бэкап"
    проба да  "$tmp/roles.sql"                "одни роли со своим маркером — целы"
    проба да  "$tmp/база-роли.sql"            "дамп базы и следом роли — бэкап"
    проба да  "$tmp/unrestrict.sql"           "за маркером стоит \\unrestrict (pg_dump 17.6) — бэкап"
    проба да  "$tmp/crlf-полный.sql"          "дамп с концами строк CRLF — бэкап"
    # БОЛЬНОЙ СЛУЧАЙ: читатель трубы нашёл своё и вышел, писатель дописывает в закрытую
    # трубу. Под нагрузкой это совпадает изредка, медленный писатель — всегда.
    judge_with_slow_writer() ( # $1 = файл дампа
        printf() {
            [ "$1" = '%s' ] || { builtin printf "$@"; return; }
            builtin printf '%s\n' "${2%%$'\n'*}"; sleep 0.2; builtin printf '%s' "${2#*$'\n'}"
        }
        tail() { command tail "$@"; sleep 0.2; echo; }
        дамп_дочитан "$1"
    )
    if judge_with_slow_writer "$tmp/my-полный.sql"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: целый дамп при медленном писателе — бэкап"
    else
        echo "  ПЛОХО целый дамп при медленном писателе объявлен оборванным"; ok=0
    fi

    # ── БОЛЬНОЙ СЛУЧАЙ 21.09.2026: продукт выключен намеренно ────────────────
    # Владелец велел погасить продукт совсем. Его база тогда не работает,
    # команда дампа падает — и ночной бэкап считал бы это неудачей КАЖДУЮ
    # ночь. Сторож, который кричит всегда, перестаёт быть сторожем.
    # Проба СТРОИТ условие: свой проект, своя команда дампа, которая падает.
    stend="$tmp/стенд"
    mkdir -p "$stend/proekt" "$stend/backup" "$stend/log/locks" "$stend/hb"
    ( cd "$stend/proekt" && git init -q . && echo x > a.txt && git add -A \
      && git -c user.name=t -c user.email=t@t commit -qm проба ) >/dev/null 2>&1
    cat > "$stend/install.conf" <<CONF
PROJECT_DIR="$stend/proekt"
LOG_DIR="$stend/log"
HEARTBEAT_DIR="$stend/hb"
CONF
    cat > "$stend/harness.conf" <<CONF
BACKUP_DIR="$stend/backup"
BACKUP_KEEP_DAYS=1
BACKUP_DBS="проба=false"
CONF
    # Свой crontab: без него шаг 3 на машине без расписания — второй отказ в счёте прогона.
    mkdir -p "$stend/bin"
    printf '#!/usr/bin/env bash\necho "# расписание стенда"\n' > "$stend/bin/crontab"
    chmod +x "$stend/bin/crontab"
    # `|| true` у вызывающих обязателен: под `set -e` ненулевой код демона
    # (а он ненулевой ровно в проверяемом случае) убил бы сам самотест.
    progon_backup() {  # $1 — путь к состоянию выключения; $2 — каталог меток
        # Каталог меток задаёт ВЫЗЫВАЮЩИЙ: проба «метки нет» тогда судит этот
        # прогон, а не остаток предыдущего, и ей не нужно ничего удалять.
        # Окружение старше конфига (konf_zagruzit), поэтому HEARTBEAT_DIR
        # перекрывает install.conf стенда.
        local hb="${2:-$stend/hb}"
        mkdir -p "$hb"
        HARNESS_INSTALL_CONF="$stend/install.conf" HARNESS_CONF="$stend/harness.conf" \
        PATH="$stend/bin:$PATH" HEARTBEAT_DIR="$hb" PRODUCT_POWER_STATE="$1" bash "$0" 2>&1
    }

    # Здоровая жизнь: продукт работает, команда дампа упала — это НЕУДАЧА.
    vyvod=$(progon_backup "$stend/нет.json" || true)
    if printf '%s' "$vyvod" | grep -q "НЕ бэкап"; then
        echo "  ок    продукт работает, дамп упал — это неудача, как и было"
    else
        echo "  ПЛОХО упавший дамп перестал быть неудачей"; ok=0
    fi

    # Продукт выключен владельцем: не неудача, но и НЕ молчание.
    printf '{"когда":"2026-09-21T09:00:00","контейнеры":["a"],"сайт":1,"cron":1}' \
        > "$stend/выключен.json"
    vyvod=$(progon_backup "$stend/выключен.json" || true)
    if printf '%s' "$vyvod" | grep -q "ВЫКЛЮЧЕН владельцем"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ 21.09: выключенный продукт назван словами, а не молча пропущен"
    else
        echo "  ПЛОХО про выключенный продукт в журнале ни слова"; ok=0
    fi
    if ! printf '%s' "$vyvod" | grep -q "НЕ бэкап"; then
        echo "  ок    выключенный продукт не считается неудачей бэкапа"
    else
        echo "  ПЛОХО выключенный продукт всё ещё красит бэкап каждую ночь"; ok=0
    fi
    if printf '%s' "$vyvod" | grep -q "ВЫКЛЮЧЕН владельцем (2026-09-21T09:00:00)"; then
        echo "  ок    в журнале названа ДАТА выключения — состояние не безымянно"
    else
        echo "  ПЛОХО дата выключения в журнал не попала"; ok=0
    fi

    # ── БОЛЬНОЙ СЛУЧАЙ 27.09.2026 (замер ревизии харнеса) ────────────────────
    # Ротация каждый прогон печатала «удалено старых каталогов N» и рядом три
    # строки «rm: cannot remove …: Permission denied»: каталог принадлежал root,
    # а демон бежит от агента. Отказ не увеличивал счёт неудач, метка присмотра
    # ставилась, и для всех читателей прогон выглядел здоровым
    # ([[a-sign-true-while-work-stands-still]]). Проба СТРОИТ это условие:
    # каталог старой копии, который нельзя удалить.
    # Права root сносят любой chmod: больной случай ротации от root НЕ строится,
    # и пробы отказа покраснели бы на здоровом коде. Красный гейт выключают,
    # поэтому пропуск назван вслух ([[a-test-that-depends-on-who-runs-it]],
    # [[a-skipped-test-looks-green]]) — и число путей в итоге тоже меняется.
    ROOT_PROBY=1
    if [ "$(id -u)" = 0 ]; then
        ROOT_PROBY=0
        echo "  — ПРОПУСК 10 путей ротации: от root chmod не держит, больной случай не построить"
        echo "    (боевой демон ходит от AGENT_USER; эти пути проверяет прогон ворот от агента)"
    fi
    rot="$tmp/ротация"
    svezhaya="$rot/$(date -d '-1 hour' +"$COPY_NAME_FORMAT")"
    mkdir -p "$svezhaya"; echo x > "$svezhaya/crontab.txt"; mkdir "$svezhaya/замок"; : > "$svezhaya/замок/файл"; python3 "$COPY_SEAL" seal "$svezhaya"
    # Неудаляемость строим ВНУТРИ старой копии, а не на каталоге копий: боевому
    # демону нужно право создать в нём свежий каталог, иначе проба меряет не то.
    if (( ROOT_PROBY )); then
    mkdir -p "$rot/2026-08-01_0400/замок"
    : > "$rot/2026-08-01_0400/замок/файл"
    chmod 500 "$rot/2026-08-01_0400/замок"
    touch -d "60 days ago" "$rot/2026-08-01_0400"
    # Судим КОД ВОЗВРАТА: именно он доезжает до счёта неудач. До 28.09.2026 пробы
    # судили только печатаемый текст, и мутация `return 0` оставалась зелёной.
    vyvod=$(ротация_каталогов "$rot" 1 2>&1) && rc=0 || rc=$?
    if [ "$rc" = 1 ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: ротация вернула код 1 — число неудалённых доедет до вызывающего"
    else
        echo "  ПЛОХО ротация отказала, а код возврата $rc — отказ не дойдёт до счёта неудач"; ok=0
    fi
    if printf '%s' "$vyvod" | grep -q "НЕ УДАЛОСЬ"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ: отказ ротации назван, а не спрятан в stderr"
    else
        echo "  ПЛОХО отказ ротации снова молчит: «$vyvod»"; ok=0
    fi
    if printf '%s' "$vyvod" | grep -qE "удалено старых каталогов 0"; then
        echo "  ок    не удалённый каталог не записан в удалённые"
    else
        echo "  ПЛОХО ротация посчитала удалённым то, что осталось"; ok=0
    fi
    # Здоровая ротация: каталоги убираются, счёт честный, код возврата ноль.
    chmod 700 "$rot/2026-08-01_0400/замок"
    mkdir -p "$rot/2026-08-02_0400"
    touch -d "60 days ago" "$rot/2026-08-02_0400" "$rot/2026-08-01_0400"
    vyvod=$(ротация_каталогов "$rot" 1 2>&1) && rc=0 || rc=$?
    if [ "$rc" = 0 ] && printf '%s' "$vyvod" | grep -q "удалено старых каталогов 2" \
       && ! printf '%s' "$vyvod" | grep -q "НЕ УДАЛОСЬ"; then
        echo "  ок    здоровая ротация удаляет, считает верно и возвращает 0"
    else
        echo "  ПЛОХО здоровая ротация: код $rc, вывод «$vyvod»"; ok=0
    fi

    # Ручные копии файлами: ротация их не трогает, но обязана назвать.
    : > "$rot/ручная-копия.dump"
    touch -d "60 days ago" "$rot/ручная-копия.dump"
    : > "$rot/свежая.dump"
    vyvod=$(старые_файлы_рядом "$rot" 1)
    if printf '%s' "$vyvod" | grep -q "ручных копий файлами старше 1 дн. — 1"; then
        echo "  ок    ручные копии файлами названы числом — диск не растёт молча"
    else
        echo "  ПЛОХО ручные копии файлами не названы: «$vyvod»"; ok=0
    fi
    rm -f "$rot/ручная-копия.dump" "$rot/свежая.dump"
    if [ -z "$(старые_файлы_рядом "$rot" 1)" ]; then
        echo "  ок    без старых файлов строка не печатается — сторож не кричит всегда"
    else
        echo "  ПЛОХО строка о ручных копиях печатается на пустом каталоге"; ok=0
    fi

    # ── БОЛЬНОЙ СЛУЧАЙ 15.10.2026: ЧУЖОЙ каталог рядом с ночными копиями ──────
    # Живая проверка механизмов нашла: ротация делала find -type d -mtime +N без
    # разбора ИМЕНИ, то есть каждые сутки пыталась снести rm -rf чужую ручную
    # копию konfig-pered-otvyazkoj-produkta-20260928, положенную человеком перед
    # необратимым шагом. Не снесла только потому, что её файлы принадлежат root
    # — и эта неудача держала весь прогон страховки в отказе, из-за чего метка
    # backup была мертва 52 часа при живых копиях. Для ручных копий ФАЙЛАМИ
    # правило «убрать может только владелец» было, для КАТАЛОГОВ — нет (И-1).
    mkdir -p "$rot/konfig-pered-otvyazkoj-20260928-1200"
    : > "$rot/konfig-pered-otvyazkoj-20260928-1200/harness.conf"
    touch -d "60 days ago" "$rot/konfig-pered-otvyazkoj-20260928-1200"
    mkdir -p "$rot/2026-08-03_0400"
    touch -d "60 days ago" "$rot/2026-08-03_0400"
    vyvod=$(ротация_каталогов "$rot" 1 2>&1) && rc=0 || rc=$?
    if [ "$rc" = 0 ] && [ -d "$rot/konfig-pered-otvyazkoj-20260928-1200" ]; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ 15.10: чужой каталог не тронут, и прогон не объявлен неудачным"
    else
        echo "  ПЛОХО чужой каталог: код $rc, остался ли — $([ -d "$rot/konfig-pered-otvyazkoj-20260928-1200" ] && echo да || echo НЕТ)"; ok=0
    fi
    # Своё при этом убрано: фильтр по имени не вправе выключить саму ротацию.
    if [ ! -d "$rot/2026-08-03_0400" ] && printf '%s' "$vyvod" | grep -q "удалено старых каталогов 1"; then
        echo "  ок    своя копия по маске убрана — фильтр не выключил ротацию"
    else
        echo "  ПЛОХО своя копия не убрана: вывод «$vyvod»"; ok=0
    fi
    # И молчать о чужом нельзя: диск растёт незаметно — то же правило, что у файлов.
    if printf '%s' "$vyvod" | grep -q "чужих каталогов старше 1 дн. — 1"; then
        echo "  ок    чужой каталог назван числом — убрать его может только владелец"
    else
        echo "  ПЛОХО чужой каталог не назван: «$vyvod»"; ok=0
    fi

    # ── тот же случай ПРОГОНОМ ДЕМОНА: неудалённая копия → отказ → нет метки ──
    # Проба функции не видит вызывающего: мутация «убрать FAILURES += ROT_NE_SMOG»
    # оставалась зелёной, то есть механизм, ради которого правка делалась
    # (диск заполняется → сторож меток кричит утром), не был покрыт ничем.
    mkdir -p "$stend/backup/2026-08-01_0400/замок"
    : > "$stend/backup/2026-08-01_0400/замок/обрыв.НЕПОЛНЫЙ"
    chmod 500 "$stend/backup/2026-08-01_0400/замок"
    touch -d "60 days ago" "$stend/backup/2026-08-01_0400"
    # Продукт выключен: дамп не красит прогон, и единственный отказ — ротация.
    vyvod=$(progon_backup "$stend/выключен.json" "$stend/hb-ротация" || true)
    chmod 700 "$stend/backup/2026-08-01_0400/замок"
    if printf '%s' "$vyvod" | grep -q "отказов шагов: 1"; then
        echo "  ок    БОЛЬНОЙ СЛУЧАЙ 27.09: неудалённая копия сделала ПРОГОН неудачным"
    else
        # Весь прогон, а не итог: число отказов без шагов не говорит, КАКОЙ
        # шаг упал вторым, а этот путь краснеет не каждый раз.
        echo "  ПЛОХО неудалённая копия не дошла до счёта отказов, прогон целиком:"
        printf '%s\n' "$vyvod" | sed 's/^/        /'; ok=0
    fi
    if [ ! -e "$stend/hb-ротация/backup" ]; then
        echo "  ок    метки присмотра нет — heartbeat-watch назовёт демона утром"
    else
        echo "  ПЛОХО метка поставлена при неудачном прогоне — сторож промолчит"; ok=0
    fi
    if printf '%s' "$vyvod" | grep -q "НЕ УДАЛОСЬ убрать"; then
        echo "  ок    в журнале сказано, КАКОЙ каталог остался"
    else
        echo "  ПЛОХО читатель журнала не узнает, какой каталог не убран"; ok=0
    fi
    # Причина отказа — от rm, а не догадка: «Permission denied» в строке журнала.
    if printf '%s' "$vyvod" | grep -qi "denied\|Отказано"; then
        echo "  ок    причина отказа взята от rm, а не угадана"
    else
        echo "  ПЛОХО причина отказа снова догадка: «$(printf '%s' "$vyvod" | grep 'НЕ УДАЛОСЬ' | head -1)»"; ok=0
    fi
    fi

    # ── раскладка не чужой (R1-09 ревью кода Ф-а) ───────────────────────────
    # Раскладчик кладёт архивы прогонов в <BACKUP_DIR>/раскладка/: без узнавания
    # каждый ночной прогон звал бы его «чужим» — сигнал без работы. Узнаётся
    # ТОЧНЫМ именем (решение смены (г) 24.10): маски retention.yaml писаны для
    # файлов LOG_DIR, «*.log» спрятал бы чужой каталог x.log. Пара — каталоги,
    # похожие на него, но не он, и x.log: они по-прежнему чужие.
    # Зелёным оставит: имя каталога у двери раскладки (layout-door.py) разошлось
    # с именем здесь — стенд берёт «раскладка» литералом, обе стороны не сверяет.
    kop="$tmp/копии-раскладка"
    mkdir -p "$kop/раскладка/стенд-20260101" "$kop/x-чужой" "$kop/2026-08-04_0400"
    touch -d "20 days ago" "$kop/раскладка" "$kop/x-чужой" "$kop/2026-08-04_0400"
    vyvod=$(чужие_каталоги_рядом "$kop" 1 2>&1 || true)
    if printf '%s' "$vyvod" | grep -q "чужих каталогов старше 1 дн. — 1 "; then
        echo "  ок    раскладка не чужой: каталог раскладка/ узнан, x-чужой назван — 1"
    else
        echo "  ПЛОХО раскладка не чужой: ждали «чужих каталогов старше 1 дн. — 1», получили «$vyvod»"; ok=0
    fi
    mkdir -p "$kop/раскладка-старая" "$kop/x.log" "$kop/раскладк"
    touch -d "20 days ago" "$kop/раскладка-старая" "$kop/x.log" "$kop/раскладк"
    vyvod=$(чужие_каталоги_рядом "$kop" 1 2>&1 || true)
    if printf '%s' "$vyvod" | grep -q "чужих каталогов старше 1 дн. — 4 "; then
        echo "  ок    раскладка не чужой: похожие имена (раскладка-старая, раскладк) и x.log — чужие, 4"
    else
        echo "  ПЛОХО раскладка не чужой: имя узнаётся не точно — ждали «— 4», получили «$vyvod»"; ok=0
    fi

    rm -rf "$tmp"
    if (( ROOT_PROBY )); then
        itog="41 путь: 25 на проверку дампа, 4 на выключенный продукт, 5 на ротацию, 2 на ручные копии файлами, 3 на прогон демона с неудалённой копией, 2 на каталог раскладки"
    else
        itog="31 путь: 25 на проверку дампа, 4 на выключенный продукт, 2 на каталог раскладки; 10 путей ротации ПРОПУЩЕНЫ (прогон от root)"
    fi
    (( ok )) && { echo "SELFTEST: зелёный ($itog)"; exit 0; }
    echo "SELFTEST: КРАСНЫЙ"; exit 1
fi

# Дампы всех баз из BACKUP_DBS в каталог $1: один цикл на ночной прогон и на
# `--базы-в` (дверь выката). Формат BACKUP_DBS — «имя=команда», строка = запись
# (см. шаг 5). Число неудач — в DB_FAILURES.
дампы_баз() { # $1 = каталог, куда класть db-<имя>.dump
    DB_FAILURES=0
    local db_name db_cmd draft
    while IFS=$'\t' read -r db_name db_cmd; do
        # Имя дампа получает только дочитанный: убитый посреди дампа прогон иначе оставил бы обрывок,
        # который уборка сочла бы заменой прежнему полному.
        draft="$1/db-$db_name.dump.НЕПОЛНЫЙ"
        # </dev/null: иначе команда дампа съела бы остальные строки списка.
        if bash -c "$db_cmd" > "$draft" 2>/dev/null </dev/null && дамп_дочитан "$draft" \
           && mv "$draft" "$1/db-$db_name.dump"; then
            say "5. база $db_name: $(du -h "$1/db-$db_name.dump" | cut -f1) (маркер конца дампа на месте)"
        elif [ -s "$draft" ]; then
            # Не удаляем: обрывок иногда всё, что осталось, — но имя обязано
            # кричать, что восстанавливаться из него нельзя.
            say "5. база $db_name: дамп ОБОРВАН (нет маркера конца) — сохранён как .НЕПОЛНЫЙ, это НЕ бэкап"
            DB_FAILURES=$((DB_FAILURES + 1))
        else
            say "5. база $db_name: дамп ПУСТ или команда упала — это НЕ бэкап"
            rm -f "$draft"
            DB_FAILURES=$((DB_FAILURES + 1))
        fi
    done < <(db_entries "$BACKUP_DBS")
}

# Архив шага в $DEST; отказ шага — в FAILURES. Имя архива получает только целый: собранный не весь
# лежит рядом как .НЕПОЛНЫЙ, прежний целый под этим именем не тронут.
# Код 1 у tar — «файл изменился во время чтения»: журналы и память пишутся и ночью, такой архив годен.
# Код 2 даёт и один нечитаемый файл, и кончившийся диск: различает их листинг.
pack_archive() { # $1 = подпись шага, $2 = имя архива, дальше — доводы tar
    local title="$1" archive="$DEST/$2" draft="$DEST/$2.НЕПОЛНЫЙ" rc=0 errors skipped
    shift 2
    errors=$(LC_ALL=C.UTF-8 LANGUAGE='' tar -czf "$draft" "$@" 2>&1 >/dev/null) || rc=$?
    if ! tar -tzf "$draft" >/dev/null 2>&1; then
        say "$title — архив НЕ собрался (код tar $rc) или не листается"
        rm -f "$draft"
    elif [ "$rc" -gt 1 ]; then
        # Имена в журнал не идут: имя файла само бывает ключом доступа (И-3).
        skipped=$(grep -cE ': (Cannot |Read error)' <<< "$errors" || true)
        say "$title — собрано НЕ ВСЁ (код tar $rc): пропущено $skipped; остальное — $2.НЕПОЛНЫЙ, целой копией не считается. Искать: find <каталог> ! -readable"
    elif mv "$draft" "$archive"; then
        say "$title → $(du -h "$archive" | cut -f1) (tar -tzf — OK)"
        return 0
    fi
    FAILURES=$((FAILURES + 1))
}

# База продукта по данным установки, когда BACKUP_DBS пуст. Продукт с базой
# работает и тогда, когда этот список забыт: команду дампа уже называет ключ
# STACK_DB_DUMP_CMD (дамп двери выката перед миграциями), а без него — служба
# postgres в compose каталога PRODUCT_PATH, по той же заготовке
# scripts/stack-template.py, что предлагает этот ключ при установке.
# Ставит PRODUCT_DB_ENTRY («product=команда», пусто — базы не найдено) и
# PRODUCT_DB_SOURCE (откуда команда или почему её нет). Код ≠ 0 — compose не прочитан:
# есть ли в нём база, неизвестно, и «базы нет» говорить нельзя.
STACK_TEMPLATE="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../../scripts/stack-template.py"
база_продукта() {
    PRODUCT_DB_ENTRY=""
    if [ -n "${STACK_DB_DUMP_CMD:-}" ]; then
        PRODUCT_DB_ENTRY="product=$STACK_DB_DUMP_CMD"; PRODUCT_DB_SOURCE="ключ STACK_DB_DUMP_CMD"
        return
    fi
    if [ -z "${PRODUCT_PATH:-}" ]; then
        PRODUCT_DB_SOURCE="BACKUP_DBS, STACK_DB_DUMP_CMD и PRODUCT_PATH пусты"; return
    fi
    local cmd blank
    # Текст ошибки разбора в журнал не идёт: он цитирует compose, а там бывают пароли.
    if ! blank=$(python3 "$STACK_TEMPLATE" "$PRODUCT_PATH" 2>/dev/null); then
        PRODUCT_DB_SOURCE="compose $PRODUCT_PATH не прочитан, причину назовёт python3 $STACK_TEMPLATE $PRODUCT_PATH"
        return 1
    fi
    cmd=$(python3 -c '
import re, sys
for line in sys.stdin:
    m = re.match(r"# STACK_DB_DUMP_CMD=\"((?:[^\"\\]|\\.)*)\"", line)
    if m:
        print(re.sub(r"\\(.)", r"\1", m.group(1)))
' <<< "$blank" || true)
    if [ -n "$cmd" ]; then
        PRODUCT_DB_ENTRY="product=$cmd"; PRODUCT_DB_SOURCE="служба postgres в compose $PRODUCT_PATH"
    else
        PRODUCT_DB_SOURCE="в compose $PRODUCT_PATH службы postgres нет, BACKUP_DBS и STACK_DB_DUMP_CMD пусты"
    fi
}

PRODUCT_POWER_STATE="${PRODUCT_POWER_STATE:-$PANEL_STATE_DIR/product-power.json}"

# Один прогон за раз (Д-10, единый паттерн демонов): cron + ручной запуск не
# должны дампить наперегонки. Лок — сервисный каталог (конвенция К-1б).
LOCK_FILE="$LOG_DIR/locks/${SERVICE_LOCKS_SUBDIR:-services}/backup.lock"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>>"$LOCK_FILE"
# Дверь выката (`--базы-в`) без копии не идёт: «прогон уже идёт» для неё отказ, а не
# нормальный выход 0, иначе миграция началась бы без дампа.
if [ "${1:-}" = "--базы-в" ]; then
    INTO="${2:-}"
    [ -n "$INTO" ] || { say "backup: --базы-в требует каталог — дамп не снят"; exit 1; }
    flock -n 9 || { say "backup: лок занят ($LOCK_FILE) — другой прогон дампит, дамп не снят"; exit 1; }
    if [ -s "$PRODUCT_POWER_STATE" ]; then
        say "backup: продукт выключен владельцем ($PRODUCT_POWER_STATE) — базы не работают, дамп не снят"
        exit 1
    fi
    [ -n "${BACKUP_DBS:-}" ] || { say "backup: BACKUP_DBS пуст — снимать нечего, дамп не снят"; exit 1; }
    python3 "$COPY_SEAL" start "$INTO"
    say "=== дампы баз → $INTO ==="
    дампы_баз "$INTO"
    say "=== дампы баз: отказов $DB_FAILURES ==="
    [ "$DB_FAILURES" = 0 ] && python3 "$COPY_SEAL" seal "$INTO"
    exit
fi
flock -w "${BACKUP_LOCK_WAIT_SEC:-900}" 9 || { say "прогон уже идёт (лок $LOCK_FILE) — выхожу"; exit 0; }

STAMP=$(date +"$COPY_NAME_FORMAT")
DEST="$BACKUP_DIR/$STAMP"
# Место под новую копию — до неё: неполная копия ЭТОЙ ночи бывает единственной со свежим дампом.
# Две, а не три: третьей станет сегодняшняя, если не выйдет целой.
NEPOLNYE=$(убрать_неполные "$BACKUP_DIR" "$OWN_COPY_MASK" 2
    while IFS=$'\t' read -r gde maska _; do
        [ -z "$maska" ] || убрать_неполные "${gde//\$BACKUP_DIR/$BACKUP_DIR}" "$maska" 3
    done <<< "$PRE_DEPLOY_ROWS")
while IFS= read -r stroka; do
    [ -n "$stroka" ] && say "$stroka"
done <<< "$NEPOLNYE"
python3 "$COPY_SEAL" start "$DEST" || { say "каталог копии $DEST не создан (диск?) — прежние копии целы"; exit 1; }
say "=== дамп начат → $DEST ==="
FAILURES=0

# ── 1. git bundle каталога проекта ──────────────────────────────────────────
if git -C "$PROJECT_DIR" rev-parse --git-dir >/dev/null 2>&1; then
    # Целостность — фактом, не заявлением: bundle verify стоит секунду, а
    # битый бэкап, найденный в момент восстановления, стоит всего.
    # Имя даёт mv после проверки: повтор в ту же минуту пишет в каталог, где уже лежит целый bundle.
    BUNDLE_DRAFT="$DEST/project.bundle.НЕПОЛНЫЙ"
    if git -C "$PROJECT_DIR" bundle create "$BUNDLE_DRAFT" --all 2>/dev/null \
       && git -C "$PROJECT_DIR" bundle verify "$BUNDLE_DRAFT" >/dev/null 2>&1 \
       && mv "$BUNDLE_DRAFT" "$DEST/project.bundle"; then
        say "1. git bundle: $(du -h "$DEST/project.bundle" | cut -f1) (bundle verify — OK)"
    else
        # Пустой репозиторий (ни одного коммита) тоже сюда попадает — bundle
        # нечего паковать; след обязателен, падение не нужно.
        say "1. git bundle НЕ создан или не прошёл verify (репо пустое или битое) — смотрите git -C $PROJECT_DIR log"
        rm -f "$BUNDLE_DRAFT"
        FAILURES=$((FAILURES + 1))
    fi
else
    say "1. $PROJECT_DIR не git-репозиторий — bundle пропущен (до git init первой задачи)"
fi

# ── 2. память, handover и живое состояние (не только закоммиченное) ─────────
TAR_LIST=()
for p in "память" "docs/handover" "STATE.md" "dev-map.yaml" "MEMORY.md" "CLAUDE.md"; do
    [ -e "$PROJECT_DIR/$p" ] && TAR_LIST+=("$p")
done
if [ "${#TAR_LIST[@]}" -gt 0 ]; then
    pack_archive "2. состояние: ${TAR_LIST[*]}" state.tar.gz -C "$PROJECT_DIR" "${TAR_LIST[@]}"
else
    say "2. состояния ещё нет (ни памяти, ни handover) — нормально до первой сессии"
fi

# ── 2б. следы живой проверки (вне репозитория) ─────────────────────────────
# Следы вынесены из гита за репозиторий, то есть из bundle выпали, а на них
# ссылаются пути «след:» состояния живой проверки: без них её записи — ссылки
# в пустоту. Корень — тот же, что у приборов (live_check_trace_root в config.py).
TRACE_ROOT="${LIVE_CHECK_TRACE_ROOT:-$LOG_DIR/живая-проверка}"
if [ -d "$TRACE_ROOT" ]; then
    pack_archive "2б. следы живой проверки: $TRACE_ROOT" live-check-traces.tar.gz \
        -C "$(dirname "$TRACE_ROOT")" "$(basename "$TRACE_ROOT")"
else
    say "2б. следов живой проверки нет ($TRACE_ROOT) — нормально до первой проверки"
fi

# ── 2в. сообщения владельца (вне репозитория) ──────────────────────────────
# Входящие пишет диспетчер канала (журналы и каталог inbox), исходящие —
# дверь отправки. Второго экземпляра нет: Telegram боту прошлое не отдаёт.
# inbox/секреты не копируем: ключ, лежащий вторым экземпляром, — лишнее место
# утечки, а хранилище это временное (secret-intake.py --переложить).
INBOX_MAX_MB=200
MESSAGE_LIST=()
for p in inbox.jsonl tg_out.jsonl confirmations.jsonl consent-buttons.jsonl inbox; do
    [ -e "$LOG_DIR/$p" ] && MESSAGE_LIST+=("$p")
done
if [ "${#MESSAGE_LIST[@]}" -gt 0 ]; then
    MESSAGE_SKIP=(--exclude=inbox/секреты)
    MESSAGE_NOTE="без inbox/секреты"
    # Видимый размер, а не занятые блоки: tar читает именно его. `|| true`:
    # файл, перенесённый в «обработано» во время обхода, даёт du код 1.
    INBOX_MB=$(du -sm --apparent-size --exclude=секреты "$LOG_DIR/inbox" 2>/dev/null | cut -f1 || true)
    if [ "${INBOX_MB:-0}" -gt "$INBOX_MAX_MB" ]; then
        MESSAGE_SKIP+=(--exclude=inbox/файлы)
        MESSAGE_NOTE="$MESSAGE_NOTE; inbox/файлы НЕ в копии: входящие ${INBOX_MB} МБ больше предела $INBOX_MAX_MB МБ"
    fi
    # Агент переносит прочитанное из inbox в inbox/обработано и во время чтения. Порядок по имени
    # ставит кириллический каталог после новых сообщений (имена — цифры): перенесённое читается там.
    pack_archive "2в. сообщения владельца: ${MESSAGE_LIST[*]} ($MESSAGE_NOTE)" owner-messages.tar.gz \
        -C "$LOG_DIR" --sort=name --anchored "${MESSAGE_SKIP[@]}" "${MESSAGE_LIST[@]}"
else
    say "2в. сообщений владельца нет ($LOG_DIR/inbox) — нормально до первого сообщения"
fi

# ── 3. crontab агента ───────────────────────────────────────────────────────
CRONTAB_DRAFT="$DEST/crontab.txt.НЕПОЛНЫЙ"
if crontab -l > "$CRONTAB_DRAFT" 2>/dev/null && mv "$CRONTAB_DRAFT" "$DEST/crontab.txt"; then
    say "3. crontab: $(wc -l < "$DEST/crontab.txt") строк"
else
    say "3. crontab пуст или недоступен — расписание демонов не сохранено (01-SPEC §9 ещё не выполнен?)"
    rm -f "$CRONTAB_DRAFT"
    FAILURES=$((FAILURES + 1))
fi

# ── 4. корень установки (конфиги) ──────────────────────────────────────────
# Путь берётся от КОРНЯ: зашитое «/etc/harness» на чужой машине сохраняло бы
# пустоту и отчитывалось «сохранено» (владелец 21.09: «ставить на любую машину»).
KOREN_UST="$(konf_koren)"
pack_archive "4. корень установки: $KOREN_UST" etc-harness.tar.gz \
    -C "$(dirname "$KOREN_UST")" "$(basename "$KOREN_UST")"

# ── 5. базы продукта — по списку из harness.conf ────────────────────────────
# Формат BACKUP_DBS: одна СТРОКА = один дамп «имя=команда» (разделитель
# записей — перевод строки, решение Д-9 задокументировано в harness.conf:
# внутри команды дампа законны и «;», и «|», резать по ним нельзя).
# Команда пишет дамп в stdout, мы кладём его в файл. Список пуст — базу
# продукта ищет база_продукта() по данным установки: пустой список не значит,
# что базы нет.
# Продукт может быть ВЫКЛЮЧЕН НАМЕРЕННО (scripts/product-power.sh): тогда его
# контейнер с базой не работает, команда дампа падает, и ночной бэкап считал бы
# это неудачей КАЖДУЮ ночь. Сторож, который кричит всегда, перестаёт быть
# сторожем — его отключают, и вместе с ним исчезает настоящий сигнал.
#
# Молча пропускать тоже нельзя ([[disable-a-dangerous-mechanism-by-data]]: спящий
# механизм выглядит живым). Поэтому строка в журнале называет и состояние, и
# дату выключения, и где лежит последний дамп — тот, что снял сам выключатель
# перед остановкой.
if [ -s "$PRODUCT_POWER_STATE" ]; then
    KOGDA=$(python3 -c "
import json, sys
try:
    print(json.load(open(sys.argv[1], encoding='utf-8')).get('когда', 'дата неизвестна'))
except Exception:
    print('дата нечитаема')
" "$PRODUCT_POWER_STATE" 2>/dev/null || echo "дата нечитаема")
    # `|| true` обязателен: под set -e + pipefail отсутствие файлов роняет
    # весь демон, и бэкап не доходит до ротации ([[failure-under-set-e-is-silent]]).
    POSLEDNIJ=$(ls -1t "$BACKUP_DIR"/produkt-pered-vykluchenim-*.dump 2>/dev/null | head -1 || true)
    say "5. базы продукта не копируем: продукт ВЫКЛЮЧЕН владельцем ($KOGDA)."
    say "   Последний дамп: ${POSLEDNIJ:-не найден — это повод разобраться}"
    say "   Включить обратно: bash scripts/product-power.sh on"
else
    if [ -z "${BACKUP_DBS:-}" ]; then
        PRODUCT_DB_KNOWN=1
        база_продукта || PRODUCT_DB_KNOWN=0
        BACKUP_DBS="$PRODUCT_DB_ENTRY"
        if [ "$PRODUCT_DB_KNOWN" = 0 ]; then
            say "5. база продукта НЕ снята: $PRODUCT_DB_SOURCE"
            FAILURES=$((FAILURES + 1))
        elif [ -n "$BACKUP_DBS" ]; then
            say "5. BACKUP_DBS пуст — база продукта найдена: $PRODUCT_DB_SOURCE"
        else
            say "5. базы продукта не найдено ($PRODUCT_DB_SOURCE) — копии базы нет"
        fi
    fi
    дампы_баз "$DEST"
    FAILURES=$((FAILURES + DB_FAILURES))
fi

# ── ротация ─────────────────────────────────────────────────────────────────
if [ "$FAILURES" = 0 ]; then
    python3 "$COPY_SEAL" seal "$DEST" || { say "печать целой копии не поставлена: $DEST"; FAILURES=1; }
else
    say "копия неполная (отказов $FAILURES) — целой не считается, старых не заменяет"
fi
ROT_VYVOD=$(ротация_каталогов "$BACKUP_DIR" "$BACKUP_KEEP_DAYS") || ROT_OTKAZ=1
while IFS= read -r stroka; do
    [ -n "$stroka" ] && say "$stroka"
done <<< "$ROT_VYVOD"
PRE_VYVOD=$(ротация_перед_выкатом "$BACKUP_DIR" "$PRE_DEPLOY_KEEP") || PRE_OTKAZ=1
while IFS= read -r stroka; do
    [ -n "$stroka" ] && say "$stroka"
done <<< "$PRE_VYVOD"
STARYE_FAJLY=$(старые_файлы_рядом "$BACKUP_DIR" "$BACKUP_KEEP_DAYS")
[ -n "$STARYE_FAJLY" ] && say "$STARYE_FAJLY"
if [ "${ROT_OTKAZ:-0}" != 0 ] || [ "${PRE_OTKAZ:-0}" != 0 ]; then
    # Копии, которые не удаляются, — это заполняющийся диск и, значит, будущая
    # потеря копий: И-1. Метки не будет, сторож меток назовёт демона утром.
    # В счёт идёт ОДИН отказавший шаг: три неубранных каталога — это одна
    # причина, а «отказов шагов: 3» читалось бы как «упали bundle, tar и crontab».
    say "ротация: старые копии убраны не все (пути и причины выше) — считаю прогон неудачным"
    FAILURES=$((FAILURES + 1))
fi

# ── итог ────────────────────────────────────────────────────────────────────
TOTAL=$(du -sh "$DEST" 2>/dev/null | cut -f1)
say "=== дамп завершён: $TOTAL в $DEST, отказов шагов: $FAILURES ==="
if [ "$FAILURES" -gt 0 ]; then
    NEPOLNYH=$(сколько_неполных "$BACKUP_DIR"); [ -z "$NEPOLNYH" ] || say "$NEPOLNYH"
    # Полупустой бэкап страховкой не считается: метки нет, heartbeat-watch
    # назовёт демона утром.
    exit 1
fi
touch "$HEARTBEAT_DIR/backup"
