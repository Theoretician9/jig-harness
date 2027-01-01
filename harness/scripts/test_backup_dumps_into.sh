#!/usr/bin/env bash
#
# test_backup_dumps_into.sh — проба двух свойств backup.sh, перенесённых из
# опыта копии сети (триаж-46, №9-10, D3):
#
#   1. права копий не зависят от umask вызывающего: каталоги 700, файлы 600
#      (дампы несут данные покупателей, а cron и ручной запуск ходят с 022);
#   2. `backup.sh --базы-в <каталог>` — дампы ВСЕХ баз из BACKUP_DBS для двери
#      выката: код ≠ 0 при любой неудаче (выкат не идёт без копии), ничего из
#      ночной работы; ночной прогон держит в $BACKUP_DIR/перед-выкатом пять
#      новейших каталогов ПО ИМЕНИ и не зовёт этот каталог чужим.
#
# Стенд целиком свой во временном каталоге: install.conf, harness.conf, корень
# установки (HARNESS_HOME), LOG_DIR с локом, BACKUP_DIR, HEARTBEAT_DIR, проект,
# свой crontab в PATH. «Базы» — файлы стенда, команда дампа — `cat` из
# BACKUP_DBS. Механизм зовётся под `env -i`: окружение старше конфига
# (konf_zagruzit), и унаследованный BACKUP_DIR увёл бы прогон в живые копии.
# Механизм копируется в стенд рядом с config.sh: он ищет загрузчик от своего
# пути, поэтому дверь подмены HARNESS_BACKUP_SH (путь мутированной копии)
# работает из любого каталога.
#
#   bash scripts/test_backup_dumps_into.sh
# Код возврата: 0 — зелёная, 1 — красная.
set -uo pipefail
export LC_ALL=C.UTF-8

KOREN="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
MECHANISM="${HARNESS_BACKUP_SH:-$KOREN/harness/demons/backup.sh}"
[ -r "$MECHANISM" ] || { echo "ПРОБА: нет механизма $MECHANISM"; echo "ПРОБА: КРАСНАЯ"; exit 1; }

# shellcheck disable=SC1091
source "$KOREN/scripts/lib/selftest_cases.sh"

T=$(mktemp -d -t proba-backup-dumps-into-XXXXXX)
LOCK_HOLDER=""
cleanup() {
    if [ -n "$LOCK_HOLDER" ]; then
        pkill -P "$LOCK_HOLDER" 2>/dev/null
        kill "$LOCK_HOLDER" 2>/dev/null
    fi
    rm -rf "$T"
}
trap cleanup EXIT

mkdir -p "$T/h/harness/demons" "$T/h/harness/config" "$T/h/scripts/lib" "$T/bin" "$T/src"
cp "$MECHANISM" "$T/h/harness/demons/backup.sh"
cp "$KOREN/scripts/lib/config.sh" "$KOREN/scripts/lib/say.sh" "$KOREN/scripts/lib/copy_seal.py" "$KOREN/scripts/lib/db_dumps.sh" "$T/h/scripts/lib/"
# Маски дампов выката механизм читает из реестра создателей, а не держит у себя.
cp "$KOREN/scripts/check-retention.py" "$T/h/scripts/"
cp "$KOREN/harness/config/retention.yaml" "$T/h/harness/config/"
BS="$T/h/harness/demons/backup.sh"

# Свой crontab: живой `crontab -l` положил бы расписание машины в стенд.
printf '#!/usr/bin/env bash\necho "# расписание стенда"\n' > "$T/bin/crontab"
chmod +x "$T/bin/crontab"

printf -- '--\n-- PostgreSQL database dump\n--\nCREATE TABLE x();\nCOPY x FROM stdin;\n\\.\n--\n-- PostgreSQL database dump complete\n--\n' \
    > "$T/src/pg.dump"
printf -- '-- MySQL dump 10.13  Distrib 8.0.36\nCREATE TABLE `x` (id int);\nINSERT INTO `x` VALUES (1);\n\n-- Dump completed on 2026-11-09  3:00:01\n' \
    > "$T/src/mysql.dump"
printf -- '--\n-- PostgreSQL database dump\n--\nCREATE TABLE x();\nCOPY x FROM stdin;\n1\t2\n3\t' > "$T/src/pg-cut.dump"

# Стенд: $1 = имя; $2, $3, $4 = команды баз alfa, beta, gamma (пусто — целые
# дампы pg, mysql, pg). $5 = «пусто» — BACKUP_DBS пуст. Печатает путь стенда.
# BACKUP_DIR НЕ создаётся заранее: его права — тоже дело механизма.
stand() {
    local s="$T/$1" dbs
    mkdir -p "$s/home" "$s/log" "$s/hb" "$s/proekt/память"
    # Проект — настоящий репозиторий с памятью: ночной путь снимает с него
    # bundle и tar, и проба прав судит все виды файлов копии.
    ( cd "$s/proekt" && git init -q . && echo x > a.txt && echo m > память/m.md \
      && git add -A && git -c user.name=t -c user.email=t@t commit -qm проба ) >/dev/null 2>&1
    cat > "$s/install.conf" <<CONF
PROJECT_DIR="$s/proekt"
LOG_DIR="$s/log"
HEARTBEAT_DIR="$s/hb"
CONF
    dbs="alfa=${2:-cat $T/src/pg.dump}
beta=${3:-cat $T/src/mysql.dump}
gamma=${4:-cat $T/src/pg.dump}"
    [ "${5:-}" = пусто ] && dbs=""
    cat > "$s/harness.conf" <<CONF
BACKUP_DIR="$s/backup"
BACKUP_KEEP_DAYS=14
SERVICE_LOCKS_SUBDIR="services"
BACKUP_DBS="$dbs"
CONF
    printf '%s' "$s"
}

# Прогон механизма на стенде $1, остальное — доводы. Итог в OUT и RC.
# umask 022 задан явно: права копий обязан ставить механизм, а не вызывающий.
run_bs() {
    local s="$1"; shift
    OUT=$(cd "$s" && umask 022 && env -i PATH="$T/bin:$PATH" HOME="$s/home" LC_ALL=C.UTF-8 \
          HARNESS_HOME="$s/home" HARNESS_INSTALL_CONF="$s/install.conf" \
          HARNESS_CONF="$s/harness.conf" PRODUCT_POWER_STATE="$s/power.json" \
          bash "$BS" "$@" 2>&1)
    RC=$?
}

kod() { [ "$RC" != 0 ] && echo "≠0" || echo 0; }
# Без pipefail: grep -q выходит на первом совпадении, и SIGPIPE пишущего в трубу
# превращал бы найденное в «нет».
est() { if (set +o pipefail; eval "$1"); then echo да; else echo нет; fi; }
show_out() { printf '%s\n' "$OUT" | sed 's/^/        | /'; }

# Имена баз — РАЗБОРОМ BACKUP_DBS стенда, тем же правилом, что у механизма
# («имя=команда», строка = запись): список не вписан в пробу руками.
# Конфиг читает тот же загрузчик, что и механизм, под `env -i`.
db_names() { # $1 = стенд → имена баз через пробел
    env -i PATH="$PATH" HOME="$1/home" HARNESS_HOME="$1/home" \
        HARNESS_INSTALL_CONF="$1/install.conf" HARNESS_CONF="$1/harness.conf" \
        bash -c 'source "$1"; konf_zagruzit; printf "%s\n" "${BACKUP_DBS:-}"' _ "$T/h/scripts/lib/config.sh" \
        | sed 's/^ *//;s/ *$//' | grep -v '^$' | sed 's/=.*//' | tr '\n' ' ' | sed 's/ $//'
}
# Ночной путь оставляет датированный каталог в BACKUP_DIR; режиму --базы-в он чужой.
night_dir() { find "$1/backup" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9]-*_*' 2>/dev/null | head -1; }
night_ran() { [ -n "$(night_dir "$1")" ] && echo да || echo нет; }
# Права всего, что лежит под каталогом $1 (включая его самого): нарушители по
# имени и число файлов. Пустое дерево — «файлов: 0», и это провал случая.
rights() { # $1 = каталог → «каталоги не 700: …; файлы не 600: …; файлов: N»
    local bad_d bad_f n
    [ -d "$1" ] || { printf 'каталога нет'; return; }
    bad_d=$(find "$1" -type d ! -perm 700 -printf '%P(%m) ' 2>/dev/null)
    bad_f=$(find "$1" -type f ! -perm 600 -printf '%P(%m) ' 2>/dev/null)
    n=$(find "$1" -type f | wc -l)
    printf 'каталоги не 700: %s; файлы не 600: %s; файлов есть: %s' \
        "${bad_d% }" "${bad_f% }" "$([ "$n" -gt 0 ] && echo да || echo нет)"
}
full_dumps() { # $1 = каталог, $2… = имена баз → «имя:да|нет …» (дочитан ли db-<имя>.dump)
    local d="$1" n out=""; shift
    for n in "$@"; do
        if tail -c 4096 "$d/db-$n.dump" 2>/dev/null \
            | grep -qF -e 'PostgreSQL database dump complete' -e '-- Dump completed on'; then
            out="$out $n:да"
        else out="$out $n:нет"; fi
    done
    printf '%s' "${out# }"
}

SEALER="$KOREN/scripts/lib/copy_seal.py"
sealed_dumps() { # $1 = каталог: семь целых копий выката 1–7 ноября
    local i
    for i in 1 2 3 4 5 6 7; do
        mkdir -p "$1/2026110$i-120000-0a1b2c3$i"; echo x > "$1/2026110$i-120000-0a1b2c3$i/db-alfa.dump"
        python3 "$SEALER" seal "$1/2026110$i-120000-0a1b2c3$i"
    done
}
printf '#!/usr/bin/env bash\nprintf "Use%%%%\\n %%s%%%%\\n" "$(cat "%s/disk-pct" 2>/dev/null || echo 10)"\n' "$T" > "$T/bin/df"
chmod +x "$T/bin/df"
RIGHTS_OK="каталоги не 700: ; файлы не 600: ; файлов есть: да"
PRE="перед-выкатом"
INTO_NAME="20261114-120000-0a1b2c3d"

echo "--- права копий и backup.sh --базы-в ($MECHANISM)"

# ── (а) права копий при umask 022 вызывающего ──────────────────────────────
# 1. БОЛЬНОЙ: ночная копия ложилась с правами вызывающего (644/755): дамп базы
# с данными покупателей читал любой пользователь машины.
S=$(stand a1)
run_bs "$S"
NIGHT=$(night_dir "$S")
case_check "БОЛЬНОЙ (а): ночная копия при umask 022 — каталоги 700, файлы 600 (bundle, tar, crontab, дампы)" \
    "$RIGHTS_OK" "$(rights "${NIGHT:-$S/backup/нет-ночной-копии}")"
case_check "(а): дампы всех баз списка есть в ночной копии — права судят и их" \
    "$(db_names "$S" | sed 's/\([^ ]*\)/\1:да/g')" "$(full_dumps "${NIGHT:-/nonexistent}" $(db_names "$S"))"
case_check "БОЛЬНОЙ (а): каталог копий, созданный механизмом, — 700" \
    "700" "$(stat -c %a "$S/backup" 2>/dev/null || echo нет)"

# ── (в) --базы-в: дампы всех баз для двери выката ──────────────────────────
# 2. Здоровый: каждая база списка дала дочитанный дамп, права 600/700, ничего
# из ночной работы (ни bundle/tar/crontab, ни метки, ни ночного каталога).
S=$(stand v2)
INTO="$S/backup/$PRE/$INTO_NAME"
run_bs "$S" --базы-в "$INTO"
NAMES=$(db_names "$S")
case_check "(в): разбор BACKUP_DBS стенда дал список баз — пустой список был бы провалом" \
    "alfa beta gamma" "$NAMES"
# shellcheck disable=SC2086
case_check "(в) здоровый --базы-в: код 0, каждая база списка — дочитанный db-<имя>.dump" \
    "код 0; $(printf '%s' "$NAMES" | sed 's/\([^ ]*\)/\1:да/g')" "код $(kod); $(full_dumps "$INTO" $NAMES)"
[ "$RC" = 0 ] || show_out
EXTRA=$(find "$INTO" -mindepth 1 -maxdepth 1 ! -name 'db-*.dump' ! -name .copy-seal -printf '%f ' 2>/dev/null)
case_check "(в) здоровый --базы-в: лишнего в каталоге нет, метки нет, ночного прогона нет" \
    "лишнее: ; метка: нет; ночной прогон: нет" \
    "лишнее: ${EXTRA% }; метка: $(est '[ -e "$S/hb/backup" ]'); ночной прогон: $(night_ran "$S")"
case_check "БОЛЬНОЙ (а)+(в): права дампов --базы-в при umask 022 — 700/600" \
    "$RIGHTS_OK" "$(rights "$INTO")"

# 3. БОЛЬНОЙ: команда одной базы падает — код ≠ 0, база названа. Ноль здесь
# пустил бы миграцию без копии этой базы.
S=$(stand v3 "" false "")
run_bs "$S" --базы-в "$S/backup/$PRE/$INTO_NAME"
case_check "БОЛЬНОЙ (в): команда базы beta упала — код ≠ 0, beta названа, ночного прогона нет" \
    "код ≠0; beta: да; ночной прогон: нет" \
    "код $(kod); beta: $(est 'printf "%s" "$OUT" | grep -q beta'); ночной прогон: $(night_ran "$S")"

# 4. БОЛЬНОЙ: дамп оборван без маркера — .НЕПОЛНЫЙ и код ≠ 0.
S=$(stand v4 "" "" "cat $T/src/pg-cut.dump")
INTO="$S/backup/$PRE/$INTO_NAME"
run_bs "$S" --базы-в "$INTO"
case_check "БОЛЬНОЙ (в): дамп gamma оборван — db-gamma.dump.НЕПОЛНЫЙ и код ≠ 0" \
    "код ≠0; НЕПОЛНЫЙ: да; целый gamma: нет" \
    "код $(kod); НЕПОЛНЫЙ: $(est '[ -s "$INTO/db-gamma.dump.НЕПОЛНЫЙ" ]'); целый gamma: $(est '[ -e "$INTO/db-gamma.dump" ]')"

# 5. БОЛЬНОЙ: лок держит другой прогон. Ночной код при занятом локе выходит 0
# («прогон уже идёт») — дверь сочла бы дамп снятым.
S=$(stand v5)
mkdir -p "$S/log/locks/services"
flock "$S/log/locks/services/backup.lock" bash -c 'touch "$1"; exec sleep 120' _ "$S/held" &
LOCK_HOLDER=$!
for _ in $(seq 50); do [ -e "$S/held" ] && break; sleep 0.1; done
run_bs "$S" --базы-в "$S/backup/$PRE/$INTO_NAME"
pkill -P "$LOCK_HOLDER" 2>/dev/null; kill "$LOCK_HOLDER" 2>/dev/null; LOCK_HOLDER=""
case_check "БОЛЬНОЙ (в): лок занят — код ≠ 0 и слово «лок», дампов 0" \
    "код ≠0; лок: да; дампов: 0" \
    "код $(kod); лок: $(est 'printf "%s" "$OUT" | grep -qi лок'); дампов: $(ls "$S/backup/$PRE/$INTO_NAME"/db-*.dump 2>/dev/null | wc -l)"

# 6. Продукт выключен владельцем: базы не работают, дверь узнаёт это словами.
S=$(stand v6)
printf '{"когда":"2026-11-10T09:00:00","контейнеры":["a"],"сайт":1,"cron":1}' > "$S/power.json"
run_bs "$S" --базы-в "$S/backup/$PRE/$INTO_NAME"
case_check "(в): продукт выключен — код ≠ 0 и слово «выключен», дампов и ночи нет" \
    "код ≠0; выключен: да; дампов: 0; ночной прогон: нет" \
    "код $(kod); выключен: $(est 'printf "%s" "$OUT" | grep -qi выключен'); дампов: $(ls "$S/backup/$PRE/$INTO_NAME"/db-*.dump 2>/dev/null | wc -l); ночной прогон: $(night_ran "$S")"

# 7. БОЛЬНОЙ: список баз пуст — снимать нечего, и ноль читался бы «копия есть».
S=$(stand v7 "" "" "" пусто)
run_bs "$S" --базы-в "$S/backup/$PRE/$INTO_NAME"
case_check "БОЛЬНОЙ (в): BACKUP_DBS пуст — код ≠ 0 и ключ назван, ночного прогона нет" \
    "код ≠0; BACKUP_DBS: да; ночной прогон: нет" \
    "код $(kod); BACKUP_DBS: $(est 'printf "%s" "$OUT" | grep -q BACKUP_DBS'); ночной прогон: $(night_ran "$S")"

# 8. Каталог не задан — отказ, а не ночной прогон.
S=$(stand v8)
run_bs "$S" --базы-в
case_check "(в): --базы-в без каталога — код ≠ 0, ночного прогона нет" \
    "код ≠0; ночной прогон: нет" "код $(kod); ночной прогон: $(night_ran "$S")"

# 9. И-1: --базы-в не убирает соседей своего каталога. Каталог назначает
# вызывающий; ротация «рядом с ним» снесла бы чужое по любому пути.
S=$(stand v9)
for i in 1 2 3 4 5 6 7; do mkdir -p "$T/v9-ryadom/2026110$i-120000-0a1b2c3$i"; done
run_bs "$S" --базы-в "$T/v9-ryadom/20261114-120000-0a1b2c3d"
case_check "И-1 (в): соседи каталога --базы-в вне перед-выкатом не тронуты (7 из 7)" \
    "7" "$(find "$T/v9-ryadom" -mindepth 1 -maxdepth 1 -type d -name '2026110*' | wc -l)"

# ── (в) ночной прогон и каталог перед-выкатом ──────────────────────────────
# 10. Каталог перед-выкатом — свой: ночь не зовёт его чужим; рядом настоящий
# чужой — фильтр по имени не вправе заглушить строку о чужих.
S=$(stand v10)
mkdir -p "$S/backup/$PRE/20261001-000000-0a1b2c3d" "$S/backup/x-чужой"
touch -d '30 days ago' "$S/backup/$PRE" "$S/backup/x-чужой"
run_bs "$S"
CHUZHIH=$(printf '%s' "$OUT" | sed -n 's/.*чужих каталогов старше [0-9]* дн\. — \([0-9]*\) .*/\1/p' | tail -1)
case_check "(в): старый «перед-выкатом» не чужой, x-чужой — по-прежнему чужой" \
    "ротация прошла: да; чужих: 1" \
    "ротация прошла: $(est 'printf "%s" "$OUT" | grep -q "удалено старых каталогов"'); чужих: ${CHUZHIH:-0}"

# 11. БОЛЬНОЙ: ротация перед-выкатом держит 2 новейшие ЦЕЛЫЕ по дате в имени; шестая без печати
# (дамп недоснят) в счёт не идёт и остаётся.
# Время изменения выставлено наоборот: ротация по mtime убрала бы новые.
S=$(stand v11)
for i in 1 2 3 4 5 6 7; do
    mkdir -p "$S/backup/$PRE/2026110$i-120000-0a1b2c3$i"
    echo x > "$S/backup/$PRE/2026110$i-120000-0a1b2c3$i/db-alfa.dump"
    [ "$i" = 6 ] || python3 "$SEALER" seal "$S/backup/$PRE/2026110$i-120000-0a1b2c3$i"
    touch -d "$i days ago" "$S/backup/$PRE/2026110$i-120000-0a1b2c3$i"
done
run_bs "$S"
LEFT=$(find "$S/backup/$PRE" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' 2>/dev/null | sort | tr '\n' ' ')
case_check "БОЛЬНОЙ (в): из 7 каталогов перед-выкатом остались 2 новейших целых и недоснятый между ними" \
    "20261105-120000-0a1b2c35 20261106-120000-0a1b2c36 20261107-120000-0a1b2c37 " \
    "$LEFT"
case_check "(в): ротация перед-выкатом назвала счёт («перед-выкатом … удалено 4»)" \
    "да" "$(est 'printf "%s" "$OUT" | grep -qE "перед-выкатом.*удалено 4([^0-9]|$)"')"

# 12. Ротация не трогает файлы и каталоги не своего вида, положенные в
# перед-выкатом руками (И-1: судьбу ручной копии решает владелец). Их имена
# старше всех по сортировке: ротация без фильтра вида убрала бы их первыми.
S=$(stand v12)
mkdir -p "$S/backup/$PRE"
sealed_dumps "$S/backup/$PRE"
: > "$S/backup/$PRE/ручная-копия.dump"
: > "$S/backup/$PRE/20261100-120000-0a1b2c30"
mkdir -p "$S/backup/$PRE/20261100-120000" "$S/backup/$PRE/0-ручной-каталог"
run_bs "$S"
case_check "И-1 (в): файл, положенный в перед-выкатом руками, ротация не тронула" \
    "да" "$(est '[ -e "$S/backup/$PRE/ручная-копия.dump" ]')"
case_check "И-1 (в): файл с именем своего вида и каталоги чужого вида ротация не тронула" \
    "файл: да; без sha: да; ручной: да; своих осталось: 2" \
    "файл: $(est '[ -f "$S/backup/$PRE/20261100-120000-0a1b2c30" ]'); без sha: $(est '[ -d "$S/backup/$PRE/20261100-120000" ]'); ручной: $(est '[ -d "$S/backup/$PRE/0-ручной-каталог" ]'); своих осталось: $(find "$S/backup/$PRE" -mindepth 1 -maxdepth 1 -type d -name '2026110?-120000-0a1b2c3?' | wc -l)"

# 13. БОЛЬНОЙ И-1: BACKUP_PRE_DEPLOY_KEEP не целое положительное (0, нечисло,
# ведущий ноль) — ротация отказывает вслух и не убирает ни одного каталога.
# «Держать 0» снесло бы и дамп выката, который только что прошёл.
for KEEP in 0 abc 05 -1; do
    S=$(stand "v13-${KEEP}")
    sealed_dumps "$S/backup/$PRE"
    printf 'BACKUP_PRE_DEPLOY_KEEP="%s"\n' "$KEEP" >> "$S/harness.conf"
    run_bs "$S"
    case_check "БОЛЬНОЙ И-1 (в): BACKUP_PRE_DEPLOY_KEEP=$KEEP — 7 из 7 на месте, ключ назван, код ≠ 0" \
        "осталось: 7; ключ: да; код ≠0" \
        "осталось: $(find "$S/backup/$PRE" -mindepth 1 -maxdepth 1 -type d | wc -l); ключ: $(est 'printf "%s" "$OUT" | grep -q BACKUP_PRE_DEPLOY_KEEP'); код $(kod)"
done

# ── (д) ежедневные: три последних дня и три целых новее ────────────────────
nights() { # $1 = каталог, $2… = «дней назад» либо «дней назад!» (без печати)
    local dir=$1 day name; shift
    for day in "$@"; do
        name="$dir/$(date -d "-${day%!} days -1 hour" +%Y-%m-%d_%H%M)"
        mkdir -p "$name"
        cp "$NIGHT"/* "$name/"
        [[ "$day" == *! ]] || python3 "$SEALER" seal "$name"
    done
}
nights_left() { find "$1/backup" -mindepth 1 -maxdepth 1 -type d -name '20[0-9][0-9]-*_*' | wc -l; }
S=$(stand d1); sed -i 's/^BACKUP_KEEP_DAYS=.*/BACKUP_KEEP_DAYS=3/' "$S/harness.conf"
nights "$S/backup" 1 2 3 4 5; run_bs "$S"
case_check "БОЛЬНОЙ (д): пять старых ночей и новая — остались три последние" "осталось 3; код 0" "осталось $(nights_left "$S"); код $(kod)"
case_check "(д): целая ночная копия — с печатью" "да" "$(est '[ -s "$(night_dir "$S")/.copy-seal" ]')"
S=$(stand d2 "" false ""); sed -i 's/^BACKUP_KEEP_DAYS=.*/BACKUP_KEEP_DAYS=3/' "$S/harness.conf"
nights "$S/backup" 1! 2! 4 5 6
# Дампа beta нет и у старых: состав новой копии не беднее, и держит их одна печать.
for d in "$S"/backup/*/; do rm -f "$d/db-beta.dump"; [ ! -e "$d/.copy-seal" ] || python3 "$SEALER" seal "$d"; done
run_bs "$S"
case_check "БОЛЬНОЙ И-1 (д): новые копии неполные — три старые целые остаются" "осталось 6" "осталось $(nights_left "$S")"
# Продукт выключен: новые копии целы, но дампов в них нет — последние дампы ими не заменены.
S=$(stand d3); sed -i 's/^BACKUP_KEEP_DAYS=.*/BACKUP_KEEP_DAYS=3/' "$S/harness.conf"
nights "$S/backup" 1 2 3 7 8 9 10
rm -f "$S"/backup/"$(date -d '-1 days -1 hour' +%Y-%m-%d)"_*/db-* "$S"/backup/"$(date -d '-2 days -1 hour' +%Y-%m-%d)"_*/db-* "$S"/backup/"$(date -d '-3 days -1 hour' +%Y-%m-%d)"_*/db-*
for d in "$S"/backup/*/; do python3 "$SEALER" seal "$d"; done
printf '{"когда":"2026-11-10T09:00:00","контейнеры":["a"],"сайт":1,"cron":1}' > "$S/power.json"
run_bs "$S"
case_check "БОЛЬНОЙ И-1 (д): продукт выключен — три последние копии с дампами баз целы" "с дампами 3" \
    "с дампами $(find "$S/backup" -name db-alfa.dump | wc -l)"
# Занятый диск: ночи идут подряд, дата каталога сдвигается заглушкой date, файлы ночи стареют.
printf '#!/usr/bin/env bash\n[ "$*" = "+%%Y-%%m-%%d_%%H%%M" ] && [ -s "%s/night" ] && exec /usr/bin/date -d "-$(cat "%s/night") days -1 hour" "$1"\nexec /usr/bin/date "$@"\n' "$T" "$T" > "$T/bin/date"
printf '#!/usr/bin/env bash\n[ ! -e "%s/no-crontab" ] || exit 1\necho "# расписание стенда"\n' "$T" > "$T/bin/crontab"
chmod +x "$T/bin/date" "$T/bin/crontab"
night_name() { /usr/bin/date -d "-$1 days -1 hour" +%Y-%m-%d; }
one_night() { # $1 = стенд, $2 = дней назад
    echo "$2" > "$T/night"; run_bs "$1"; rm -f "$T/night"
    find "$1/backup" -exec touch -h -d '3 hours ago' {} +
}
has_dump() { # $1 = стенд, $2 = «дней назад» → есть ли в копии той ночи дочитанный дамп alfa
    est '[ "$(full_dumps "$(echo "'"$1"'/backup/$(night_name '"$2"')"_*)" alfa)" = alfa:да ]'
}
whole_with_dump() { # $1 = стенд → сколько копий с печатью и дочитанным дампом alfa
    local d n=0
    for d in "$1"/backup/20*/; do
        [ -s "$d/.copy-seal" ] && [ "$(full_dumps "$d" alfa)" = alfa:да ] && n=$((n + 1))
    done; echo "$n"
}
for PCT in 85 95 100; do
    # Одна целая ночь, дальше каждую ночь отказывает только crontab: дамп свежий и целый.
    S=$(stand "f$PCT"); sed -i 's/^BACKUP_KEEP_DAYS=.*/BACKUP_KEEP_DAYS=3/' "$S/harness.conf"
    echo 50 > "$T/disk-pct"; one_night "$S" 6
    echo "$PCT" > "$T/disk-pct"; touch "$T/no-crontab"
    FRESH=""; for DAY in 5 4 3 2; do one_night "$S" "$DAY"; FRESH="$FRESH$(has_dump "$S" "$DAY") "; done
    case_check "БОЛЬНОЙ И-1 (д): диск $PCT %, отказал один crontab — дамп каждой ночи на месте, целая с дампом тоже" \
        "да да да да 1" "$FRESH$(whole_with_dump "$S")"
    # Причина ушла: целая ночь снова есть, и следующая убирает неполные старше неё.
    rm -f "$T/no-crontab"; one_night "$S" 1; one_night "$S" 0
    case_check "БОЛЬНОЙ (д): диск $PCT % — после целой ночи прежние неполные убраны" "целых 3; всего 3" \
        "целых $(whole_with_dump "$S"); всего $(nights_left "$S")"
    # Место кончается посреди копии: дамп обрывается каждую ночь.
    S=$(stand "g$PCT" "sh $T/src/alfa.sh"); sed -i 's/^BACKUP_KEEP_DAYS=.*/BACKUP_KEEP_DAYS=3/' "$S/harness.conf"
    echo "cat $T/src/pg.dump" > "$T/src/alfa.sh"; echo 50 > "$T/disk-pct"; one_night "$S" 6
    echo "head -c 60 $T/src/pg.dump; exit 1" > "$T/src/alfa.sh"; echo "$PCT" > "$T/disk-pct"
    for DAY in 5 4 3 2; do one_night "$S" "$DAY"; done
    case_check "БОЛЬНОЙ И-1 (д): диск $PCT %, запись рвётся четыре ночи — последняя целая с дампом на месте" "1" "$(whole_with_dump "$S")"
done
# Двенадцать ночей подряд отказывает посторонний шаг, дамп снимается: копии не копятся.
for PCT in 50 95; do
    S=$(stand "h$PCT"); sed -i 's/^BACKUP_KEEP_DAYS=.*/BACKUP_KEEP_DAYS=3/' "$S/harness.conf"
    echo 50 > "$T/disk-pct"; one_night "$S" 14
    echo "$PCT" > "$T/disk-pct"; touch "$T/no-crontab"
    for DAY in 13 12 11 10 9 8 7 6 5 4 3 2; do one_night "$S" "$DAY"; done; rm -f "$T/no-crontab"
    case_check "БОЛЬНОЙ И-1 (д): диск $PCT %, 12 неудачных ночей — три новейшие неполные с дампом и последняя целая" \
        "всего 4; дампы: да да да; целых 1; названо: да" \
        "всего $(nights_left "$S"); дампы: $(has_dump "$S" 4) $(has_dump "$S" 3) $(has_dump "$S" 2); целых $(whole_with_dump "$S"); названо: $(est 'grep -qE "неполных копий 3, занимают [0-9]+ МБ" <<< "$OUT"')"
done
# Прежняя копия без печати с одним crontab.txt свежую неполную не заменяет.
S=$(stand d5); mkdir -p "$S/backup/2026-08-01_0400"; echo x > "$S/backup/2026-08-01_0400/crontab.txt"
touch "$T/no-crontab"; one_night "$S" 2; one_night "$S" 1; rm -f "$T/no-crontab"
case_check "БОЛЬНОЙ И-1 (д): целых нет вовсе — неполные с дампом базы остаются" "да да" "$(has_dump "$S" 2) $(has_dump "$S" 1)"
# Ночь убита KILL посреди дампа: обрывок не носит имени дампа и единственный полный не вытесняет.
# Обрывков остаётся два: старейшую ночь без дампа последняя уборка отдаёт сверх предела.
S=$(stand k1); echo 50 > "$T/disk-pct"
printf 'BACKUP_DBS="alfa=sh %s/src/alfa.sh"\n' "$T" >> "$S/harness.conf"
echo "cat $T/src/pg.dump" > "$T/src/alfa.sh"; touch "$T/no-crontab"; one_night "$S" 6
printf 'head -c 60 %s/src/pg.dump\nkill -KILL "$PPID"\n' "$T" > "$T/src/alfa.sh"
KILLED=""; for DAY in 5 4 3; do one_night "$S" "$DAY"; KILLED="$KILLED$(kod) "; done
echo "cat $T/src/pg.dump" > "$T/src/alfa.sh"; one_night "$S" 2; rm -f "$T/no-crontab"
case_check "БОЛЬНОЙ И-1 (д): три ночи подряд убиты посреди дампа — прежний полный дамп цел, обрывки названы .НЕПОЛНЫЙ" \
    "убиты: ≠0 ≠0 ≠0; полный: да; обрывков под именем дампа: 0; .НЕПОЛНЫЙ: 2" \
    "убиты: ${KILLED% }; полный: $(has_dump "$S" 6); обрывков под именем дампа: $(find "$S/backup" -name db-alfa.dump -size -61c | wc -l); .НЕПОЛНЫЙ: $(find "$S/backup" -name 'db-alfa.dump.НЕПОЛНЫЙ' | wc -l)"
# Судья сам: у неполной с дампом сверяется весь состав, а не один дамп.
abandoned() { # $1 = каталог, $2 = имя, $3… = непустые файлы: начатая и брошенная копия
    local dir="$1/$2" file; shift 2
    mkdir -p "$dir"; touch "$dir/.copy-started"
    for file in "$@"; do echo x > "$dir/$file"; done
    find "$dir" -exec touch -h -d '3 hours ago' {} +
}
J="$T/judge-bundle"
abandoned "$J" 2026-08-01_0400 db-alfa.dump project.bundle
for DAY in 2 3 4 5 6; do abandoned "$J" "2026-08-0${DAY}_0400" db-alfa.dump; done
case_check "БОЛЬНОЙ И-1 (д): целых нет — единственная неполная с дампом и project.bundle не уходит, без него остаются три" \
    "2026-08-02_0400 2026-08-03_0400 " "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 --tight | sort | tr '\n' ' ')"
# Целая новее держит только дамп: архив, которого в ней нет, последний — и целый, и .НЕПОЛНЫЙ.
sealed() { # $1 = каталог, $2 = имя, $3… = непустые файлы: целая копия с печатью
    local dir="$1/$2" file; shift 2
    mkdir -p "$dir"; for file in "$@"; do echo x > "$dir/$file"; done
    python3 "$SEALER" seal "$dir"
}
for ARCHIVE in inbox.tar.gz.НЕПОЛНЫЙ inbox.tar.gz; do
    J="$T/judge-last-$ARCHIVE"
    abandoned "$J" 2026-08-01_0400 db-alfa.dump "$ARCHIVE"
    sealed "$J" 2026-08-05_0400 db-alfa.dump
    case_check "БОЛЬНОЙ И-1 (д): диск тесен, в целой новее архива нет — копия с последним $ARCHIVE цела" \
        "" "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 --tight)"
    sealed "$J" 2026-08-06_0400 db-alfa.dump inbox.tar.gz
    case_check "(д): диск тесен, целая новее с inbox.tar.gz есть — копия с $ARCHIVE уступает место" \
        "2026-08-01_0400" "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 --tight)"
done
J="$T/judge-crowd"
abandoned "$J" 2026-08-01_0400 db-alfa.dump inbox.tar.gz.НЕПОЛНЫЙ
for DAY in 2 3 4; do abandoned "$J" "2026-08-0${DAY}_0400" db-alfa.dump; done
case_check "БОЛЬНОЙ И-1 (д): три неполные новее без архива — копия с последним inbox.tar.gz.НЕПОЛНЫЙ цела" \
    "" "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3)"
abandoned "$J" 2026-08-05_0400 db-alfa.dump inbox.tar.gz.НЕПОЛНЫЙ
case_check "(д): тот же .НЕПОЛНЫЙ есть в неполной новее — старые сверх трёх уходят" \
    "2026-08-01_0400 2026-08-02_0400 " "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 | sort | tr '\n' ' ')"
# Свежий обрывок меньше прежнего неполного архива: в нём меньше переписки, старый остаётся до целого.
for TIGHT in "" --tight; do
    J="$T/judge-small$TIGHT"
    abandoned "$J" 2026-08-01_0400 db-alfa.dump inbox.tar.gz.НЕПОЛНЫЙ
    printf '%4096s' x > "$J/2026-08-01_0400/inbox.tar.gz.НЕПОЛНЫЙ"
    touch -d '5 days ago' "$J/2026-08-01_0400/inbox.tar.gz.НЕПОЛНЫЙ" "$J/2026-08-01_0400"
    for DAY in 2 3 4 5; do abandoned "$J" "2026-08-0${DAY}_0400" db-alfa.dump inbox.tar.gz.НЕПОЛНЫЙ; done
    sealed "$J" 2026-08-06_0400 db-alfa.dump
    case_check "БОЛЬНОЙ И-1 (д): новее только обрывки меньше — большой неполный архив цел${TIGHT:+, диск тесен}" \
        "нет" "$(grep -qx 2026-08-01_0400 <<< "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 $TIGHT)" && echo ушёл || echo нет)"
done
J="$T/judge-nodump"
sealed "$J" 2026-08-01_0400 db-alfa.dump inbox.tar.gz
abandoned "$J" 2026-08-05_0400 crontab.txt inbox.tar.gz.НЕПОЛНЫЙ
echo x > "$J/2026-08-01_0400/crontab.txt"; python3 "$SEALER" seal "$J/2026-08-01_0400"
case_check "БОЛЬНОЙ И-1 (д): целая с дампом старше — свежий inbox.tar.gz.НЕПОЛНЫЙ без дампа цел" \
    "" "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 --tight)"
J="$T/judge-surplus"
abandoned "$J" 2026-08-01_0400 db-alfa.dump inbox.tar.gz.НЕПОЛНЫЙ
for DAY in 2 3; do sealed "$J" "2026-08-0${DAY}_0400" db-alfa.dump; done
case_check "БОЛЬНОЙ И-1 (д): срок вышел, в целых новее архива нет — копия с последним .НЕПОЛНЫЙ не лишняя" \
    "" "$(python3 "$SEALER" surplus "$J" '20*' 2 --same-files)"
for DAY in 4 5; do sealed "$J" "2026-08-0${DAY}_0400" db-alfa.dump inbox.tar.gz; done
case_check "(д): срок вышел, целые новее держат архив — копия с .НЕПОЛНЫЙ лишняя" \
    "да" "$(grep -qx 2026-08-01_0400 <<< "$(python3 "$SEALER" surplus "$J" '20*' 2 --same-files)" && echo да || echo нет)"
# Базы нет: свежий project.bundle старой готовой копией не заменён — имена те же, а код в ней старый.
J="$T/judge-nobase"
mkdir -p "$J/2026-08-01_0400"; echo x > "$J/2026-08-01_0400/project.bundle"; python3 "$SEALER" seal "$J/2026-08-01_0400"
abandoned "$J" 2026-08-05_0400 project.bundle
case_check "БОЛЬНОЙ И-1 (д): базы нет, диск тесен — свежая неполная с project.bundle цела при старой готовой" \
    "" "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 --tight)"
echo x > "$J/2026-08-01_0400/db-alfa.dump"; python3 "$SEALER" seal "$J/2026-08-01_0400"
case_check "(д): база есть, диск тесен — неполная без дампа уступает место новому дампу" \
    "2026-08-05_0400" "$(python3 "$SEALER" leftovers "$J" '20*' --keep 3 --tight)"
# Диск не занят — неполные не трогаются вовсе.
S=$(stand d6 "" false ""); echo 10 > "$T/disk-pct"
one_night "$S" 3; one_night "$S" 2; one_night "$S" 1
case_check "(д): диск не занят — неполные копии остаются" "осталось 3" "осталось $(nights_left "$S")"
# Каталог, который пишет выкат прямо сейчас, ночь не снимает, даже если метка начала есть, а лока нет.
S=$(stand d7); echo 97 > "$T/disk-pct"
mkdir -p "$S/backup/перед-выкатом-deploy-20261101-120000" "$S/backup/перед-выкатом-deploy-20261102-120000"
touch "$S/backup/перед-выкатом-deploy-20261102-120000/.copy-started"
echo x > "$S/backup/перед-выкатом-deploy-20261101-120000/база.dump"; run_bs "$S"
case_check "БОЛЬНОЙ (д): дамп выката пишется сейчас — его каталог цел" "да" "$(est '[ -d "$S/backup/перед-выкатом-deploy-20261102-120000" ]')"
touch -d '3 hours ago' "$S/backup/перед-выкатом-deploy-20261102-120000/.copy-started" "$S/backup/перед-выкатом-deploy-20261102-120000"; run_bs "$S"
case_check "(д): брошенный выкатом пустой каталог при занятом диске убран" "нет" "$(est '[ -d "$S/backup/перед-выкатом-deploy-20261102-120000" ]')"
rm -f "$T/disk-pct"
in_door() { grep -qF -- "$1" <<< "$DOOR" && echo да || echo нет; }
# Дверь выката ждёт лок ночной копии с пределом и отказывает до миграций.
door_dump() { # $1 = стенд, $2 = сколько ждать → код и слова двери
    DOOR=$(LOG_DIR="$1/log" BACKUP_DIR="$1/backup" BACKUP_LOCK_WAIT_SEC="$2" bash -c '
        source "$1/scripts/lib/door_stages.sh"; say() { echo "$*"; }
        TAG=deploy-20261103-120000 DEPLOY_LOG=/dev/null STACK_DB_DUMP_CMD="head -c 2000 /dev/zero"
        dump_before_migrations; echo "МИГРАЦИИ"' _ "$KOREN" 2>&1); echo "код $?"
}
S=$(stand d8); mkdir -p "$S/log/locks/services"
exec 7>>"$S/log/locks/services/backup.lock"; flock 7
# Без подстановки: слова двери (DOOR) из подоболочки до проверок не дошли бы.
door_dump "$S" 1 7>&- > "$T/door-code"
case_check "БОЛЬНОЙ (д): ночная копия идёт — выкат ждёт предел и встаёт до миграций" "код 1; назван лок: да; миграции: нет; дамп: нет" \
    "$(cat "$T/door-code"); назван лок: $(in_door backup.lock); миграции: $(in_door МИГРАЦИИ); дамп: $(est '[ -e "$S/backup/перед-выкатом-deploy-20261103-120000/база.dump" ]')"
exec 7>&-
case_check "(д): лок свободен — дамп снят, с печатью, и лок отпущен" "код 0; печать: да; лок: да" \
    "$(door_dump "$S" 1); печать: $(est '[ -s "$S/backup/перед-выкатом-deploy-20261103-120000/.copy-seal" ]'); лок: $(est 'flock -n "$S/log/locks/services/backup.lock" true')"
# Конец дампа команды судит тот же судья, что у ночной копии: обрывок больше порога размера, а
# команда вернула 0 — размер и код его не видят. Неопознанный вид судится размером, и это сказано.
door_run() { # $1 = имя стенда, $2 = STACK_DB_DUMP_CMD, $3 = BACKUP_DBS, $4 = STACK_DB_RESTORE_HINT → DOOR
    S=$(stand "$1")
    DOOR=$(env -i PATH="$T/bin:$PATH" HOME="$S/home" HARNESS_HOME="$S/home" LC_ALL=C.UTF-8 PRODUCT_POWER_STATE="$S/power.json" \
        HARNESS_INSTALL_CONF="$S/install.conf" HARNESS_CONF="$S/harness.conf" LOG_DIR="$S/log" BACKUP_DIR="$S/backup" STACK_DB_DUMP_CMD="$2" BACKUP_DBS="$3" STACK_DB_RESTORE_HINT="$4" bash -c '
        source "$1/scripts/lib/door_stages.sh"; say() { echo "$*"; }
        TAG=deploy-20261103-120000 DEPLOY_SHA=0a1b2c3d4e5f DEPLOY_LOG=/dev/null SCRIPT_DIR=$2
        dump_before_migrations; echo "МИГРАЦИИ"; name_db_restore' _ "$KOREN" "$T/h/scripts" 2>&1)
}
big_rows() { head -c 3000 /dev/zero | tr '\0' 'x'; echo; }
{ printf -- '--\n-- PostgreSQL database dump\n--\n'; big_rows; } > "$T/src/pg-torn.dump"
{ cat "$T/src/pg-torn.dump"; printf -- '--\n-- PostgreSQL database dump complete\n--\n'; } > "$T/src/pg-big.dump"
{ printf 'PGDMP'; head -c 3000 /dev/zero | tr '\0' 'x'; } > "$T/src/fc-cut.dump"
{ cat "$T/src/fc-cut.dump"; printf '\0\0\0\0\0'; } > "$T/src/fc-big.dump"
{ printf -- '-- MySQL dump 10.13\n'; big_rows; } > "$T/src/my-cut.dump"
{ cat "$T/src/my-cut.dump"; printf -- '-- Dump completed\n'; } > "$T/src/my-big.dump"
{ printf -- '-- MariaDB dump 10.19\n'; big_rows; printf -- '-- Dump completed on 2026-11-09\n'; } > "$T/src/maria-big.dump"
CUTS=0
while IFS='|' read -r NAME CMD; do
    CUTS=$((CUTS + 1)); door_run "cut$CUTS" "$CMD" "" ""
    case_check "БОЛЬНОЙ (з): $NAME, команда вернула 0 — отказ до миграций, обрыв назван" \
        "миграции: нет; обрыв: да" "миграции: $(in_door МИГРАЦИИ); обрыв: $(in_door 'дамп оборван')"
done <<CASES
обрывок текста PostgreSQL|cat $T/src/pg-torn.dump
обрывок -Fc|cat $T/src/fc-cut.dump
обрывок MySQL|cat $T/src/my-cut.dump
CASES
door_run pipe "{ cat $T/src/pg-torn.dump; false; } | cat" "" ""
case_check "БОЛЬНОЙ (з): дамп упал внутри трубы — отказ до миграций по коду трубы" \
    "миграции: нет; причина: да" "миграции: $(in_door МИГРАЦИИ); причина: $(in_door 'причина: команда дампа упала')"
WHOLE=0
while IFS='|' read -r FILE TOOL; do
    WHOLE=$((WHOLE + 1)); door_run "whole$WHOLE" "cat $T/src/$FILE" "" ""
    case_check "(з): целый $FILE — миграции идут, восстановление командой $TOOL" \
        "миграции: да; команда: да" "миграции: $(in_door МИГРАЦИИ); команда: $(in_door "владельца): $TOOL ")"
done <<'CASES'
pg-big.dump|psql
fc-big.dump|pg_restore
my-big.dump|mysql
maria-big.dump|mariadb
CASES
door_run odd "head -c 3000 /dev/zero" "" ""
case_check "(з): вид не опознан — судит размер, и это сказано; команда восстановления не выдумана" \
    "миграции: да; сказано: да; pg_restore: нет" \
    "миграции: $(in_door МИГРАЦИИ); сказано: $(in_door 'вид не опознан'); pg_restore: $(in_door pg_restore)"
# Подсказка владельца написана про дамп команды: базы списка она не называет.
LIST="alfa=cat $T/src/fc-big.dump
beta=cat $T/src/my-big.dump"
door_run hint "cat $T/src/pg-big.dump" "$LIST" "верни-так"
case_check "БОЛЬНОЙ (з): подсказка владельца и список — у каждой базы списка своя команда по виду дампа" \
    "владельца: да; alfa: да; beta: да" \
    "владельца: $(in_door верни-так); alfa: $(est 'grep -q "pg_restore .*db-alfa.dump" <<< "$DOOR"'); beta: $(est 'grep -q "mysql .*db-beta.dump" <<< "$DOOR"')"
door_run both "cat $T/src/pg-big.dump" "$LIST" ""
case_check "БОЛЬНОЙ (з): оба ключа без подсказки — три файла, три верные команды" "psql: да; alfa: да; beta: да" \
    "psql: $(est 'grep -q "psql .*база.dump" <<< "$DOOR"'); alfa: $(est 'grep -q "pg_restore .*db-alfa.dump" <<< "$DOOR"'); beta: $(est 'grep -q "mysql .*db-beta.dump" <<< "$DOOR"')"
# В записи без имени бывает строка подключения с паролем; знак «=» внутри адреса именем её не делает.
printf '#!/usr/bin/env bash\nexit 1\n' | tee "$T/bin/pg_dump" > "$T/bin/mysqldump"; chmod +x "$T/bin/pg_dump" "$T/bin/mysqldump"
for LEAK in 'pg_dump postgres://u:PAROL@h/db' 'pg_dump postgres://u:PAROL@h/db?sslmode=on' 'mysqldump -pPAROL db'; do
    door_run "leak${#LEAK}" "" "alfa=cat $T/src/pg-big.dump
$LEAK" ""
    case_check "БОЛЬНОЙ (з): запись без имени («${LEAK%%PAROL*}…») — отказ называет её номер, не текст" \
        "миграции: нет; номер: да; пароль: нет; в журнале ночи: нет" \
        "миграции: $(in_door МИГРАЦИИ); номер: $(in_door 'не сняты: запись-2'); пароль: $(in_door PAROL); в журнале ночи: $(est 'grep -rqs PAROL "$S/log" "$S/backup"')"
done
# Новое умолчание доезжает до копии: стоит прежнее умолчание — меняется, своё число хозяина — нет.
MOVED=$(python3 - "$KOREN" <<'PY'
import importlib.util, re, sys
sys.path[:0] = [sys.argv[1] + "/scripts", sys.argv[1] + "/scripts/lib"]
spec = importlib.util.spec_from_file_location("installer", sys.argv[1] + "/scripts/install-new.py")
installer = importlib.util.module_from_spec(spec); spec.loader.exec_module(installer)
sample = open(sys.argv[1] + "/harness/config/harness.conf", encoding="utf-8").read()
before = re.sub(r"(?m)^BACKUP_KEEP_DAYS=.*", "BACKUP_KEEP_DAYS=14", re.sub(r"(?m)^BACKUP_PRE_DEPLOY_KEEP=.*", "BACKUP_PRE_DEPLOY_KEEP=5", sample))
for days, chosen in (("14", ()), ("30", ())):
    live, _ = installer.обновить_значения(f"BACKUP_KEEP_DAYS={days}\nBACKUP_PRE_DEPLOY_KEEP=5\n", before, sample, chosen)
    print(re.sub(r"[A-Z_]+=", "", live).replace("\n", " "), end="; ")
# Хозяин вернул свои 14 и 5: след образца уже новый, и ни тот же, ни следующий образец их не меняет.
for later in (sample, re.sub(r"(?m)^(BACKUP_KEEP_DAYS|BACKUP_PRE_DEPLOY_KEEP)=.*", r"\1=4", sample)):
    live, _ = installer.обновить_значения("BACKUP_KEEP_DAYS=14\nBACKUP_PRE_DEPLOY_KEEP=5\n", sample, later, ())
    print(re.sub(r"[A-Z_]+=", "", live).replace("\n", " "), end="; ")
PY
)
case_check "(д): прежнее умолчание меняется один раз; 30 хозяина и возвращённые им 14 и 5 целы" "3 2 ; 30 2 ; 14 5 ; 14 5 ; " "$MOVED"

# ── (г) следы живой проверки — в ночной копии ─────────────────────────────
# Следы перенесены из гита за репозиторий ($LOG_DIR/живая-проверка), то есть
# из bundle выпали; на них ссылаются пути «след:» состояния живой проверки.
# Список файлов — РАЗБОРОМ каталога стенда, пустой список — провал.
traces_in_copy() { # $1 = корень следов, $2 = ночной каталог → «есть в копии: N из M»
    local want got
    want=$(cd "$1" 2>/dev/null && find . -type f | sed 's|^\./||' | sort)
    got=$(tar -tzf "$2/live-check-traces.tar.gz" 2>/dev/null | grep -v '/$' | sed 's|^[^/]*/||' | sort)
    printf 'есть в копии: %s из %s' \
        "$(comm -12 <(printf '%s\n' "$want") <(printf '%s\n' "$got") | grep -c .)" \
        "$(printf '%s\n' "$want" | grep -c .)"
}
failures_of() { printf '%s' "$OUT" | sed -n 's/.*отказов шагов: \([0-9]*\).*/\1/p'; }
# 14. БОЛЬНОЙ: следы под корнем по умолчанию ($LOG_DIR/живая-проверка) в копию не шли.
S=$(stand g14)
mkdir -p "$S/log/живая-проверка/живая-проверка/живьём" "$S/log/живая-проверка/живая-проверка/живьём-больные"
echo след > "$S/log/живая-проверка/живая-проверка/живьём/scripts-a.py.log"
echo больной > "$S/log/живая-проверка/живая-проверка/живьём-больные/scripts-a.py.log"
run_bs "$S"
case_check "БОЛЬНОЙ (г): следы живой проверки под \$LOG_DIR/живая-проверка — в ночной копии, отказов 0" \
    "есть в копии: 2 из 2; отказов шагов: 0" \
    "$(traces_in_copy "$S/log/живая-проверка" "$(night_dir "$S")"); отказов шагов: $(failures_of)"
[ "$RC" = 0 ] || show_out
# 15. Корень следов задан ключом LIVE_CHECK_TRACE_ROOT — копируется он, а не LOG_DIR.
S=$(stand g15)
mkdir -p "$S/sledy/x/живьём" "$S/log/живая-проверка/не-тот"
echo след > "$S/sledy/x/живьём/b.log"
echo чужое > "$S/log/живая-проверка/не-тот/c.log"
printf 'LIVE_CHECK_TRACE_ROOT="%s"\n' "$S/sledy" >> "$S/harness.conf"
run_bs "$S"
case_check "(г): корень следов из LIVE_CHECK_TRACE_ROOT — в ночной копии он, а не \$LOG_DIR/живая-проверка" \
    "есть в копии: 1 из 1; не-тот: нет" \
    "$(traces_in_copy "$S/sledy" "$(night_dir "$S")"); не-тот: $(est 'tar -tzf "$(night_dir "$S")/live-check-traces.tar.gz" 2>/dev/null | grep -q не-тот')"
# 16. Следов ещё нет (свежая установка) — не отказ, но строка в журнале.
S=$(stand g16)
run_bs "$S"
case_check "(г): следов нет — отказов 0, журнал называет это словами" \
    "отказов шагов: 0; названо: да" \
    "отказов шагов: $(failures_of); названо: $(est 'printf "%s" "$OUT" | grep -q "следов живой проверки нет"')"

# ── (е) сообщения владельца — в ночной копии ───────────────────────────────
# Диспетчер и tg_send.sh пишут их в LOG_DIR: ни bundle, ни state.tar.gz их не несут.
MSG_JOURNALS="inbox.jsonl tg_out.jsonl confirmations.jsonl consent-buttons.jsonl"
message_stand() { # $1 = имя → стенд с журналами и всеми подкаталогами inbox
    local s j; s=$(stand "$1")
    mkdir -p "$s/log/inbox/обработано" "$s/log/inbox/вложения" "$s/log/inbox/файлы" "$s/log/inbox/секреты"
    for j in $MSG_JOURNALS; do echo '{}' > "$s/log/$j"; done
    echo новое > "$s/log/inbox/2.txt"
    echo старое > "$s/log/inbox/обработано/1.txt"
    echo '{}' > "$s/log/inbox/вложения/3.json"
    echo снимок > "$s/log/inbox/файлы/3.jpg"
    echo значение > "$s/log/inbox/секреты/4"
    printf '%s' "$s"
}
# Ожидаемое — РАЗБОРОМ стенда: журналы и inbox, кроме секретов.
messages_in_copy() { # $1 = стенд, $2 = ещё пропущенный подкаталог inbox (или пусто)
    local want got
    want=$(cd "$1/log" && find inbox $MSG_JOURNALS -type f \
           ! -path 'inbox/секреты/*' ! -path "inbox/${2:-нет}/*" | sort)
    got=$(tar -tzf "$(night_dir "$1")/owner-messages.tar.gz" 2>/dev/null | grep -v '/$' | sort)
    printf 'совпало: %s из %s; лишних: %s' \
        "$(comm -12 <(printf '%s\n' "$want") <(printf '%s\n' "$got") | grep -c .)" \
        "$(printf '%s\n' "$want" | grep -c .)" \
        "$(comm -13 <(printf '%s\n' "$want") <(printf '%s\n' "$got") | grep -c .)"
}
said() { if [[ "$OUT" == *"$1"* ]]; then echo да; else echo нет; fi; }
# Подставной tar: архив $2 собирает настоящий, а код возврата — $1.
# Так выглядит файл, дописанный во время чтения (1), и настоящий сбой (2).
# $3 = «обрыв» — от архива остаётся половина: диск кончился посреди записи.
fake_tar() {
    cat > "$T/bin/tar" <<TAR
#!/usr/bin/env bash
"$(command -v tar)" "\$@"; rc=\$?
case "\$*" in *-czf*$2*)
    [ "${3:-}" = обрыв ] && for a in "\$@"; do
        case "\$a" in *$2*) truncate -s "\$((\$(stat -c %s "\$a") / 2))" "\$a" ;; esac
    done
    exit $1 ;;
esac
exit \$rc
TAR
    chmod +x "$T/bin/tar"
}

# 19. БОЛЬНОЙ: журналы и каталог входящих в копию не шли вовсе; секреты — не должны и теперь.
S=$(message_stand e19)
run_bs "$S"
case_check "БОЛЬНОЙ (е): журналы и inbox с файлами — в ночной копии, секретов в ней нет, отказов 0" \
    "совпало: 8 из 8; лишних: 0; отказов шагов: 0" \
    "$(messages_in_copy "$S"); отказов шагов: $(failures_of)"
case_check "(е): строка отчёта называет пропуск inbox/секреты" "да" "$(said "без inbox/секреты")"
case_check "БОЛЬНОЙ (е): архив сообщений посторонним не читается" \
    "600" "$(stat -c %a "$(night_dir "$S")/owner-messages.tar.gz" 2>/dev/null || echo нет)"

# 20. Входящие больше 200 МБ — без вложенных файлов, и пропуск назван.
S=$(message_stand e20)
truncate -s 201M "$S/log/inbox/файлы/видео.mp4"
run_bs "$S"
case_check "(е): inbox больше 200 МБ — тексты в копии, inbox/файлы пропущен и назван, отказов 0" \
    "совпало: 7 из 7; лишних: 0; назван: да; отказов шагов: 0" \
    "$(messages_in_copy "$S" файлы); назван: $(said "inbox/файлы НЕ в копии"); отказов шагов: $(failures_of)"

# 21. Журнал дописан во время чтения (tar код 1) — копия годна.
S=$(message_stand e21)
fake_tar 1 owner-messages; run_bs "$S"; rm -f "$T/bin/tar"
case_check "БОЛЬНОЙ (е): tar код 1 «файл изменился» — не отказ, архив на месте" \
    "совпало: 8 из 8; лишних: 0; отказов шагов: 0" \
    "$(messages_in_copy "$S"); отказов шагов: $(failures_of)"

# 22. Диск кончился посреди архива: листать нечего — отказ шага, архива нет ни под каким именем.
S=$(message_stand e22)
fake_tar 2 owner-messages обрыв; run_bs "$S"; rm -f "$T/bin/tar"
case_check "БОЛЬНОЙ (е): tar код 2, архив оборван — отказов 1, строка есть, негодный архив убран" \
    "отказов шагов: 1; строка: да; архивов: 0" \
    "отказов шагов: $(failures_of); строка: $(said "архив НЕ собрался"); архивов: $(find "$(night_dir "$S")" -name 'owner-messages*' | wc -l)"

# 23. Сообщений ещё нет (свежая установка) — не отказ, но строка в журнале.
S=$(stand e23)
run_bs "$S"
case_check "(е): сообщений нет — отказов 0, журнал называет это словами" \
    "отказов шагов: 0; названо: да" \
    "отказов шагов: $(failures_of); названо: $(said "сообщений владельца нет")"

# ── (ж) нечитаемый файл не уносит остальные ────────────────────────────────
# Строка: архив | каталог стенда, который он несёт.
ARCHIVE_ROWS="state|proekt/память
live-check-traces|log/живая-проверка
owner-messages|log/inbox
etc-harness|home"
case_check "(ж): таблица несёт каждый архив механизма" \
    "$(grep -oE '[a-z-]+\.tar\.gz' "$MECHANISM" | sort -u | tr '\n' ' ')" \
    "$(sed 's/|.*/.tar.gz/' <<< "$ARCHIVE_ROWS" | sort -u | tr '\n' ' ')"
archive_stand() { # $1 = имя, $2 = каталог архива → стенд, где в каталоге лежит сосед.txt
    local s; s=$(message_stand "$1")
    mkdir -p "$s/log/живая-проверка" "$s/$2"
    echo цел > "$s/$2/сосед.txt"
    printf '%s' "$s"
}
holds() { if grep -q 'сосед.txt' <<< "$(tar -tzf "$1" 2>/dev/null)"; then echo да; else echo нет; fi; } # $1 = архив
NIGHT=2026-11-20_0400
cp "$T/bin/date" "$T/date.saved"
# Стенд зовётся номером строки: имя архива в его пути подставной tar принял бы за сам архив.
ROW=0
while IFS='|' read -r ARCHIVE PLACE; do
    ROW=$((ROW + 1))
    # Права root читают и 000: больной случай от root не строится, пропуск назван.
    if [ "$(id -u)" = 0 ]; then
        echo "  ПРОПУСК (ж): $ARCHIVE с нечитаемыми файлами — прогон от root"
    else
        # Оба прогона — в одну минуту: повтор пишет в каталог, где уже лежит целый архив.
        S=$(archive_stand "zh-closed-$ROW" "$PLACE")
        printf '#!/usr/bin/env bash\n[ "$*" = "+%%Y-%%m-%%d_%%H%%M" ] && { echo %s; exit; }\nexec /usr/bin/date "$@"\n' "$NIGHT" > "$T/bin/date"
        run_bs "$S"; WHOLE="$S/backup/$NIGHT/$ARCHIVE.tar.gz"
        BEFORE=$(sha256sum "$WHOLE" 2>&1); touch -d '2 days ago' "$S/hb/backup"
        for N in 1 2; do echo x > "$S/$PLACE/закрыт-$N"; chmod 000 "$S/$PLACE/закрыт-$N"; done
        run_bs "$S"; cp "$T/date.saved" "$T/bin/date"
        case_check "БОЛЬНОЙ И-1 (ж): $ARCHIVE — два файла не читаются: остальное в .НЕПОЛНЫЙ, прежний целый архив цел" \
            "сосед: да; прежний цел: да" \
            "сосед: $(holds "$WHOLE.НЕПОЛНЫЙ"); прежний цел: $(est '[ -s "$WHOLE" ] && [ "$(sha256sum "$WHOLE")" = "$BEFORE" ]')"
        case_check "БОЛЬНОЙ И-4 (ж): $ARCHIVE — пропуск назван числом, шаг в отказе, копия не целая, метка не обновлена" \
            "пропущено 2: да; отказов шагов: 1; код ≠0; копия начата: да; метка свежая: нет" \
            "пропущено 2: $(said "пропущено 2"); отказов шагов: $(failures_of); код $(kod); копия начата: $(est '[ -e "$S/backup/$NIGHT/.copy-started" ]'); метка свежая: $(est '[ -n "$(find "$S/hb/backup" -mmin -60)" ]')"
    fi
    S=$(archive_stand "zh-grown-$ROW" "$PLACE")
    fake_tar 1 "$ARCHIVE"; run_bs "$S"; rm -f "$T/bin/tar"
    case_check "БОЛЬНОЙ (ж): $ARCHIVE — файл изменился во время чтения (код 1): архив на месте, отказов 0" \
        "сосед: да; отказов шагов: 0" \
        "сосед: $(holds "$(night_dir "$S")/$ARCHIVE.tar.gz"); отказов шагов: $(failures_of)"
done <<< "$ARCHIVE_ROWS"

# 24. БОЛЬНОЙ И-1: повтор в ту же минуту, bundle и crontab отказали — прежние целые на месте.
S=$(stand zh-again)
printf '#!/usr/bin/env bash\n[ "$*" = "+%%Y-%%m-%%d_%%H%%M" ] && { echo %s; exit; }\nexec /usr/bin/date "$@"\n' "$NIGHT" > "$T/bin/date"
run_bs "$S"
BEFORE=$(cd "$S/backup/$NIGHT" && sha256sum project.bundle crontab.txt)
printf '#!/usr/bin/env bash\ncase "$*" in *"bundle verify"*) exit 1 ;; esac\nexec "%s" "$@"\n' "$(command -v git)" > "$T/bin/git"
chmod +x "$T/bin/git"; touch "$T/no-crontab"
run_bs "$S"; rm -f "$T/bin/git" "$T/no-crontab"; cp "$T/date.saved" "$T/bin/date"
for FILE in project.bundle crontab.txt; do
    case_check "БОЛЬНОЙ И-1 (ж): повтор в ту же минуту отказал — прежний $FILE цел, черновика нет" \
        "прежний цел: да; черновик: нет; отказов шагов: 2" \
        "прежний цел: $(est '[ -s "$S/backup/$NIGHT/$FILE" ] && grep -qxF "$(cd "$S/backup/$NIGHT" && sha256sum "$FILE")" <<< "$BEFORE"'); черновик: $(est '[ -e "$S/backup/$NIGHT/$FILE.НЕПОЛНЫЙ" ]'); отказов шагов: $(failures_of)"
done

# 25. БОЛЬНОЙ И-1: сообщение, перенесённое в «обработано» посреди чтения, попадает в архив, только
# если «обработано» читается последним. Файлы есть и старше, и моложе каталога: порядок записей
# каталога у файловых систем разный.
S=$(message_stand zh-order)
for N in $(seq 100 120); do echo x > "$S/log/inbox/$N.txt"; done
mv "$S/log/inbox/обработано" "$S/log/o"; mv "$S/log/o" "$S/log/inbox/обработано"
for N in $(seq 200 220); do echo x > "$S/log/inbox/$N.txt"; done
run_bs "$S"
ORDER=$(tar -tzf "$(night_dir "$S")/owner-messages.tar.gz" 2>/dev/null \
    | sed -nE 's|^inbox/[0-9]+\.txt$|новое|p; s|^inbox/обработано/$|обработано|p' | uniq | tr '\n' ' ')
case_check "БОЛЬНОЙ И-1 (ж): «обработано» читается после всех новых сообщений" "новое обработано " "$ORDER"

# ── (д) дампы выката обеих раскладок — по реестру создателей ───────────────
# 17. БОЛЬНОЙ: дверь с STACK_DB_DUMP_CMD кладёт дамп в $BACKUP_DIR/перед-выкатом-<тег>/,
# мимо каталога перед-выкатом: ротация их не видела, ночь звала чужими, диск копил без предела.
S=$(stand d17)
for i in 1 2 3 4 5 6 7; do
    mkdir -p "$S/backup/перед-выкатом-deploy-2026110$i-120000"
    echo x > "$S/backup/перед-выкатом-deploy-2026110$i-120000/база.dump"
    python3 "$SEALER" seal "$S/backup/перед-выкатом-deploy-2026110$i-120000"
    touch -d "30 days ago" "$S/backup/перед-выкатом-deploy-2026110$i-120000"
done
run_bs "$S"
LEFT=$(find "$S/backup" -mindepth 1 -maxdepth 1 -type d -name 'перед-выкатом-deploy-*' -printf '%f\n' | sort | sed 's/перед-выкатом-deploy-//' | tr '\n' ' ')
CHUZHIH=$(printf '%s' "$OUT" | sed -n 's/.*чужих каталогов старше [0-9]* дн\. — \([0-9]*\) .*/\1/p' | tail -1)
case_check "БОЛЬНОЙ (д): дампы двери одной командой — 2 новейших целых, чужими не названы" \
    "20261106-120000 20261107-120000 ; чужих: 0" \
    "$LEFT; чужих: ${CHUZHIH:-0}"

# 18. БОЛЬНОЙ И-1: маска — из реестра. Реестр стенда без строк уборщика: ротация
# отказывает вслух и не убирает ничего; своя копия маски в механизме убрала бы 5 из 7.
cp -r "$T/h" "$T/h-bez-reestra"
python3 - "$T/h-bez-reestra/harness/config/retention.yaml" <<'PY'
import sys, yaml
path = sys.argv[1]
data = yaml.safe_load(open(path, encoding="utf-8"))
data["создатели"] = [c for c in data.get("создатели") or []
                     if not str(c.get("уборщик", "")).startswith("harness/demons/backup.sh")]
open(path, "w", encoding="utf-8").write(yaml.safe_dump(data, allow_unicode=True))
PY
BS_MAIN=$BS; BS="$T/h-bez-reestra/harness/demons/backup.sh"
S=$(stand d18)
sealed_dumps "$S/backup/$PRE"
run_bs "$S"
BS=$BS_MAIN
case_check "БОЛЬНОЙ И-1 (д): в реестре нет масок уборщика — 7 из 7 на месте, реестр назван, код ≠ 0" \
    "осталось: 7; реестр: да; код ≠0" \
    "осталось: $(find "$S/backup/$PRE" -mindepth 1 -maxdepth 1 -type d | wc -l); реестр: $(est 'printf "%s" "$OUT" | grep -q retention.yaml'); код $(kod)"

if [ "$CASES_FAILED" = 0 ]; then
    echo "ПРОБА: ЗЕЛЁНАЯ ($CASES_PATHS путей)"; exit 0
fi
echo "ПРОБА: КРАСНАЯ ($CASES_FAILED из $CASES_PATHS)"; exit 1
